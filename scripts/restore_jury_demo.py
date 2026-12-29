"""Load the packaged synthetic case into an empty, migrated local jury database."""
import argparse
import gzip
import hashlib
import json
from datetime import date
from pathlib import Path

from sqlalchemy import text

from supplypulse.config import get_settings
from supplypulse.data_gen.sample_integrity import repair_sample
from supplypulse.data_gen.sample_receipts import restore_receipts
from supplypulse.db import get_engine
from supplypulse.risk.planning_context import component_context
from supplypulse.risk.receipts import outstanding_receipts

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "data" / "sample" / "jury_2026-10-31.json.gz"
TABLES = (
    "dwh.dim_supplier", "dwh.dim_component", "dwh.dim_warehouse", "dwh.dim_carrier",
    "dwh.supplier_components", "dwh.supplier_dependencies", "dwh.fact_orders",
    "dwh.fact_shipments", "dwh.fact_inventory_daily", "dwh.fact_demand_daily",
    "features.supplier_daily", "features.stockpoint_daily",
    "serving.risk_scores_supplier", "serving.risk_scores_component",
    "serving.risk_scores_stockpoint", "serving.risk_scores_shipment", "serving.forecasts",
    "serving.alerts", "serving.alert_evidence", "serving.validation_results",
)


def fill_planning_details(conn, snapshot):
    updated = 0
    for alert in snapshot["tables"]["serving.alerts"]:
        if alert["entity_type"] != "component":
            continue
        day = date.fromisoformat(alert["as_of_date"])
        params = dict(cid=alert["entity_id"], wh=alert["warehouse_id"], day=day, aid=alert["alert_id"])
        inventory = conn.execute(text("""
            SELECT i.on_hand, i.avg_daily_usage, i.batch_id
            FROM serving.alerts a JOIN dwh.fact_inventory_daily i
              ON i.component_id=a.entity_id AND i.warehouse_id=a.warehouse_id AND i.date=a.as_of_date
            WHERE a.alert_id=:aid AND a.entity_type='component' AND a.entity_id=:cid
              AND a.warehouse_id=:wh AND a.as_of_date=:day
              AND COALESCE(a.planning_context, '{}'::jsonb)='{}'::jsonb
            FOR UPDATE OF a
        """), params).one_or_none()
        if inventory is None:
            continue
        receipts = outstanding_receipts(conn, day, component_id=params["cid"], warehouse_id=params["wh"])
        context = component_context(day, inventory.on_hand, inventory.avg_daily_usage, receipts)
        if inventory.batch_id:
            context["source_batches"] = sorted({*context["source_batches"], inventory.batch_id})
        conn.execute(text("UPDATE serving.alerts SET planning_context=CAST(:ctx AS jsonb) WHERE alert_id=:aid"),
                     {"ctx": json.dumps(context), "aid": alert["alert_id"]})
        updated += 1
    return updated


def restore(repair_only=False):
    settings = get_settings()
    if settings.environment == "production" or not settings.postgres_db.startswith("supplypulse_demo_"):
        raise SystemExit("Choose an empty non-production database named supplypulse_demo_<name>.")
    with gzip.open(SNAPSHOT, "rt", encoding="utf-8") as stream:
        snapshot = json.load(stream)
    if snapshot["as_of"] != "2026-10-31" or set(snapshot["tables"]) != set(TABLES):
        raise ValueError("Unexpected jury snapshot format")
    with get_engine().begin() as conn, conn.connection.cursor() as cur:
        if repair_only:
            cur.execute("SELECT 1 FROM dwh.erp_ingestion_registry WHERE file_checksum=%s AND status='SUCCESS'",
                        (hashlib.sha256(SNAPSHOT.read_bytes()).hexdigest(),))
            if not cur.fetchone():
                raise ValueError("This database has no matching jury snapshot restore.")
            print(f"Restored {restore_receipts(cur)} historical receipts.")
            print(f"Filled planning details for {fill_planning_details(conn, snapshot)} alerts.")
            return
        for table in TABLES:
            rows = snapshot["tables"][table]
            # Table and column identifiers come from this allowlist and the installed schema.
            cur.execute(f"LOCK TABLE {table} IN SHARE ROW EXCLUSIVE MODE")
            guard = " WHERE carrier_id <> 'CARRIER_GEN'" if table == "dwh.dim_carrier" else ""
            cur.execute(f"SELECT EXISTS (SELECT 1 FROM {table}{guard})")
            if cur.fetchone()[0]:
                raise ValueError(f"Destination contains rows in {table}; choose a fresh database")
            if not rows:
                continue
            schema, name = table.split(".")
            cur.execute("SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position", (schema, name))
            columns = [key for (key,) in cur.fetchall() if key in rows[0]]
            if set(columns) != set(rows[0]) or any(set(row) != set(columns) for row in rows):
                raise ValueError(f"Snapshot columns do not match the installed {table} schema")
            names = ", ".join('"' + key.replace('"', '""') + '"' for key in columns)
            cur.execute(f"INSERT INTO {table} ({names}) SELECT {names} "
                        f"FROM json_populate_recordset(NULL::{table}, %s::json)", (json.dumps(rows),))
        for table, key in (("serving.alerts", "alert_id"), ("serving.alert_evidence", "evidence_id")):
            cur.execute(f"SELECT setval(pg_get_serial_sequence(%s,%s), max({key})) FROM {table}", (table, key))
        cur.execute("SELECT score,expected_loss FROM serving.alerts WHERE alert_id=1355 AND "
                    "entity_id='C246' AND warehouse_id='W01' AND status='open'")
        if not cur.fetchone():
            raise ValueError("Jury case is missing")
        row_count = sum(map(len, snapshot["tables"].values()))
        cur.execute(
            """INSERT INTO dwh.erp_ingestion_registry
               (file_name,file_checksum,entity_type,source_system,batch_id,row_count,valid_count,rejected_count,status)
               VALUES (%s,%s,'demo_snapshot','synthetic_demo_restore',%s,%s,%s,0,'SUCCESS')""",
            (SNAPSHOT.name, hashlib.sha256(SNAPSHOT.read_bytes()).hexdigest(), snapshot["as_of"], row_count, row_count),
        )
        restored = restore_receipts(cur)
        repair_sample(cur)
        fill_planning_details(conn, snapshot)
    print(f"Loaded {row_count:,} sample rows and {restored} historical receipts.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repair-planning", action="store_true",
                        help="Fill missing planning details in a previously restored jury demo.")
    restore(repair_only=parser.parse_args().repair_planning)
