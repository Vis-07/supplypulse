"""Check source versioning through ERP ingestion, receipt allocation and inventory features."""
import uuid

import pandas as pd
import pytest
from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.features.build_features import stockpoint_receipt_features
from supplypulse.ingestion.erp_loader import ERPLoader
from supplypulse.risk.receipts import outstanding_receipts, receipt_plan_history
from supplypulse.risk.scenarios import ScenarioData


def test_feature_and_scenario_use_the_same_dated_inbounds():
    day = pd.Timestamp("2026-04-01")
    plan = pd.DataFrame({
        "component_id": "C", "warehouse_id": "W", "date": day, "supplier_id": "S",
        "order_id": ["P1","P2","P3","P4"], "outstanding_qty": [25, 45, 50, 30],
        "promised_date": pd.to_datetime(["2026-03-30","2026-04-03",None,"2026-04-18"]),
    })
    plan["overdue"] = (day - plan.promised_date).dt.days.clip(lower=0)
    sample = ScenarioData.__new__(ScenarioData)
    sample.asof, sample.orders, sample.delay14 = day, plan, pd.Series({"S": 3})
    lots = sample.open_orders("C", "W")
    supplier = pd.DataFrame([dict(date=day, supplier_id="S", delay_mean_14d=3)])
    features = stockpoint_receipt_features(plan, supplier).iloc[0]
    assert features.inbound_14d == lots.loc[lots.eta <= 14, "outstanding_qty"].sum() == 70
    assert (features.open_n, features.open_qty, features.unscheduled_qty) == (4, 150, 50)


def test_distinct_source_versions_survive_a_single_export():
    key = {"shipment_id": "L40", "order_id": "P100", "ship_date": "2026-04-02"}
    rows = [dict(key, source_updated_at=f"2026-04-02T{hour}:00:00Z", qty_shipped=n)
            for hour, n in (("11", 40), ("09", 30), ("11", 40))]
    good, report = ERPLoader().ingest_records("shipments", rows, upsert_to_db=False)
    assert (report.valid_count, report.duplicate_count, report.rejected_count) == (2, 1, 0)
    assert good.promised_arrival.isna().all()


@pytest.mark.usefixtures("db_ready")
def test_split_partial_unscheduled_and_revised_receipts_reconcile():
    eng = get_engine()
    with eng.connect() as conn:
        master = dict(conn.execute(text("SELECT supplier_id, component_id, warehouse_id FROM dwh.fact_orders LIMIT 1")).mappings().one())
    prefix = "RECEIPT-TEST-" + uuid.uuid4().hex[:10]
    po, other = prefix+"-PO", prefix+"-NOETA"
    place = dict(master, po_date="2026-04-01", unit_price=5, source_updated_at="2026-04-01T08:00:00Z")
    first = ERPLoader(source_system="test_warehouse")
    revision = ERPLoader(source_system="test_warehouse")
    try:
        first.ingest_records("orders", [dict(place, order_id=po, promised_date="2026-04-06", qty_ordered=100),
                                        dict(place, order_id=other, qty_ordered=15)])
        ship = {"ship_date": "2026-04-02", "order_id": po, "source_updated_at": "2026-04-02T09:00:00Z"}
        forty = dict(ship, shipment_id=prefix+"-40", qty_shipped=40, promised_arrival="2026-04-04")
        sixty = dict(ship, shipment_id=prefix+"-60", qty_shipped=60, promised_arrival="2026-04-06")
        first.ingest_records("shipments", [forty, sixty])
        delivered = dict(forty, actual_arrival="2026-04-04", qty_received=40, status="delivered",
                         source_updated_at="2026-04-04T09:00:00Z")
        later = dict(sixty, promised_arrival="2026-05-05", source_updated_at="2026-04-05T09:00:00Z")
        receipt = ERPLoader(source_system="test_warehouse")
        receipt.ingest_records("shipments", [delivered])
        revision.ingest_records("shipments", [later])
        revision.ingest_records("orders", [dict(place, order_id=other, qty_ordered=25, promised_date="2026-04-18",
                                              source_updated_at="2026-04-05T10:00:00Z")])
        # Replay the older and newer files. Today's state and original provenance must survive.
        first.ingest_records("shipments", [forty, sixty])
        revision.ingest_records("shipments", [delivered, later])
        with eng.connect() as conn:
            scoped = {"component_id": master["component_id"], "warehouse_id": master["warehouse_id"]}
            history = receipt_plan_history(conn, "2026-04-01", "2026-04-06", **scoped)
            history = history[history.order_id.isin([po, other])].copy()
            history["overdue"] = (history.date - history.promised_date).dt.days.clip(lower=0)
            daily = history[["date", "supplier_id"]].drop_duplicates().assign(delay_mean_14d=0)
            by_day = stockpoint_receipt_features(history, daily).set_index("date")
            assert by_day.loc["2026-04-01", ["open_n", "open_qty", "unscheduled_qty", "inbound_14d"]].tolist() == [2,115,15,100]
            assert by_day.loc["2026-04-03", ["open_n", "open_qty", "inbound_14d"]].tolist() == [2,115,100]
            assert by_day.loc["2026-04-04", ["open_qty","inbound_14d"]].tolist() == [75,60]
            assert by_day.loc["2026-04-05", ["open_qty","unscheduled_qty","inbound_14d"]].tolist() == [85,0,25]
            view = outstanding_receipts(conn, "2026-04-05", **scoped)
            lot = view[view.order_id == po].iloc[0]
            assert (lot.outstanding_qty, lot.promised_date, lot.order_batch_id, lot.shipment_batch_id) == (
                60, pd.Timestamp("2026-05-05"), first.batch_id, revision.batch_id)
            assert sorted(lot.receipt_batch_ids) == sorted([first.batch_id, receipt.batch_id, revision.batch_id])
            assert conn.execute(text("SELECT status FROM dwh.fact_shipments WHERE shipment_id=:sid"),
                                {"sid": forty["shipment_id"]}).scalar_one() == "delivered"
            assert conn.execute(text("SELECT count(*) FROM dwh.shipment_plan_revision WHERE shipment_id=:sid"),
                                {"sid": forty["shipment_id"]}).scalar_one() == 2
    finally:
        with eng.begin() as conn:
            conn.execute(text("DELETE FROM dwh.fact_shipments WHERE order_id=:po"), {"po":po})
            conn.execute(text("DELETE FROM dwh.fact_orders WHERE order_id IN (:po,:other)"), {"po":po,"other":other})
