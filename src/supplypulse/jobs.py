"""Durable API pipeline requests, serialized across worker replicas by PostgreSQL."""
import json
import logging
import time

from supplypulse.db import get_connection


def enqueue(steps, user):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO serving.pipeline_jobs(steps,requested_by) VALUES (%s::jsonb,%s) RETURNING job_id",
                        (json.dumps(steps), user))
            jid = cur.fetchone()[0]
        conn.commit()
        return jid
    finally:
        conn.close()


def work_once(*, check_recovery=False):
    from supplypulse.pipeline import run
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(7823461)")
            if not cur.fetchone()[0]:
                return False
            # The global worker lock proves no prior worker remains alive. Do not
            # blindly replay potentially partially completed side effects.
            cur.execute("""UPDATE serving.pipeline_jobs SET status='queued' WHERE status='running'
                           AND steps='["delivery_risk_refresh"]'::jsonb""")
            cur.execute("UPDATE serving.pipeline_jobs SET status='failed',ended_at=now(), "
                        "result='{\"error\":\"Worker interrupted; inspect pipeline runs before retrying\"}'::jsonb "
                        "WHERE status='running'")
            cur.execute("SELECT job_id,steps FROM serving.pipeline_jobs WHERE status='queued' ORDER BY job_id FOR UPDATE SKIP LOCKED LIMIT 1")
            row = cur.fetchone()
            if not row:
                if check_recovery:
                    from supplypulse.risk.generate import resolve_recovered
                    resolve_recovered(cur)
                conn.commit()
                return False
            jid, steps = row
            cur.execute("UPDATE serving.pipeline_jobs SET status='running',started_at=now() WHERE job_id=%s", (jid,))
        conn.commit()
        if steps == ["delivery_risk_refresh"]:
            from sqlalchemy import text

            from supplypulse.db import get_engine
            from supplypulse.risk.delivery_refresh import refresh_delivery
            try:
                with get_engine().begin() as tx:
                    result = refresh_delivery(tx, jid)
                    tx.execute(text("""UPDATE serving.pipeline_jobs SET status='success',ended_at=now(),
                        result=cast(:result AS jsonb) WHERE job_id=:id"""), {"result": json.dumps(result), "id": jid})
            except Exception:
                logging.exception("Delivery risk refresh failed for job %s", jid)
                with conn.cursor() as cur:
                    cur.execute("""UPDATE serving.pipeline_jobs SET
                        result=jsonb_build_object('attempts',coalesce((result->>'attempts')::int,0)+1),
                        status=CASE WHEN coalesce((result->>'attempts')::int,0)<2 THEN 'queued' ELSE 'failed' END,
                        ended_at=now() WHERE job_id=%s""", (jid,))
                conn.commit()
            return True
        try:
            result = run(steps)
        except Exception as exc:
            result = {"status": "failed", "error": type(exc).__name__}
        with conn.cursor() as cur:
            cur.execute("UPDATE serving.pipeline_jobs SET status=%s,ended_at=now(),result=%s::jsonb WHERE job_id=%s",
                        ("success" if result.get("status") == "success" else "failed", json.dumps(result, default=str), jid))
        conn.commit()
        return True
    finally:
        conn.close()  # Releases the advisory lock even on failure.


if __name__ == "__main__":
    next_recovery = 0
    while True:
        try:
            due = time.monotonic() >= next_recovery
            if not work_once(check_recovery=due) and due:
                next_recovery = time.monotonic() + 60
        except Exception as exc:
            print("Queue unavailable:", type(exc).__name__, flush=True)
        time.sleep(5)
