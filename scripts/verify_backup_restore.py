"""Local Docker restore drill into a NEW audit database; never overwrite a target."""
import argparse
import json
import os
import subprocess
from pathlib import Path

from psycopg2 import sql

from supplypulse.config import get_settings
from supplypulse.db import get_connection


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True)
    parser.add_argument("--container", default="supplypulse-postgres")
    args = parser.parse_args()
    settings = get_settings()
    if settings.environment == "production" or not args.target.startswith("supplypulse_audit_"):
        raise SystemExit("Use a non-production source and a new supplypulse_audit_ target")
    tables = ["dwh.dim_supplier", "dwh.fact_orders", "dwh.fact_shipments", "dwh.fact_inventory_daily",
              "dwh.fact_demand_daily", "serving.alerts", "serving.model_score_provenance"]
    conn = get_connection()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname=%s", (args.target,))
            if cur.fetchone():
                raise SystemExit("Target already exists; refusing overwrite")
            source_counts = {}
            for table in tables:
                cur.execute("SELECT count(*) FROM " + table)
                source_counts[table] = cur.fetchone()[0]
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(args.target)))
    finally:
        conn.close()
    output = Path("scratch")
    output.mkdir(exist_ok=True)
    archive = output / (args.target + ".dump")
    with archive.open("wb") as stream:
        subprocess.run(["docker", "exec", args.container, "pg_dump", "-U", settings.postgres_user,
                        "-Fc", "--no-owner", settings.postgres_db], stdout=stream, check=True)
    with archive.open("rb") as stream:
        subprocess.run(["docker", "exec", "-i", args.container, "pg_restore", "-U", settings.postgres_user,
                        "--no-owner", "--exit-on-error", "-d", args.target], stdin=stream, check=True)
    os.environ["POSTGRES_DB"] = args.target
    restored = {}
    with get_connection() as conn, conn.cursor() as cur:
        for table in tables:
            cur.execute("SELECT count(*) FROM " + table)
            restored[table] = cur.fetchone()[0]
    assert source_counts == restored, "Restored counts differ"
    report = {"status": "passed", "target": args.target, "data_kind": "local_synthetic_test_database",
              "row_counts": restored, "archive": str(archive), "scope": "Database dump/restore and row counts; not full disaster recovery"}
    (output / "backup-restore-verification.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
