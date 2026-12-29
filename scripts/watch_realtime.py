"""Local, finite 24-hour read-only Real-time reliability sampler. Run from the repository root."""
import argparse
import ctypes
import json
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
import requests
from dotenv import dotenv_values


def on_ac_power():
    # SYSTEM_POWER_STATUS is four bytes followed by two DWORDs. Byte 0 is ACLineStatus.
    status = (ctypes.c_ubyte * 12)()
    return bool(ctypes.windll.kernel32.GetSystemPowerStatus(status)) and status[0] == 1


@contextmanager
def idle_guard(enabled):
    """Keep only the system awake while plugged in. Never request the display or override manual sleep."""
    active = False

    def update():
        nonlocal active
        if enabled:
            needed = on_ac_power()
            if needed != active:
                # ES_CONTINUOUS, with ES_SYSTEM_REQUIRED only on AC power.
                if not ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | int(needed)):
                    raise OSError("Could not update the Windows idle sleep request")
                active = needed
        return active

    try:
        yield update
    finally:
        if active:
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)


SQL = """
SELECT (SELECT max(date) FROM dwh.fact_inventory_daily) operating_day,
       (SELECT count(*) FROM serving.business_events WHERE state='failed') failed_events,
       (SELECT count(*) FROM serving.business_events WHERE state IN ('pending','sent')
            AND created<now()-interval '90 seconds') overdue_events,
       (SELECT count(*) FROM serving.business_events WHERE state='applied') applied,
       (SELECT count(*) FROM serving.live_sources WHERE status='error') feed_errors,
       (SELECT json_object_agg(name,reason) FROM serving.live_sources WHERE status='error') feed_failures,
       (SELECT array_agg(job ORDER BY job) FROM serving.schedule_runs WHERE result LIKE 'Failed%'
            OR result='Interrupted' OR (result='Running' AND started<now()-interval '25 minutes')) affected_jobs,
       (SELECT count(*) FROM serving.schedule_runs WHERE result LIKE 'Failed%' OR result='Interrupted'
            OR (result='Running' AND started<now()-interval '25 minutes')) bad_jobs,
       (SELECT result FROM serving.schedule_runs WHERE job='quality') quality,
       (SELECT extract(epoch FROM now()-heartbeat)::int FROM serving.business_control WHERE id=1) worker_age,
       (SELECT extract(epoch FROM now()-started)::int FROM serving.schedule_runs WHERE job='calendar') calendar_age
"""


def sample(cfg):
    row = {"timestamp": datetime.now(timezone.utc).isoformat()}
    for name, endpoint in (("api", "8000/health"), ("dashboard", "8050/login")):
        try:
            response = requests.get("http://127.0.0.1:" + endpoint, timeout=5, allow_redirects=False)
            row[name] = response.status_code
            row[name + "_ms"] = round(response.elapsed.total_seconds() * 1000)
        except requests.RequestException as exc:
            row[name] = type(exc).__name__
    try:
        db = psycopg2.connect(host="127.0.0.1", port=15432, dbname="supplypulse_demo_streamlive",
                              user=cfg["POSTGRES_USER"], password=cfg["POSTGRES_PASSWORD"],
                              options="-c statement_timeout=5000 -c default_transaction_read_only=on", connect_timeout=5)
        try:
            with db.cursor() as c:
                c.execute(SQL)
                row.update(zip([x.name for x in c.description], c.fetchone()))
        finally:
            db.close()
    except (KeyError, psycopg2.Error) as exc:
        row["db_error"] = type(exc).__name__
    row["core_ok"] = (
        row["api"] == 200 and row["dashboard"] == 200 and "db_error" not in row
        and row["operating_day"] is not None
        and row["failed_events"] == row["overdue_events"] == 0
        and row["worker_age"] is not None and row["worker_age"] <= 90
        and row["calendar_age"] is not None and row["calendar_age"] <= 900
    )
    row["ok"] = row["core_ok"] and row["feed_errors"] == row["bad_jobs"] == 0
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--minutes", type=int, default=1440)
    parser.add_argument("--keep-awake-on-ac", action="store_true",
                        help="Request Windows idle sleep prevention only while on AC power")
    args = parser.parse_args()
    if args.keep_awake_on_ac and sys.platform != "win32":
        parser.error("--keep-awake-on-ac requires Windows")
    if args.minutes < 1:
        parser.error("minutes must be positive")
    cfg = dotenv_values(".env")
    start = time.time()
    count = failures = core_failures = 0
    gaps = []
    with args.output.open("x", encoding="utf8") as output, idle_guard(args.keep_awake_on_ac) as guard:
        slot = 0
        while slot <= args.minutes:
            time.sleep(max(0, start + slot * 60 - time.time()))
            actual = max(slot, int((time.time() - start) // 60))
            if actual > slot:
                gaps.append([slot, min(actual - 1, args.minutes)])
            slot = actual
            if slot > args.minutes:
                break
            guarded = guard()
            row = sample(cfg)
            row["idle_guard"] = guarded
            count += 1
            failures += int(not row["ok"])
            core_failures += int(not row["core_ok"])
            output.write(json.dumps(dict(row, minute=slot), default=str) + "\n")
            output.flush()
            slot += 1
    summary = dict(expected=args.minutes + 1, samples=count, missing=args.minutes + 1 - count,
                   missing_minute_ranges=gaps, unhealthy=failures, core_unhealthy=core_failures)
    args.output.with_suffix(".summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
    return int(bool(summary["missing"] or failures))


if __name__ == "__main__":
    raise SystemExit(main())
