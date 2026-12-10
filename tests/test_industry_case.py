"""Exercise the valve case through the same PostgreSQL tables used by the dashboard."""
from datetime import time

from sqlalchemy import text

from supplypulse.data_gen.industry_case import COMPONENT, WAREHOUSE, reproduce
from supplypulse.db import get_engine


def test_single_source_replay_and_planner_decision(db_ready):
    # The caller owns this transaction. Closing the connection rolls back the rehearsal.
    with get_engine().connect() as conn:
        original = conn.execute(text("SELECT status FROM serving.alerts WHERE alert_id=1355")).scalar()
        result = reproduce(conn)
        assert conn.execute(text("""SELECT count(*) FROM serving.stockpoint_snapshot_gaps()
            WHERE component_id=:cid AND warehouse_id=:wh"""), {"cid": COMPONENT, "wh": WAREHOUSE}).scalar_one() == 0
        scores = {r["day"]: r for r in result["daily_scores"]}
        assert (scores["2026-10-24"]["score"], scores["2026-10-24"]["level"]) == (32.67, "medium")
        assert (scores["2026-10-31"]["score"], scores["2026-10-31"]["level"]) == (74.84, "high")
        aid = {"id": result["alert_id"]}
        alert = conn.execute(text("""SELECT prev_level, new_level, entity_id, warehouse_id, created_at,
            planning_context FROM serving.alerts WHERE alert_id=:id"""), aid).one()
        assert tuple(alert[:4]) == ("medium", "high", COMPONENT, WAREHOUSE)
        assert alert.created_at.time() == time.max
        assert alert.planning_context["alert_policy"] == {
            "raise_score": 65, "persistence_days": 2, "min_signals": 2, "first_qualifying_day": "2026-10-30"}
        evidence = conn.execute(text("""SELECT signal_type,event_time,value,contribution,description
            FROM serving.alert_evidence WHERE alert_id=:id"""), aid).all()
        assert {"lead_time", "overdue_order", "risk_change", "public_route_context"} <= {r.signal_type for r in evidence}
        measurements = {r.signal_type: r for r in evidence
                        if r.signal_type in {"inventory", "overdue_order", "lead_time", "late_deliveries"}}
        assert set(measurements) == {"inventory", "overdue_order", "lead_time", "late_deliveries"}
        assert all(r.event_time.date() == alert.created_at.date() for r in measurements.values())
        assert measurements["inventory"].value == 16 and "2026-10-24" in measurements["inventory"].description
        assert measurements["overdue_order"].value == 5 and "promised date of 2026-10-26" in measurements["overdue_order"].description
        assert "13.3 days" in measurements["lead_time"].description and "2026-10-28" in measurements["lead_time"].description
        assert measurements["late_deliveries"].value == 60 and "2026-10-29" in measurements["late_deliveries"].description
        public, = [r for r in evidence if r.signal_type == "public_route_context"]
        assert (public.event_time, public.value, public.contribution) == (alert.created_at, 46, 0)
        assert conn.execute(text("SELECT count(*) FROM serving.risk_scores_shipment WHERE shipment_id='SH-VALVE-100' AND score IS NOT NULL")).scalar_one() == 1
        forecast = conn.execute(text("SELECT yhat FROM serving.forecasts WHERE component_id='C-VALVE' ORDER BY forecast_date")).scalars().all()
        assert forecast == [10.0] * 30
        outcomes = result["comparison"]
        assert [outcomes[k]["expected_units_short_30d"] for k in ("baseline", "disruption", "mitigation")] == [
            56.266, 190.664, 90.664]
        assert [outcomes[k]["max_p_stockout_30d"] for k in ("baseline", "disruption", "mitigation")] == [
            0.858, 1.0, 1.0]
        conn.execute(text("UPDATE serving.alerts SET status='acknowledged' WHERE alert_id=:id"), aid)
        assert reproduce(conn) == result
        assert conn.execute(text("SELECT status FROM serving.alerts WHERE alert_id=:id"), aid).scalar_one() == "acknowledged"
        assert conn.execute(text("SELECT count(*) FROM serving.alert_evidence WHERE alert_id=:id"), aid).scalar_one() == len(evidence)
        assert conn.execute(text("SELECT status FROM serving.alerts WHERE alert_id=1355")).scalar() == original
