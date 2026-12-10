"""Preview and commit warehouse CSVs through the same ERP validators and upserts."""
import csv
import hashlib
import io
import os
from contextlib import closing
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from supplypulse.db import get_connection
from supplypulse.ingestion.erp_loader import NATURAL_KEYS, REQUIRED_COLUMNS, ERPLoader, validate_warehouse_export

Kind = Literal["orders", "shipments", "inventory", "demand", "suppliers"]
TABLES = dict(orders="fact_orders", shipments="fact_shipments", inventory="fact_inventory_daily",
              demand="fact_demand_daily", suppliers="dim_supplier")


class CsvFile(BaseModel):
    name: str = Field(min_length=1, max_length=250)
    content: str = Field(min_length=1, max_length=2_000_000)


def parse_file(body, kind, loader):
    reader = csv.DictReader(io.StringIO(body.content.lstrip("\ufeff")), strict=True)
    fields = reader.fieldnames or []
    if len(fields) != len(set(fields)) or not all(fields):
        raise ValueError("Use unique, nonempty column headers.")
    missing = set(REQUIRED_COLUMNS[kind]) - set(fields)
    if missing:
        raise ValueError("Missing columns: " + ", ".join(sorted(missing)))
    rows = []
    identities = {}
    for row in reader:
        if len(rows) >= 5000:
            raise ValueError("Import up to 5,000 rows at a time.")
        if None in row or None in row.values():
            raise ValueError(f"Column count differs on line {reader.line_num}.")
        if any(not row[k].strip() for k in REQUIRED_COLUMNS[kind]):
            raise ValueError(f"A required value is blank on line {reader.line_num}.")
        row = {key: value.strip() or None for key, value in row.items()}
        for key in ("po_date","ship_date","shipped_date","promised_date","promised_arrival","actual_arrival","state_date","date"):
            if row.get(key):
                try:
                    date.fromisoformat(row[key])
                except ValueError as exc:
                    raise ValueError(f"Line {reader.line_num}: {key} needs a date in YYYY-MM-DD format.") from exc
        for key in ("qty_ordered","qty_shipped","qty_received","on_hand","on_order","safety_stock",
                    "reorder_point","unit_price","avg_daily_usage","demand_qty"):
            if row.get(key) is not None:
                try:
                    value = Decimal(row[key])
                    if not value.is_finite() or value < 0 or (key not in
                            ("unit_price","avg_daily_usage","demand_qty") and value != value.to_integral_value()):
                        raise InvalidOperation
                except InvalidOperation as exc:
                    raise ValueError(f"Line {reader.line_num}: invalid {key} quantity or price.") from exc
        if kind == "shipments":
            if bool(row.get("actual_arrival")) != (row.get("qty_received") is not None):
                raise ValueError(f"Line {reader.line_num}: provide both actual_arrival and qty_received for a receipt.")
            ship_day = row.get("ship_date") or row.get("shipped_date")
            if not ship_day or (row.get("actual_arrival") and row["actual_arrival"] < ship_day):
                raise ValueError(f"Line {reader.line_num}: check the shipment and receipt dates.")
        if kind in ("shipments","orders"):
            key = row[NATURAL_KEYS[kind][0]]
            identity = row["order_id"] if kind == "shipments" else (row["supplier_id"],row["component_id"],row["warehouse_id"])
            if identities.setdefault(key, identity) != identity:
                raise ValueError(f"Line {reader.line_num}: conflicting references for {key}.")
        rows.append(row)
    if not rows:
        raise ValueError("Include at least one data row.")
    frame = pd.DataFrame(rows)
    scope = os.getenv("ERP_PILOT_WAREHOUSE")
    if scope:
        validate_warehouse_export(frame, kind, scope)
    clean, result = loader.ingest_records(kind, frame, upsert_to_db=False)
    return rows, clean, result


def build_router(permission, invalidate):
    router = APIRouter()

    @router.post("/warehouse-files/{kind}/{operation}")
    def upload(kind: Kind, operation: Literal["preview", "save"], body: CsvFile,
               user=Depends(permission("erp.ingest"))):
        digest = hashlib.sha256((kind+"\n"+body.content).encode()).hexdigest()
        loader = ERPLoader(source_system="warehouse_csv_"+user.user)
        try:
            rows, clean, result = parse_file(body, kind, loader)
        except (ValueError, csv.Error, KeyError) as exc:
            raise HTTPException(422, str(exc)) from exc
        feedback = dict(total=len(rows), preview=rows[:8], rejected=result.rejected_count,
                        duplicates=result.duplicate_count, errors=result.errors[:12])
        if result.errors or result.rejected_count:
            return dict(feedback, status="invalid")
        table = TABLES[kind]
        keys = NATURAL_KEYS[kind]
        payload = clean.to_json(orient="records", date_format="iso")
        source = f"json_populate_recordset(NULL::dwh.{table}, %s::json)"
        with closing(get_connection()) as conn, conn, conn.cursor() as cur:
            saving = operation == "save"
            if saving:
                cur.execute("SELECT pg_advisory_xact_lock(%s)", (int(digest[:15],16),))
                cur.execute("SELECT batch_id FROM dwh.erp_ingestion_registry WHERE file_checksum=%s AND status='SUCCESS'", (digest,))
                previous = cur.fetchone()
                if previous:
                    return dict(feedback, status="already imported", added=0, updated=0, batch_id=previous[0])
                cur.execute(f"LOCK TABLE dwh.{table} IN SHARE ROW EXCLUSIVE MODE")
            refs = {"orders": [("supplier_id","dim_supplier"),("warehouse_id","dim_warehouse"),("component_id","dim_component")],
                    "shipments": [("order_id","fact_orders")],
                    "inventory": [("warehouse_id","dim_warehouse"),("component_id","dim_component")],
                    "demand": [("warehouse_id","dim_warehouse"),("component_id","dim_component")]}
            for key, master in refs.get(kind, []):
                cur.execute(f"SELECT DISTINCT src.{key} FROM {source} src LEFT JOIN dwh.{master} ref USING({key}) "
                            f"WHERE ref.{key} IS NULL LIMIT 8", (payload,))
                unknown = [r[0] for r in cur.fetchall()]
                if unknown:
                    raise HTTPException(422, f"Unknown {key}: {', '.join(unknown)}")
            if kind in ("orders","shipments"):
                identity = ["supplier_id","warehouse_id","component_id"] if kind == "orders" else ["order_id"]
                matches = " OR ".join(f"src.{col} IS DISTINCT FROM dst.{col}" for col in identity)
                cur.execute(f"SELECT src.{keys[0]} FROM {source} src JOIN dwh.{table} dst USING({keys[0]}) "
                            f"WHERE {matches} LIMIT 1",(payload,))
                bad = cur.fetchone()
                if bad:
                    raise HTTPException(422, f"{bad[0]} already belongs to a different order, supplier or stockpoint.")
            if not saving:
                return dict(feedback, status="ready")
            joined = ", ".join(keys)
            cur.execute(f"SELECT count(*) FROM (SELECT DISTINCT {joined} FROM {source}) src "
                        f"LEFT JOIN dwh.{table} dst USING({joined}) WHERE dst.{keys[0]} IS NULL", (payload,))
            added = cur.fetchone()[0]
            loader._upsert_to_db(kind, clean, connection=conn)
            cur.execute(f"SELECT count(*) FROM dwh.{table} WHERE batch_id=%s", (loader.batch_id,))
            written = cur.fetchone()[0]
            cur.execute("""INSERT INTO dwh.erp_ingestion_registry(file_name,file_checksum,entity_type,source_system,batch_id,
                row_count,valid_count,rejected_count,status) VALUES (%s,%s,%s,%s,%s,%s,%s,0,'SUCCESS')""",
                (body.name,digest,kind,loader.source_system,loader.batch_id,len(rows),len(clean)))
            event_col = dict(orders="po_date", shipments="ship_date", inventory="date", demand="date").get(kind)
            event_day = max(clean[event_col]) if event_col else None
            cur.execute("""INSERT INTO serving.feed_ingestion_health(source,last_success_at,status,received,accepted,rejected,batch_id,event_max_date)
                VALUES (%s,now(),'success',%s,%s,0,%s,%s) ON CONFLICT(source) DO UPDATE SET last_success_at=now(),
                last_attempt_at=now(),status='success',received=excluded.received,accepted=excluded.accepted,rejected=0,
                batch_id=excluded.batch_id,event_max_date=coalesce(excluded.event_max_date,feed_ingestion_health.event_max_date)""",
                (kind,len(rows),written,loader.batch_id,event_day))
        invalidate()
        return dict(feedback, status="imported", added=added, updated=written-added, batch_id=loader.batch_id)
    return router
