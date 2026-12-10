"""Exercise scenario date boundaries against PostgreSQL with rolled-back fixtures."""
import numpy as np
import pandas as pd
import pytest
from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.risk.receipts import outstanding_receipts
from supplypulse.risk.scenarios import ScenarioData


@pytest.mark.usefixtures("db_ready")
def test_archived_single_lot_balance_becomes_known_on_actual_receipt_day():
    with get_engine().connect() as conn, conn.begin() as transaction:
        master = dict(conn.execute(text(
            "SELECT component_id,warehouse_id,supplier_id FROM dwh.fact_orders LIMIT 1")).mappings().one())
        conn.execute(text("""
            INSERT INTO dwh.fact_orders (order_id,component_id,warehouse_id,supplier_id,po_date,promised_date,
                qty_ordered,qty_received,status,source)
            VALUES ('SYNTH-LEGACY-BALANCE',:component_id,:warehouse_id,:supplier_id,'2026-01-01','2026-01-04',
                100,95,'partial','synthetic_erp')
        """), master)
        conn.execute(text("""
            INSERT INTO dwh.fact_shipments (shipment_id,order_id,ship_date,promised_arrival,actual_arrival,source)
            VALUES ('SYNTH-LEGACY-LOT','SYNTH-LEGACY-BALANCE','2026-01-02','2026-01-04','2026-01-05','synthetic_erp')
        """))
        for day, qty in [("2026-01-04",100), ("2026-01-05",5)]:
            plan = outstanding_receipts(conn, day, component_id=master["component_id"], warehouse_id=master["warehouse_id"])
            assert plan.loc[plan.order_id == "SYNTH-LEGACY-BALANCE", "outstanding_qty"].tolist() == [qty]
        transaction.rollback()


@pytest.mark.usefixtures("db_ready")
def test_future_forecast_does_not_change_present_scenario():
    with get_engine().connect() as conn:
        transaction = conn.begin()
        try:
            before = ScenarioData(eng=conn)
            assert before.fc, "Acceptance requires pipeline-generated forecasts"
            cid = next(iter(before.fc))
            future = (before.asof + pd.Timedelta(days=100)).date()
            conn.execute(text(
                "INSERT INTO serving.forecasts (component_id, forecast_date, generated_on, yhat) "
                "VALUES (:cid, :future, :future, 99999999) "
                "ON CONFLICT (component_id, forecast_date, generated_on) DO UPDATE SET yhat=99999999"
            ), {"cid": cid, "future": future})
            after = ScenarioData(eng=conn)
            assert after.fc.keys() == before.fc.keys()
            for component in before.fc:
                np.testing.assert_array_equal(after.fc[component], before.fc[component])
            assert (after.orders.po_date <= after.asof).all()
        finally:
            transaction.rollback()


@pytest.mark.usefixtures("db_ready")
def test_receipt_replay_counts_each_lot_and_only_effective_order_state():
    with get_engine().connect() as conn, conn.begin() as transaction:
        master = conn.execute(text("SELECT component_id,warehouse_id,supplier_id FROM dwh.fact_orders LIMIT 1")).mappings().one()
        conn.execute(text("""
            INSERT INTO dwh.fact_orders
                (order_id, component_id, warehouse_id, supplier_id, po_date, promised_date,
                 qty_ordered, qty_received, status, state_date)
            VALUES ('TEST-REPLAY',:component_id,:warehouse_id,:supplier_id,'2026-01-01','2026-01-12',
                    100,100,'closed','2026-01-20')
        """), dict(master))
        conn.execute(text("""
            INSERT INTO dwh.fact_shipments
                (shipment_id, order_id, ship_date, promised_arrival, qty_shipped, actual_arrival, qty_received)
            VALUES ('TEST-LOT1','TEST-REPLAY','2026-01-02','2026-01-05',40,'2026-01-05',35),
                   ('TEST-LOT2','TEST-REPLAY','2026-01-02','2026-01-12',60,'2026-01-12',60)
        """))
        conn.execute(text("""
            INSERT INTO dwh.order_state_daily (order_id, state_date, qty_received, status) VALUES
                ('TEST-REPLAY','2026-01-06',35,'partial'),
                ('TEST-REPLAY','2026-01-10',35,'cancelled')
        """))

        def view(day):
            df = outstanding_receipts(conn, day, component_id=master["component_id"], warehouse_id=master["warehouse_id"])
            return df[df.order_id == "TEST-REPLAY"]

        before = view("2026-01-01")
        assert list(before.outstanding_qty) == [100] and before.shipment_id.isna().all()
        assert list(view("2026-01-03").outstanding_qty) == [40, 60]
        for day in ("2026-01-05", "2026-01-09"):
            partial = view(day)
            dated = partial.dropna(subset=["promised_date"])
            assert list(dated.shipment_id) == ["TEST-LOT2"] and list(dated.outstanding_qty) == [60]
            assert list(partial[partial.promised_date.isna()].outstanding_qty) == [5]
        assert view("2026-01-10").empty
        transaction.rollback()
