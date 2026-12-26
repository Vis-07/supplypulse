"""Airflow tasks for the dedicated wall-clock factory only."""

import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.streaming.business import day, setup
from supplypulse.streaming.calendar_day import tick, today
from supplypulse.streaming.erp import active
from supplypulse.streaming.reconciliation import reconcile
from supplypulse.streaming.workspaces import LIVE

FEEDS = {
    "weather": ["Weather"],
    "maritime": ["PortWatch ports", "PortWatch chokepoints"],
    "news": ["News"],
    "economic": ["World Bank LPI", "NY Fed GSCPI", "Commodity prices"],
}


def backup():
    path = Path("/opt/airflow/archives") / f"factory-{today()}.dump"
    temp = path.with_suffix(".partial")
    env = dict(os.environ, PGPASSWORD=os.environ["POSTGRES_PASSWORD"])
    subprocess.run(
        ["pg_dump", "-Fc", "-h", env["POSTGRES_HOST"], "-U", env["POSTGRES_USER"], "-f", str(temp), LIVE], env=env, check=True
    )
    subprocess.run(["pg_restore", "--list", str(temp)], stdout=subprocess.DEVNULL, check=True)
    temp.replace(path)
    for old in sorted(path.parent.glob("factory-????-??-??.dump"))[:-7]:
        old.unlink()
    return f"Verified archive directory · {path.name}"


def recovery_targets(rows):
    """Retry only safe jobs after the normal task retry window."""
    transient = ("ConnectionError", "ReadTimeout", "ConnectTimeout", "Timeout", "HTTPError 5")
    for job, result, age in rows:
        if job not in {*FEEDS, "calendar", "quality"}:
            continue
        if result in {"Running", "Interrupted"} and age >= timedelta(minutes=25):
            yield job
        elif (job in FEEDS and age >= timedelta(minutes=5 if job in {"news", "weather"} else 30)
              and result.startswith("Failed")
              and any(reason in result for reason in transient)):
            yield job


def perform(engine, job):
    if job == "recovery":
        with engine.connect() as c:
            rows = c.execute(text("""
                SELECT job,result,now()-coalesce(finished,started) FROM serving.schedule_runs
                ORDER BY job
            """)).all()
        recovered, failed = [], []
        for target in recovery_targets(rows):
            try:
                run(target, recovering=True)
                recovered.append(target)
            except Exception:
                failed.append(target)
        if failed:
            raise ValueError("Recovery failed for " + ", ".join(failed))
        return "Recovered " + ", ".join(recovered) if recovered else "No recovery due"
    if job == "backup":
        return backup()
    if job == "calendar":
        count = 0
        while tick(engine):
            count += 1
        with engine.connect() as c:
            if day(c) != today():
                raise RuntimeError("Check calendar progress")
        return f"{today()} · advanced {count} day(s)"
    if job in FEEDS:
        from supplypulse.streaming.public import apply_ready, refresh

        results = refresh(engine, force=True, names=FEEDS[job])
        apply_ready(engine)
        if sorted(name for name, _, _ in results) != sorted(FEEDS[job]):
            raise ValueError("Incomplete public source results")
        if any(s not in {"ready", "stale"} for _, s, _ in results):
            raise ValueError("Check public source status: " + str(results))
        return " · ".join(f"{name} {status} ({count})" for name, status, count in results)
    if job in {"daily", "training"}:
        from supplypulse.streaming.briefing import refresh_briefing
        from supplypulse.streaming.continuous import monitor

        monitor(engine, train=job == "training", force=True)
        refresh_briefing(engine)
        with engine.connect() as c:
            row = c.execute(
                text("""SELECT report,candidate IS NOT NULL trained FROM serving.live_training
                         WHERE as_of_date=:d"""),
                dict(d=day(c)),
            ).first()
            return (
                f"{row.report['matured_rows']} completed observations · {len(row.report.get('drift_flags', []))} monitoring notes · "
                + ("Candidate available" if row.trained else "No new candidate")
                if row
                else "Waiting for complete outcomes"
            )
    if job in {"quality", "review"}:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c:
            current = day(c)
            result = (
                c.execute(
                    text("""SELECT count(*) points,
             count(*) FILTER(WHERE i.on_hand<0 OR i.on_order<0 OR s.score IS NULL OR s.score NOT BETWEEN 0 AND 100
             OR d.demand_qty IS NULL OR d.demand_qty<0) invalid,
             (SELECT count(*) FROM serving.forecasts WHERE generated_on=:date) forecasts,
             (SELECT count(*) FROM serving.business_events WHERE state='failed') failed_events
             FROM dwh.fact_inventory_daily i LEFT JOIN serving.risk_scores_stockpoint s
             ON i.component_id=s.component_id AND i.warehouse_id=s.warehouse_id AND s.as_of_date=i.date
             LEFT JOIN dwh.fact_demand_daily d ON d.date=i.date AND d.component_id=i.component_id AND d.warehouse_id=i.warehouse_id
             WHERE i.date=:date"""),
                    dict(date=current),
                )
                .mappings()
                .one()
            )
            if result.invalid or not result.points or not result.forecasts or result.failed_events:
                raise ValueError(str(dict(result)))
            checked = reconcile(c, current)
            previous = current - timedelta(days=1)
            if c.scalar(text("""SELECT EXISTS(SELECT 1 FROM serving.processed_events
                    WHERE event_type='factory.day' AND details->>'snapshot'=CAST(:d AS text))"""), {"d": previous}):
                checked += reconcile(c, previous)
            summary = f"{checked} balances reconciled through {current}"
            if job == "review":
                return (
                    summary + " · " + str(dict(result))
                    + " · last 30 days "
                    + str(
                        c.execute(
                            text("""SELECT count(*) events,
                   count(*) FILTER (WHERE state='applied') applied FROM serving.business_events
                   WHERE created>now()-interval '30 days'""")
                        ).one()
                    )
                )
            return f"{summary} · {result.points} points · {result.invalid} invalid · {result.forecasts} forecasts"
    raise ValueError("Unknown job")


def run(job, *, recovering=False):
    engine = get_engine()
    if not active() or engine.url.database != LIVE or os.getenv("OPERATING_MODE") != "real":
        raise RuntimeError("Requires real-time synthetic workspace")
    with engine.begin() as c:
        c.execute(text("SELECT pg_advisory_xact_lock(7823490)"))
        setup(c)
        if recovering:
            row = c.execute(text("""SELECT job,result,now()-coalesce(finished,started)
                FROM serving.schedule_runs WHERE job=:j FOR UPDATE"""), {"j": job}).first()
            if not row or not list(recovery_targets([row])):
                return
        started = c.scalar(
            text("""INSERT INTO serving.schedule_runs(job,started,result) VALUES(:j,clock_timestamp(),'Running')
        ON CONFLICT(job) DO UPDATE SET started=excluded.started,finished=NULL,result='Running' RETURNING started"""),
            dict(j=job),
        )
    result = "Interrupted"
    try:
        result = perform(engine, job)
        print(result)
    except Exception as exc:
        result = "Failed · " + (str(exc)[:250] if type(exc) is ValueError else type(exc).__name__)
        raise
    finally:
        with engine.begin() as c:
            c.execute(text("""UPDATE serving.schedule_runs SET finished=now(),result=:r
                WHERE job=:j AND started=:started"""), dict(j=job, r=result, started=started))


if __name__ == "__main__":
    run(sys.argv[1])
