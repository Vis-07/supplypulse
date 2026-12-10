"""Read-only operational diagnostics protected by monitoring permission."""
from fastapi import APIRouter, Depends, HTTPException

from supplypulse.db import get_connection
from supplypulse.ingestion.health import assess


def build_router(require_permission):
    router = APIRouter()

    @router.get("/operations/status")
    def status(user=Depends(require_permission("monitoring.read"))):
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM serving.feed_ingestion_health")
                columns = [d[0] for d in cur.description]
                feeds = assess([dict(zip(columns, row)) for row in cur.fetchall()])
                cur.execute("SELECT status,count(*) FROM serving.notification_outbox GROUP BY status")
                notifications = dict(cur.fetchall())
                cur.execute("SELECT status,count(*) FROM serving.pipeline_jobs GROUP BY status")
                jobs = dict(cur.fetchall())
                cur.execute("SELECT schedule_key,status,created_at,ended_at FROM serving.pipeline_jobs "
                            "WHERE schedule_key IS NOT NULL ORDER BY created_at DESC LIMIT 1")
                row = cur.fetchone()
                schedule = dict(zip([d[0] for d in cur.description], row)) if row else None
            return {"feeds": feeds, "notifications": notifications, "jobs": jobs, "latest_schedule": schedule,
                    "needs_attention": notifications.get("failed", 0) > 0 or jobs.get("failed", 0) > 0}
        finally:
            conn.close()

    @router.get("/models/provenance/{version}")
    def provenance(version: str, user=Depends(require_permission("monitoring.read"))):
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT metadata,first_scored_at FROM serving.model_score_provenance WHERE model_version=%s", (version,))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(404, "No recorded provenance for this model version")
                return {"metadata": row[0], "first_scored_at": row[1]}
        finally:
            conn.close()
    return router
