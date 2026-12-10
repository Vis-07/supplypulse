"""Ingestion health is separate from the dates of business events."""
import os
from datetime import datetime, timezone

from supplypulse.db import get_connection

DEFAULT_POLICY = {
    "suppliers": (True, 168), "orders": (True, 30), "shipments": (True, 30),
    "inventory": (True, 30), "demand": (True, 30),
    "weather": (False, 48), "portwatch": (False, 168), "indicators": (False, 960),
}


def record(source, success, received=0, accepted=0, rejected=0, batch_id=None, event_max_date=None, details=None):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO serving.feed_ingestion_health
                (source,last_success_at,status,received,accepted,rejected,batch_id,event_max_date,details)
                VALUES (%s,CASE WHEN %s THEN now() END,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(source) DO UPDATE SET last_attempt_at=now(),
                last_success_at=COALESCE(EXCLUDED.last_success_at,serving.feed_ingestion_health.last_success_at),
                status=EXCLUDED.status,received=EXCLUDED.received,accepted=EXCLUDED.accepted,
                rejected=EXCLUDED.rejected,batch_id=EXCLUDED.batch_id,
                event_max_date=COALESCE(EXCLUDED.event_max_date,serving.feed_ingestion_health.event_max_date),details=EXCLUDED.details""",
                        (source, success, "success" if success else "failed", received, accepted, rejected,
                         batch_id, event_max_date, details))
        conn.commit()
    finally:
        conn.close()


def assess(rows, now=None):
    now = now or datetime.now(timezone.utc)
    by_source = {r["source"]: r for r in rows}
    result = {}
    for source, (required, hours) in DEFAULT_POLICY.items():
        required = os.getenv("FEED_" + source.upper() + "_REQUIRED", str(required)).lower() == "true"
        hours = float(os.getenv("FEED_" + source.upper() + "_SLA_HOURS", str(hours)))
        row = by_source.get(source, {})
        stamp = row.get("last_success_at")
        age = (now - stamp).total_seconds() / 3600 if stamp is not None else None
        fresh = age is not None and 0 <= age <= hours
        coverage = True
        if source == "inventory":
            event = row.get("event_max_date")
            from datetime import date
            event = date.fromisoformat(str(event)[:10]) if event is not None else None
            coverage = event is not None and 0 <= (now.date() - event).days <= int(os.getenv("INVENTORY_COVERAGE_DAYS", "1"))
        if row.get("status") == "failed":
            reason = "Last import failed"
        elif row.get("status") != "success" or stamp is None:
            reason = "No successful import recorded"
        elif not fresh:
            reason = "Last success is outside the freshness window"
        elif not coverage:
            reason = "Inventory snapshot date is outside the coverage window"
        else:
            reason = "Within freshness window"
        healthy = row.get("status") == "success" and fresh and coverage
        result[source] = {"healthy": healthy, "required": required, "age_hours": age,
                          "sla_hours": hours, "status": "current" if healthy else "degraded",
                          "reason": reason,
                          "last_attempt_at": row["last_attempt_at"].isoformat() if row.get("last_attempt_at") else None,
                          "last_success_at": stamp.isoformat() if stamp else None,
                          "event_max_date": str(row.get("event_max_date") or "unknown"),
                          "received": row.get("received"), "accepted": row.get("accepted"),
                          "rejected": row.get("rejected")}
    return result
