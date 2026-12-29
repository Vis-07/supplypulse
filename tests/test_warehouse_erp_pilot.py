"""Scheduled files, independent ledger, and shadow case share the same warehouse scope."""
import json
from datetime import date
from uuid import uuid4

import pandas as pd
import pytest
from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.ingestion.erp_loader import ingest_pending_erp
from supplypulse.ingestion.master_data import import_master_file
from supplypulse.ingestion.reconcile import read_export, reconcile
from supplypulse.pipeline import STEPS
from supplypulse.risk.outbox import deliver_pending


@pytest.mark.usefixtures("db_ready")
def test_scheduled_erp_reconciles_and_preserves_shadow_review_on_replay(tmp_path, monkeypatch):
    eng = get_engine()
    wh = "PILOT-" + uuid4().hex[:12]
    po, undated, arrived, following = [wh + suffix for suffix in ("-PO", "-UNDATED", "-40", "-60")]
    params = {"wh": wh}
    with eng.begin() as conn:
        sid = conn.execute(text("SELECT supplier_id FROM dwh.dim_supplier LIMIT 1")).scalar_one()
    cid = wh + "-PART"
    master = tmp_path / "master.json"
    master.write_text(json.dumps({
        "warehouses": [dict(warehouse_id=wh, warehouse_name="Test warehouse", country_iso3="IND", lat=19, lon=73)],
        "components": [dict(component_id=cid, component_name="Test part", category="Parts", criticality="A", unit_cost=5)],
        "sourcing": [dict(supplier_id=sid, component_id=cid, is_primary=True, share_pct=100, contract_lead_time_days=10)],
    }))
    drop = tmp_path / "input"
    drop.mkdir()
    monkeypatch.setenv("ERP_EXPORT_DIR", str(drop))
    monkeypatch.setenv("ERP_PILOT_WAREHOUSE", wh)
    monkeypatch.setenv("ORDER_WARNING_BUYER", "test-buyer")
    day = date(2026, 4, 4)
    order = dict(supplier_id=sid, component_id=cid, warehouse_id=wh, po_date="2026-04-01", unit_price=5,
                 source_updated_at="2026-04-01T08:00Z")
    shipment = dict(order_id=po, ship_date="2026-04-02", source_updated_at="2026-04-02T08:00Z")
    first = dict(shipment, shipment_id=arrived, qty_shipped=40, promised_arrival=str(day))
    try:
        assert import_master_file(master) == import_master_file(master) == {
            "dim_warehouse": 1, "dim_component": 1, "supplier_components": 1}
        invalid = json.loads(master.read_text())
        invalid["sourcing"][0]["share_pct"] = 90
        master.write_text(json.dumps(invalid))
        with pytest.raises(ValueError, match="must total 100%"):
            import_master_file(master)
        with eng.connect() as conn:
            assert conn.execute(text("SELECT share_pct FROM dwh.supplier_components WHERE component_id=:cid"),
                                {"cid": cid}).scalar_one() == 1.0
        pd.DataFrame([dict(order, order_id=po, qty_ordered=100), dict(order, order_id=undated, qty_ordered=15)]
                     ).to_csv(drop / "orders.csv", index=False)
        pd.DataFrame([dict(first, actual_arrival=str(day), qty_received=40, status="delivered",
                           source_updated_at="2026-04-04T12:00Z"),
                      dict(shipment, shipment_id=following, qty_shipped=60, promised_arrival="2026-04-20")]
                     ).to_csv(drop / "shipments.csv", index=False)
        pd.DataFrame([dict(warehouse_id=wh, component_id=cid, date=str(day), on_hand=5, safety_stock=8,
                           avg_daily_usage=10)]).to_csv(drop / "inventory.csv", index=False)
        ingest = ingest_pending_erp(source_system=wh)
        batches = {name: entry["batch_id"] for name, entry in ingest.items()}
        assert len(set(batches.values())) == 3 and all(r["status"] == "SUCCESS" for r in ingest.values())
        result = STEPS["alerts"](as_of=day)["order_warnings"]
        assert result["new_warnings"] > 0
        with eng.begin() as conn:
            case = conn.execute(text("""UPDATE serving.alerts SET review_outcome='confirmed_risk', assigned_owner='reviewer'
                WHERE warehouse_id=:wh AND entity_id=:po AND is_shadow RETURNING alert_id,planning_context"""),
                                {**params, "po": po}).one()
        # A previously unseen, older extract arrives after the newer warehouse receipt.
        pd.DataFrame([first]).to_csv(drop / "late_shipments.csv", index=False)
        older = ingest_pending_erp(source_system=wh)
        assert older["late_shipments.csv"]["status"] == "SUCCESS"
        replay = ingest_pending_erp(source_system=wh)
        assert all(r["status"] == "ALREADY_INGESTED" for r in replay.values())
        assert all(replay[name]["batch_id"] == batch for name, batch in batches.items())
        assert STEPS["alerts"](as_of=day)["order_warnings"]["status"] == "already recorded"
        monkeypatch.setenv("ALERT_DELIVERY_ENABLED", "true")
        assert deliver_pending() == {"status": "shadow", "processed": 0}
        # Independently authored export totals. These files are never imported into SupplyPulse.
        balance_csv = tmp_path / "independent_balances.csv"
        receipt_csv = tmp_path / "independent_receipts.csv"
        balance_csv.write_text("as_of_date,warehouse_id,order_id,ordered_qty,received_qty,open_qty,unscheduled_qty\n"
                               f"{day},{wh},{po},100,40,60,0\n{day},{wh},{undated},15,0,15,15\n", encoding="utf-8")
        receipt_csv.write_text("as_of_date,warehouse_id,shipment_id,order_id,arrival_date,received_qty\n"
                               f"{day},{wh},{arrived},{po},{day},40\n", encoding="utf-8")
        expected = read_export(balance_csv, wh, day, "order_id", ("ordered_qty","received_qty","open_qty","unscheduled_qty"))
        receipts = read_export(receipt_csv, wh, day, "shipment_id", ("order_id","arrival_date","received_qty"))
        with eng.connect() as conn:
            report = reconcile(conn, wh, day, date(2026,4,1), expected, receipts)
            assert report["status"] == "matched" and report["orders"]["erp_rows"] == 2 and report["receipts"]["erp_rows"] == 1
            expected[po]["open_qty"] = 61
            wrong = reconcile(conn, wh, day, day, expected, receipts)
            assert wrong["orders"]["differences"] == [{"id": po, "field": "open_qty", "erp": 61, "supplypulse": 60}]
            expected[po]["open_qty"] = None
            assert reconcile(conn, wh, day, day, expected, receipts)["status"] == "incomplete"
            saved = conn.execute(text("""SELECT alert_id,planning_context,assigned_owner,review_outcome
                FROM serving.alerts WHERE warehouse_id=:wh AND entity_id=:po"""), {**params, "po": po}).one()
            assert tuple(saved) == (*case, "reviewer", "confirmed_risk")
            assert conn.execute(text("""SELECT count(*) FROM serving.notification_outbox o JOIN serving.alerts a USING(alert_id)
                WHERE a.warehouse_id=:wh"""), params).scalar_one() == 0
        # A bad file is visible to the registry, and none of its valid sibling rows are written.
        pd.DataFrame([dict(order, order_id=po+"B", qty_ordered=5),
                      dict(order, order_id=po+"C", qty_ordered=-2)]).to_csv(drop / "bad_orders.csv", index=False)
        failed = ingest_pending_erp(source_system=wh, raise_on_db_error=False)["bad_orders.csv"]
        assert failed["status"] == "FAILED" and failed["rejected"] == 1 and failed["upserted"] == 0
        with eng.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM dwh.fact_orders WHERE warehouse_id=:wh"), params).scalar_one() == 2
            assert conn.execute(text("SELECT status FROM dwh.erp_ingestion_registry WHERE file_checksum=:c"),
                                {"c": failed["checksum"]}).scalar_one() == "FAILED"
    finally:
        with eng.begin() as conn:
            conn.execute(text("DELETE FROM serving.order_warning_observations WHERE warehouse_id=:wh"), params)
            conn.execute(text("DELETE FROM serving.order_warning_runs WHERE warehouse_id=:wh"), params)
            conn.execute(text("DELETE FROM serving.alerts WHERE warehouse_id=:wh"), params)
            conn.execute(text("DELETE FROM dwh.fact_inventory_daily WHERE warehouse_id=:wh"), params)
            conn.execute(text("DELETE FROM dwh.fact_shipments USING dwh.fact_orders o WHERE o.order_id=fact_shipments.order_id AND o.warehouse_id=:wh"), params)
            conn.execute(text("DELETE FROM dwh.fact_orders WHERE warehouse_id=:wh"), params)
            conn.execute(text("DELETE FROM dwh.dim_warehouse WHERE warehouse_id=:wh"), params)
            conn.execute(text("DELETE FROM dwh.supplier_components WHERE component_id=:cid"), {"cid": cid})
            conn.execute(text("DELETE FROM dwh.dim_component WHERE component_id=:cid"), {"cid": cid})
            conn.execute(text("DELETE FROM dwh.erp_ingestion_registry WHERE source_system=:wh"), params)
