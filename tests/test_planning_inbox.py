"""Deadline ranking, issue-day exposure and durable planner feedback."""
from contextlib import closing
from datetime import date, timedelta
from uuid import uuid4

import pandas as pd
from fastapi.testclient import TestClient
from psycopg2.extras import Json

from supplypulse.api import main
from supplypulse.dashboard import inbox
from supplypulse.db import get_connection
from supplypulse.risk.planning_context import supplier_context


def test_supplier_exposure_depends_only_on_open_lots_and_issue_day_inventory():
    day = date(2026, 6, 1)
    base = dict(warehouse_id="W1", component_id="C", shipment_id=None, order_batch_id="orders")
    schedule = pd.DataFrame([
        dict(base, order_id="partial", supplier_id="S1", promised_date=pd.NaT, outstanding_qty=60,
             receipt_batch_ids=("first-receipt",)),
        dict(base, order_id="later", supplier_id="S1", promised_date=pd.Timestamp("2026-07-01"), outstanding_qty=90),
        dict(base, order_id="backup", supplier_id="S2", promised_date=pd.Timestamp("2026-06-03"), outstanding_qty=45,
             shipment_batch_id="backup-plan"),
    ])
    # 140 units of demand, 50 on hand and 45 timely units from a second supplier.
    snapshot = dict(date=day, component_id="C", warehouse_id="W1", on_hand=50, avg_daily_usage=10,
                    unit_cost=12, batch_id="closing-stock")
    history = [dict(snapshot, date=day - timedelta(days=i), on_hand=0) for i in range(1, 366)]
    current = supplier_context(day, "S1", schedule, pd.DataFrame([snapshot]))
    assert supplier_context(day, "S1", schedule, pd.DataFrame([snapshot, *history])) == current
    ctx, value = current
    assert (ctx["units_at_risk"], value, ctx["action_by"], ctx["order_ids"]) == (45, 540, "2026-06-10", ["partial"])
    assert ctx["source_batches"] == ["backup-plan", "closing-stock", "first-receipt", "orders"]
    assert inbox.evidence_age(ctx["evidence_as_of"], "2026-06-05").endswith("4d old")
    missing, value = supplier_context(day, "S1", schedule, pd.DataFrame([dict(snapshot, unit_cost=None)]))
    assert value is None and missing["partial_coverage"] and missing["units_at_risk"] == 45


def test_live_inbox_orders_by_action_date_and_records_planner_review(db_ready, monkeypatch):
    warehouse = "inbox-" + uuid4().hex
    route = "/v1/alerts"
    user = main.UserContext(user="case-buyer", role="planner")
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user, lambda: user)
    client = TestClient(main.app)
    with closing(get_connection()) as conn:
        try:
            ids = []
            with conn, conn.cursor() as cur:
                for entity, kind, deadline, loss in [("first", "component", "2026-06-04", 100),
                                                      ("later", "component", "2026-06-08", 5000),
                                                      ("pilot", "order", "2026-06-03", None)]:
                    cur.execute("""INSERT INTO serving.alerts(entity_type, entity_id, warehouse_id, as_of_date,
                          created_at, status, new_level, score, priority, expected_loss, planning_context, is_shadow, recommended_action)
                        VALUES (%s,%s,%s,'2026-06-01','2026-06-01','open','high',55,55,%s,%s,%s,'Check the receipt')
                        RETURNING alert_id""", (kind, entity, warehouse, loss, Json({"action_by": deadline}), kind == "order"))
                    ids.append(cur.fetchone()[0])
            query = {"warehouse_id": warehouse}
            assert [a["alert_id"] for a in client.get(route, params=query).json()["alerts"]] == ids[:2]
            pilot = client.get(route, params={**query, "entity_type": "order"}).json()["alerts"]
            assert [a["alert_id"] for a in pilot] == ids[2:]
            path = f"{route}/{ids[2]}"
            review = {"outcome": "confirmed_risk", "note": "Supplier confirmed a missed dispatch"}
            assert client.put(path + "/review", json=review).status_code == 200
            assert client.get(path).json()["review_outcome"] == "confirmed_risk"
            history = client.get(path + "/history").json()["history"]
            assert history[0]["action"] == "planner_review" and history[0]["details"]["note"] == review["note"]
            assert client.put(path + "/review", json={"outcome": "invalid"}).status_code == 422
            user = main.UserContext(user="reader", role="viewer")
            assert client.put(path + "/review", json=review).status_code == 403
        finally:
            with conn, conn.cursor() as cur:
                cur.execute("""DELETE FROM serving.audit_log WHERE alert_id IN
                    (SELECT alert_id FROM serving.alerts WHERE warehouse_id=%s)""", (warehouse,))
                cur.execute("DELETE FROM serving.alerts WHERE warehouse_id=%s", (warehouse,))
