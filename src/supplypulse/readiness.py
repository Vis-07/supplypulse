"""Production traffic gate; historical demo output is not operational freshness."""
import os

import pandas as pd
from sqlalchemy import text

from supplypulse.models.provenance import stockpoint_version


def operational_readiness(engine):
    def read(sql):
        return pd.read_sql(text(sql), engine)
    checks = {}
    feeds = {}
    try:
        run = read("SELECT status, extract(epoch FROM(now()-ended_at))/3600 age "
                   "FROM serving.pipeline_runs ORDER BY started_at DESC LIMIT 1")
        checks["pipeline"] = (not run.empty and run.iloc[0].status == "success"
                              and pd.notna(run.iloc[0].age) and run.iloc[0].age <= float(os.getenv("READY_PIPELINE_HOURS", "30")))
        from supplypulse.ingestion.health import assess
        feeds = assess(read("SELECT * FROM serving.feed_ingestion_health").to_dict("records"))
        for name, feed in feeds.items():
            if feed["required"]:
                checks["ingestion_" + name] = feed["healthy"]
        schedule = read("""SELECT status, extract(epoch FROM(now()-ended_at))/3600 age
            FROM serving.pipeline_jobs WHERE schedule_key IS NOT NULL AND status='success'
            ORDER BY ended_at DESC LIMIT 1""")
        checks["scheduled_run"] = bool(not schedule.empty and schedule.iloc[0].age <= 30)
        dq = read("""SELECT DISTINCT ON(table_name,check_name) passed, details,
                     extract(epoch FROM(now()-checked_at))/3600 age FROM serving.dq_results
                     ORDER BY table_name,check_name,checked_at DESC""")
        critical = dq[~dq.details.fillna("").str.startswith("[WARNING]")]
        checks["data_quality"] = bool(not critical.empty and critical.passed.all()
                                      and critical.age.notna().all() and (critical.age <= 30).all())
        counts = read("""WITH latest AS (SELECT max(date) d FROM dwh.fact_inventory_daily)
            SELECT (SELECT count(*) FROM dwh.fact_inventory_daily i,latest WHERE i.date=latest.d) expected,
                   (SELECT count(*) FROM serving.risk_scores_stockpoint s JOIN dwh.fact_inventory_daily i
                    ON s.component_id=i.component_id AND s.warehouse_id=i.warehouse_id AND s.as_of_date=i.date
                    JOIN latest ON i.date=latest.d) scored,
                   (SELECT count(*) FROM dwh.dim_supplier) suppliers,
                   (SELECT count(*) FROM serving.risk_scores_supplier s,latest WHERE s.as_of_date=latest.d) scored_suppliers""").iloc[0]
        checks["coverage"] = bool(counts.expected > 0 and counts.scored == counts.expected
                                  and counts.suppliers > 0 and counts.scored_suppliers == counts.suppliers)
        from supplypulse.models.bundles import active_directory, verify
        from supplypulse.models.common import MODEL_DIR
        directory = active_directory(MODEL_DIR)
        if os.getenv("ENVIRONMENT") == "production":
            verify(directory)
        version = stockpoint_version(directory)
        checks["champion_artifacts"] = bool(version)
    except Exception:
        checks["dependency_checks"] = False
    return {"status": "ready" if checks and all(checks.values()) else "not_ready", "checks": checks, "feeds": feeds,
            "degraded_optional_feeds": [name for name, feed in feeds.items() if not feed["required"] and not feed["healthy"]]}
