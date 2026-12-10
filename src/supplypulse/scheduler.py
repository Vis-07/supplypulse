"""Authoritative UTC daily scheduler with durable per-slot deduplication.

On recovery enqueue the latest due slot once, not every historical missed day.
Failed jobs stay failed for operator review; restarts never silently replay them.
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone

from supplypulse.db import get_connection

DAILY_STEPS = ["erp_ingest", "context_refresh", "dq_pre", "features", "forecast",
               "score", "dq_post", "alerts", "summary", "monitor"]


def due_slot(now, hour=5):
    now = now.astimezone(timezone.utc)
    due = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return due if now >= due else due - timedelta(days=1)


def tick(now=None):
    slot = due_slot(now or datetime.now(timezone.utc), int(os.getenv("DAILY_SCHEDULE_HOUR_UTC", "5")))
    key = "daily:" + slot.isoformat()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO serving.pipeline_jobs(steps,requested_by,schedule_key)
                VALUES (%s::jsonb,'scheduler',%s) ON CONFLICT(schedule_key) DO NOTHING RETURNING job_id""",
                        (json.dumps(DAILY_STEPS), key))
            row = cur.fetchone()
        conn.commit()
        return {"schedule_key": key, "enqueued": bool(row), "job_id": row[0] if row else None}
    finally:
        conn.close()


if __name__ == "__main__":
    while True:
        try:
            print(json.dumps(tick()), flush=True)
        except Exception as exc:
            print("Scheduler unavailable:", type(exc).__name__, flush=True)
        time.sleep(30)
