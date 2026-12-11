"""Receipt writes are exercised inside a rolled-back database transaction."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import text

from supplypulse.api.deliveries import Delivery, record_delivery
from supplypulse.api.main import app
from supplypulse.auth import create_access_token
from supplypulse.db import get_engine
from supplypulse.risk.delivery_refresh import refresh_delivery
from supplypulse.risk.receipts import outstanding_receipts


def test_viewer_cannot_post_delivery():
    token = create_access_token("reader", "viewer")
    response = TestClient(app).post("/v1/inventory/deliveries", headers={"Authorization": f"Bearer {token}"},
        json=dict(request_id=str(uuid4()), as_of_date="2026-10-31", component_id="C1",
                  warehouse_id="W1", order_id="P1", outstanding_qty=5, units=2))
    assert response.status_code == 403


def test_partial_delivery_retry_and_completion(db_ready, monkeypatch):
    with get_engine().connect() as conn:
        day = conn.scalar(text("SELECT max(date) FROM dwh.fact_inventory_daily"))
        orders = conn.execute(text("""SELECT o.component_id,o.warehouse_id,o.order_id,i.on_hand,
            i.avg_daily_usage FROM dwh.fact_orders o JOIN dwh.fact_inventory_daily i USING(component_id,warehouse_id)
            JOIN serving.risk_scores_stockpoint r USING(component_id,warehouse_id)
            WHERE i.date=:day AND r.as_of_date=:day AND o.status IN ('open','in_transit')
            AND o.qty_ordered>1 AND i.avg_daily_usage>0 AND o.po_date<=:day
            ORDER BY o.order_id LIMIT 100"""), {"day": day}).mappings().all()
        for order in orders:
            scope = dict(component_id=order["component_id"], warehouse_id=order["warehouse_id"])
            plan = outstanding_receipts(conn, day, **scope)
            lots = plan[plan.order_id == order["order_id"]]
            if len(lots) == 1 and lots.outstanding_qty.iloc[0] > 1 and lots.shipment_id.iloc[0]:
                break
        else:
            pytest.skip("Snapshot has no open single-lot shipment")
        lot = lots.iloc[0]
        quantity = int(lot.outstanding_qty)
        body = Delivery(request_id=uuid4(), as_of_date=day, order_id=lot.order_id, **scope,
                        shipment_id=lot.shipment_id, outstanding_qty=quantity, units=1)
        for change in ({"units": quantity + 1}, {"warehouse_id": "does-not-exist"}):
            with pytest.raises(HTTPException) as error:
                record_delivery(conn, body.model_copy(update=change), "test")
            assert error.value.status_code == 409
        def fail_scoring(*args):
            raise RuntimeError("Simulated model error")

        with monkeypatch.context() as patch:
            patch.setattr("supplypulse.api.deliveries._rescore", fail_scoring)
            with pytest.raises(RuntimeError, match="Simulated model error"), conn.begin_nested():
                record_delivery(conn, body, "test")
        partial = record_delivery(conn, body, "test")
        assert partial["remaining"] == quantity - 1
        assert record_delivery(conn, body, "test") == partial
        with pytest.raises(HTTPException):
            record_delivery(conn, body.model_copy(update={"request_id": uuid4()}), "test")
        final = body.model_copy(update=dict(request_id=uuid4(), outstanding_qty=quantity-1, units=quantity-1))
        result = record_delivery(conn, final, "test")
        assert result["remaining"] == 0
        assert lot.order_id not in outstanding_receipts(conn, day, **scope).order_id.values
        row = conn.execute(text("""SELECT i.on_hand,f.on_hand AS feature_stock,r.score,r.cover_days,
            o.qty_received,o.qty_ordered,o.status FROM dwh.fact_inventory_daily i
            JOIN features.stockpoint_daily f USING(component_id,warehouse_id)
            JOIN serving.risk_scores_stockpoint r USING(component_id,warehouse_id,as_of_date)
            JOIN dwh.fact_orders o USING(component_id,warehouse_id)
            WHERE o.order_id=:oid AND i.date=:day AND f.as_of_date=:day"""), {"oid": lot.order_id, "day": day}).one()
        assert row.on_hand == row.feature_stock == order["on_hand"] + quantity
        assert row.cover_days == pytest.approx(row.on_hand / order["avg_daily_usage"])
        assert row.score == pytest.approx(result["score"])
        assert row.qty_received == row.qty_ordered and row.status == "delivered"
        with conn.begin_nested():
            refreshed = refresh_delivery(conn, result["job_id"])
            assert refreshed["stockpoints"] >= 1 and refreshed["suppliers"] >= 1
            supplier_run = conn.scalar(text("""SELECT r.scoring_run_id FROM serving.risk_scores_supplier r
                JOIN dwh.fact_orders o USING(supplier_id) WHERE o.order_id=:order AND r.as_of_date=:day"""),
                {"order": lot.order_id, "day": day})
            assert supplier_run
            assert record_delivery(conn, final, "test") == result
