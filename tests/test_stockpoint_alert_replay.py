"""Warehouse-level alert identity, immutable issuance evidence and data gaps."""
import uuid

import pandas as pd

from supplypulse.db import get_connection
from supplypulse.risk.generate import persist_alert_batch


def test_two_warehouses_replay_preserves_decision_and_evidence(db_ready, monkeypatch):
    monkeypatch.setenv("ALERT_CHANNELS", "email")
    cid = "warehouse-replay-" + uuid.uuid4().hex
    day = pd.Timestamp("2026-04-11")
    template = dict(entity_type="component", entity_id=cid, as_of_date=day, created_at=day,
                    driver_supplier_id=None, confirmed_signals="inventory,overdue", prev_level="medium",
                    new_level="high", score=70.0, priority=50.0, expected_loss=100.0, tti_days=3.0,
                    status="open", assigned_owner="planner", recommended_action="Check receipt",
                    prescriptive_action_options=None, backup_supplier_id=None, resolved_at=None)
    rows = [{**template, "alert_id": n, "warehouse_id": w} for n, w in enumerate(("W1", "W2"))]
    evidence = pd.DataFrame([
        dict(alert_id=n, event_time=day, signal_type="inventory", description=f"Local buffer at {w}",
             value=5., baseline=10., change_pct=None, source="inventory", contribution=1.,
             raw_shap=None, explanation_scale=None)
        for n, w in enumerate(("W1", "W2"))])
    conn = get_connection()
    try:
        initial = [r.copy() for r in rows]
        persist_alert_batch(initial, evidence.copy())
        ids = [r["alert_id"] for r in initial]
        assert len(set(ids)) == 2
        with conn.cursor() as cur:
            cur.execute("UPDATE serving.alerts SET status='acknowledged', assigned_owner='buyer' WHERE alert_id=%s", (ids[0],))
            cur.execute("INSERT INTO serving.audit_log(user_name,action,alert_id) VALUES ('buyer','acknowledge',%s)", (ids[0],))
        conn.commit()
        replay = [{**r, "score": 95., "expected_loss": 99999.} for r in rows]
        persist_alert_batch(replay, evidence.assign(description="Recomputed"))
        assert [r["alert_id"] for r in replay] == ids
        with conn.cursor() as cur:
            cur.execute("""SELECT a.warehouse_id, a.status, a.assigned_owner, e.description, a.score, a.expected_loss
                           FROM serving.alerts a JOIN serving.alert_evidence e USING (alert_id)
                           WHERE a.entity_id=%s ORDER BY a.warehouse_id""", (cid,))
            assert cur.fetchall() == [("W1", "acknowledged", "buyer", "Local buffer at W1", 70., 100.),
                                      ("W2", "open", "planner", "Local buffer at W2", 70., 100.)]
            cur.execute("SELECT count(*) FROM serving.audit_log WHERE alert_id=%s AND action='acknowledge'", (ids[0],))
            assert cur.fetchone()[0] == 1
            cur.execute("SELECT count(*) FROM serving.notification_outbox WHERE alert_id=ANY(%s)", (ids,))
            assert cur.fetchone()[0] == 2
        cleared = [{**r, "resolved_at": day + pd.Timedelta(days=2)} for r in rows]
        persist_alert_batch(cleared, evidence)
        assert [r["status"] for r in cleared] == ["acknowledged", "resolved"]
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM serving.audit_log WHERE alert_id IN (SELECT alert_id FROM serving.alerts WHERE entity_id=%s)",
                        (cid,))
            cur.execute("DELETE FROM serving.alerts WHERE entity_id=%s", (cid,))
        conn.commit()
        conn.close()


def test_score_gap_dates_include_unobserved_tail_for_each_warehouse(db_ready):
    cid = "warehouse-gap-" + uuid.uuid4().hex
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO dwh.dim_component(component_id,component_name) VALUES (%s,'Gap test')", (cid,))
            cur.execute("SELECT warehouse_id FROM dwh.dim_warehouse ORDER BY warehouse_id LIMIT 1")
            unscored = cur.fetchone()[0]
            cur.execute("""INSERT INTO dwh.fact_inventory_daily
                (date,warehouse_id,component_id,on_hand,safety_stock,avg_daily_usage)
                VALUES ('2099-04-04',%s,%s,5,3,1)""", (unscored,cid))
            for warehouse, day in [("W1", "2099-04-01"), ("W1", "2099-04-04"), ("W2", "2099-04-06")]:
                cur.execute("INSERT INTO features.stockpoint_daily(component_id,warehouse_id,as_of_date) VALUES (%s,%s,%s)",
                            (cid, warehouse, day))
                cur.execute("""INSERT INTO serving.risk_scores_stockpoint(component_id,warehouse_id,as_of_date,score,level)
                               VALUES (%s,%s,%s,70,'high')""", (cid, warehouse, day))
            cur.execute("""SELECT warehouse_id,missing_from::text,missing_to::text,missing_days
                           FROM serving.stockpoint_snapshot_gaps() WHERE component_id=%s ORDER BY 1,2""", (cid,))
            assert cur.fetchall() == sorted([(unscored, "2099-04-04", "2099-04-06", 3),
                                             ("W1", "2099-04-02", "2099-04-03", 2),
                                             ("W1", "2099-04-05", "2099-04-06", 2)])
    finally:
        conn.rollback()
        conn.close()
