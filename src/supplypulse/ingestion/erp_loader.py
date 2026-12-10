"""Enterprise Resource Planning (ERP) Data Ingestion, Pydantic Validation & Lineage Engine.

Provides production-ready connectors to ingest, validate, deduplicate, and incrementally
upsert core operational supply chain data into PostgreSQL DWH:
- Suppliers (dwh.dim_supplier)
- Purchase Orders (dwh.fact_orders)
- Inbound Shipments (dwh.fact_shipments)
- Daily Stockpoint Inventory (dwh.fact_inventory_daily)
- Historical Component Demand (dwh.fact_demand_daily)

Schema adherence: Strictly matches sql/01_init_schema.sql and migrations/versions/001_initial_schema.py.
Persists lineage fields (source, batch_id) and propagates database write errors faithfully.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator

from supplypulse.db import get_connection, get_engine

log = logging.getLogger("supplypulse.erp_loader")


# -----------------------------------------------------------------------------
# 1. Pydantic Entity Validation Models
# -----------------------------------------------------------------------------
class SupplierEntity(BaseModel):
    supplier_id: str
    supplier_name: str
    country_iso3: str = Field(..., min_length=2, max_length=3)
    region: str | None = None
    lat: float | None = Field(None, ge=-90.0, le=90.0)
    lon: float | None = Field(None, ge=-180.0, le=180.0)
    tier: int = Field(1, ge=1, le=4)
    category: str | None = "General"
    payment_terms_days: int | None = 30
    financial_health_score: float = Field(80.0, ge=0.0, le=100.0)
    backup_supplier_id: str | None = None
    source: str | None = None
    batch_id: str | None = None
    source_system: str | None = None
    ingested_at: dt.datetime | None = None

    @field_validator("country_iso3")
    @classmethod
    def clean_iso3(cls, v: str) -> str:
        return v.strip().upper()


class OrderEntity(BaseModel):
    source_updated_at: dt.datetime | None = None
    order_id: str
    supplier_id: str
    component_id: str
    warehouse_id: str
    po_date: dt.date
    promised_date: dt.date | None = None
    qty_ordered: int = Field(..., gt=0)
    unit_price: float = Field(..., ge=0.0)
    qty_received: int | None = Field(None, ge=0)
    status: str = "pending"
    state_date: dt.date | None = None
    source: str | None = None
    batch_id: str | None = None
    source_system: str | None = None
    ingested_at: dt.datetime | None = None


class ShipmentEntity(BaseModel):
    source_updated_at: dt.datetime | None = None
    shipment_id: str
    order_id: str
    carrier_id: str = "CARRIER_GEN"
    mode: Literal["sea", "ocean", "air", "road", "rail", "truck", "ground", "courier", "multimodal"] = "sea"
    origin_port: str = "Shanghai"
    destination_port: str = "Nhava Sheva"
    ship_date: dt.date
    promised_arrival: dt.date | None = None
    actual_arrival: dt.date | None = None
    qty_shipped: int | None = Field(default=None, ge=0)
    qty_received: int | None = Field(default=None, ge=0)
    delay_days: float | None = None
    status: str = "in_transit"
    source: str | None = None
    batch_id: str | None = None
    source_system: str | None = None
    ingested_at: dt.datetime | None = None

    @field_validator("carrier_id", mode="before")
    @classmethod
    def default_carrier(cls, v):
        if not v or str(v).strip() in ("", "None", "nan"):
            return "CARRIER_GEN"
        return str(v).strip()


class InventoryEntity(BaseModel):
    date: dt.date
    warehouse_id: str
    component_id: str
    on_hand: int = Field(..., ge=0)
    on_order: int = Field(0, ge=0)
    safety_stock: int = Field(..., ge=0)
    reorder_point: int | None = Field(default=None, ge=0)
    avg_daily_usage: float = Field(10.0, ge=0.1)
    source: str | None = None
    batch_id: str | None = None
    source_system: str | None = None
    ingested_at: dt.datetime | None = None


class DemandEntity(BaseModel):
    date: dt.date
    warehouse_id: str
    component_id: str
    demand_qty: float = Field(..., ge=0.0)
    promo_flag: bool = False
    source: str | None = None
    batch_id: str | None = None
    source_system: str | None = None
    ingested_at: dt.datetime | None = None


PYDANTIC_SCHEMAS = {
    "suppliers": SupplierEntity,
    "orders": OrderEntity,
    "shipments": ShipmentEntity,
    "inventory": InventoryEntity,
    "demand": DemandEntity,
}


@dataclass
class IngestionResult:
    entity_type: str
    total_received: int
    valid_count: int
    duplicate_count: int
    rejected_count: int
    upserted_count: int
    failed_db_writes: int = 0
    is_valid: bool = True
    errors: list[str] = field(default_factory=list)
    source_system: str = "erp_connector"
    batch_id: str = ""
    ingested_at: str = field(default_factory=lambda: dt.datetime.now(dt.timezone.utc).isoformat())


# -----------------------------------------------------------------------------
# 2. Required Columns & Natural Keys
# -----------------------------------------------------------------------------
REQUIRED_COLUMNS = {
    "suppliers": ["supplier_id", "supplier_name", "country_iso3"],
    "orders": ["order_id", "supplier_id", "component_id", "warehouse_id", "po_date", "qty_ordered", "unit_price"],
    "shipments": ["shipment_id", "order_id"],
    "inventory": ["date", "warehouse_id", "component_id", "on_hand", "safety_stock"],
    "demand": ["date", "warehouse_id", "component_id", "demand_qty"],
}

NATURAL_KEYS = {
    "suppliers": ["supplier_id"],
    "orders": ["order_id"],
    "shipments": ["shipment_id"],
    "inventory": ["date", "warehouse_id", "component_id"],
    "demand": ["date", "warehouse_id", "component_id"],
}


# -----------------------------------------------------------------------------
# 3. Dedicated Data Cleaners with Canonical Schema Mapping
# -----------------------------------------------------------------------------
def _clean_numeric_field(series: pd.Series, default: Any = None, is_int: bool = False) -> list[Any]:
    """Clean a numeric field:
    - Genuinely absent values (empty string, None, NaN, 'null') get replaced with default.
    - Valid numbers get cast to float or int.
    - Malformed supplied values (e.g. 'unknown', 'invalid', 'abc') are preserved as strings
      so that Pydantic validation rejects the malformed record.
    """
    out: list[Any] = []
    for val in series:
        if val is None or pd.isna(val) or (isinstance(val, str) and val.strip().lower() in ("", "nan", "none", "null")):
            out.append(default)
        else:
            try:
                num = float(val)
                if np.isnan(num):
                    out.append(default)
                elif is_int:
                    out.append(int(num) if num.is_integer() else num)
                else:
                    out.append(float(num))
            except (ValueError, TypeError):
                # Preserve the malformed string so Pydantic validation strictly fails on it
                out.append(val)
    return out


def _validate_and_clean_suppliers(df: pd.DataFrame, source: str, batch_id: str = "") -> tuple[pd.DataFrame, list[str]]:
    errors = []
    df = df.copy()
    for col in REQUIRED_COLUMNS["suppliers"]:
        if col not in df.columns:
            errors.append(f"Missing required supplier column: {col}")
    if errors:
        return pd.DataFrame(), errors

    df["supplier_id"] = df["supplier_id"].astype(str).str.strip()
    df["supplier_name"] = df["supplier_name"].astype(str).str.strip()
    df["country_iso3"] = df["country_iso3"].astype(str).str.strip().str.upper()

    if "region" in df.columns:
        df["region"] = df["region"].astype(str).str.strip().replace({"": None, "nan": None, "None": None, "null": None})
    else:
        df["region"] = None

    if "lat" in df.columns:
        df["lat"] = _clean_numeric_field(df["lat"], default=None, is_int=False)
    else:
        df["lat"] = None

    if "lon" in df.columns:
        df["lon"] = _clean_numeric_field(df["lon"], default=None, is_int=False)
    else:
        df["lon"] = None

    if "tier" in df.columns:
        df["tier"] = _clean_numeric_field(df["tier"], default=1, is_int=True)
    else:
        df["tier"] = 1

    if "category" not in df.columns:
        df["category"] = "General"

    if "payment_terms_days" in df.columns:
        df["payment_terms_days"] = _clean_numeric_field(df["payment_terms_days"], default=30, is_int=True)
    else:
        df["payment_terms_days"] = 30

    if "financial_health_score" in df.columns:
        df["financial_health_score"] = _clean_numeric_field(df["financial_health_score"], default=80.0, is_int=False)
    else:
        df["financial_health_score"] = 80.0

    if "backup_supplier_id" in df.columns:
        df["backup_supplier_id"] = df["backup_supplier_id"].astype(str).str.strip().replace({"": None, "nan": None, "None": None, "null": None})
    else:
        df["backup_supplier_id"] = None

    df["source"] = source
    df["source_system"] = source
    df["batch_id"] = batch_id
    df["ingested_at"] = dt.datetime.now(dt.timezone.utc)
    return df, errors


def _validate_and_clean_orders(df: pd.DataFrame, source: str, batch_id: str = "") -> tuple[pd.DataFrame, list[str]]:
    errors = []
    df = df.copy()
    for col in REQUIRED_COLUMNS["orders"]:
        if col not in df.columns:
            errors.append(f"Missing required order column: {col}")
    if errors:
        return pd.DataFrame(), errors

    df["order_id"] = df["order_id"].astype(str).str.strip()
    df["supplier_id"] = df["supplier_id"].astype(str).str.strip()
    df["component_id"] = df["component_id"].astype(str).str.strip()
    df["warehouse_id"] = df["warehouse_id"].astype(str).str.strip()

    df["po_date"] = pd.to_datetime(df["po_date"], errors="coerce").dt.date

    # Schema mapping: accept promised_delivery_date as alias for canonical promised_date
    if "promised_date" in df.columns:
        df["promised_date"] = pd.to_datetime(df["promised_date"], errors="coerce").dt.date
    elif "promised_delivery_date" in df.columns:
        df["promised_date"] = pd.to_datetime(df["promised_delivery_date"], errors="coerce").dt.date
    else:
        df["promised_date"] = None

    df["qty_ordered"] = _clean_numeric_field(df["qty_ordered"], default=None, is_int=True)
    df["unit_price"] = _clean_numeric_field(df["unit_price"], default=None, is_int=False)
    if "qty_received" in df.columns:
        df["qty_received"] = _clean_numeric_field(df["qty_received"], default=None, is_int=True)
    else:
        df["qty_received"] = None

    if "status" in df.columns:
        df["status"] = df["status"].astype(str)
    else:
        df["status"] = "pending"

    # Filter out invalid records
    invalid_mask = df["po_date"].isna()
    if invalid_mask.any():
        errors.append(f"Filtered {int(invalid_mask.sum())} orders with invalid po_date")
        df = df[~invalid_mask]

    df["source"] = source
    df["source_system"] = source
    df["batch_id"] = batch_id
    df["ingested_at"] = dt.datetime.now(dt.timezone.utc)
    return df, errors


def _validate_and_clean_shipments(df: pd.DataFrame, source: str, batch_id: str = "") -> tuple[pd.DataFrame, list[str]]:
    errors = []
    df = df.copy()

    # Ship date column check (accept either ship_date or shipped_date)
    has_ship_date = "ship_date" in df.columns or "shipped_date" in df.columns
    if not has_ship_date:
        errors.append("Missing required shipment column: ship_date (or shipped_date)")

    for col in REQUIRED_COLUMNS["shipments"]:
        if col not in df.columns and col != "shipped_date":
            errors.append(f"Missing required shipment column: {col}")
    if errors:
        return pd.DataFrame(), errors

    df["shipment_id"] = df["shipment_id"].astype(str).str.strip()
    df["order_id"] = df["order_id"].astype(str).str.strip()

    # Schema mapping: ship_date (canonical in dwh.fact_shipments)
    if "ship_date" in df.columns:
        df["ship_date"] = pd.to_datetime(df["ship_date"], errors="coerce").dt.date
    else:
        df["ship_date"] = pd.to_datetime(df["shipped_date"], errors="coerce").dt.date

    if "promised_arrival" not in df:
        df["promised_arrival"] = None

    if "actual_arrival" in df.columns:
        df["actual_arrival"] = pd.to_datetime(df["actual_arrival"], errors="coerce").dt.date
    else:
        df["actual_arrival"] = None

    if "delay_days" in df.columns:
        df["delay_days"] = _clean_numeric_field(df["delay_days"], default=None, is_int=False)
    else:
        df["delay_days"] = None

    # Schema mapping: mode (canonical in dwh.fact_shipments)
    if "mode" in df.columns:
        df["mode"] = df["mode"].astype(str).str.strip().str.lower()
    elif "shipping_mode" in df.columns:
        df["mode"] = df["shipping_mode"].astype(str).str.strip().str.lower()
    else:
        df["mode"] = "sea"

    if "carrier_id" in df.columns:
        df["carrier_id"] = df["carrier_id"].fillna("CARRIER_GEN").astype(str).replace({"None": "CARRIER_GEN", "nan": "CARRIER_GEN", "": "CARRIER_GEN"})
    else:
        df["carrier_id"] = "CARRIER_GEN"
    if "status" in df.columns:
        df["status"] = df["status"].fillna("in_transit").astype(str).str.strip().replace("", "in_transit")
    else:
        df["status"] = "in_transit"
    df["origin_port"] = df["origin_port"].astype(str) if "origin_port" in df.columns else "Shanghai"
    df["destination_port"] = df["destination_port"].astype(str) if "destination_port" in df.columns else "Nhava Sheva"

    invalid_mask = df["ship_date"].isna()
    if invalid_mask.any():
        errors.append(f"Filtered {int(invalid_mask.sum())} shipments with invalid dates")
        df = df[~invalid_mask]

    df["source"] = source
    df["source_system"] = source
    df["batch_id"] = batch_id
    df["ingested_at"] = dt.datetime.now(dt.timezone.utc)
    return df, errors


def _validate_and_clean_inventory(df: pd.DataFrame, source: str, batch_id: str = "") -> tuple[pd.DataFrame, list[str]]:
    errors = []
    df = df.copy()
    for col in REQUIRED_COLUMNS["inventory"]:
        if col not in df.columns:
            errors.append(f"Missing required inventory column: {col}")
    if errors:
        return pd.DataFrame(), errors

    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    df["warehouse_id"] = df["warehouse_id"].astype(str).str.strip()
    df["component_id"] = df["component_id"].astype(str).str.strip()

    # Preserve invalid non-numeric values so Pydantic rejects them (never default malformed inputs to 0 or None)
    df["on_hand"] = _clean_numeric_field(df["on_hand"], default=None, is_int=True)
    df["on_order"] = _clean_numeric_field(df["on_order"], default=0, is_int=True) if "on_order" in df else 0
    df["safety_stock"] = _clean_numeric_field(df["safety_stock"], default=None, is_int=True)
    if "reorder_point" in df.columns:
        df["reorder_point"] = _clean_numeric_field(df["reorder_point"], default=None, is_int=True)
    else:
        df["reorder_point"] = [int(s * 1.5) if isinstance(s, (int, float)) and not pd.isna(s) else None for s in df["safety_stock"]]

    if "avg_daily_usage" in df.columns:
        df["avg_daily_usage"] = _clean_numeric_field(df["avg_daily_usage"], default=10.0, is_int=False)
    else:
        df["avg_daily_usage"] = 10.0

    invalid_mask = df["date"].isna()
    if invalid_mask.any():
        errors.append(f"Filtered {int(invalid_mask.sum())} inventory rows with invalid dates")
        df = df[~invalid_mask]

    df["source"] = source
    df["source_system"] = source
    df["batch_id"] = batch_id
    df["ingested_at"] = dt.datetime.now(dt.timezone.utc)
    return df, errors


def _validate_and_clean_demand(df: pd.DataFrame, source: str, batch_id: str = "") -> tuple[pd.DataFrame, list[str]]:
    """Clean and validate component customer demand data without silently clipping negative values."""
    errors = []
    df = df.copy()
    for col in REQUIRED_COLUMNS["demand"]:
        if col not in df.columns:
            errors.append(f"Missing required demand column: {col}")
    if errors:
        return pd.DataFrame(), errors

    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    df["warehouse_id"] = df["warehouse_id"].astype(str).str.strip()
    df["component_id"] = df["component_id"].astype(str).str.strip()
    # DO NOT clip negative values to 0; keep numeric so Pydantic validation rejects negative demand!
    df["demand_qty"] = _clean_numeric_field(df["demand_qty"], default=None, is_int=False)
    df["promo_flag"] = df["promo_flag"].astype(bool) if "promo_flag" in df.columns else False

    invalid_mask = df["date"].isna()
    if invalid_mask.any():
        errors.append(f"Filtered {int(invalid_mask.sum())} demand rows with invalid dates")
        df = df[~invalid_mask]

    df["source"] = source
    df["source_system"] = source
    df["batch_id"] = batch_id
    df["ingested_at"] = dt.datetime.now(dt.timezone.utc)
    return df, errors


CLEANERS = {
    "suppliers": _validate_and_clean_suppliers,
    "orders": _validate_and_clean_orders,
    "shipments": _validate_and_clean_shipments,
    "inventory": _validate_and_clean_inventory,
    "demand": _validate_and_clean_demand,
}


# -----------------------------------------------------------------------------
# 4. Dedicated ERP Loader Class
# -----------------------------------------------------------------------------
class ERPLoader:
    """Dedicated operational-data ingestion manager for ERP records with lineage & error checking."""

    def __init__(self, source_system: str = "erp_loader", raise_on_db_error: bool = True, batch_id: str | None = None):
        self.source_system = source_system
        self.raise_on_db_error = raise_on_db_error
        self.batch_id = batch_id or f"erp_{uuid.uuid4().hex[:12]}"

    def ingest_records(
        self,
        entity_type: Literal["suppliers", "orders", "shipments", "inventory", "demand"],
        data: list[dict[str, Any]] | pd.DataFrame,
        upsert_to_db: bool = True,
    ) -> tuple[pd.DataFrame, IngestionResult]:
        """Ingest, validate, deduplicate, and incrementally upsert operational records."""
        if entity_type not in CLEANERS:
            raise ValueError(f"Unknown entity_type '{entity_type}'. Choose from {list(CLEANERS.keys())}")

        df = pd.DataFrame(data) if isinstance(data, list) else data.copy()
        total_received = len(df)
        warehouse = os.getenv("ERP_PILOT_WAREHOUSE") if upsert_to_db else None
        if warehouse:
            if total_received:
                try:
                    validate_warehouse_export(df, entity_type, warehouse)
                except ValueError as exc:
                    self._record_health(entity_type, False, total_received, 0, total_received)
                    return df.iloc[0:0], IngestionResult(
                        entity_type=entity_type, total_received=total_received, valid_count=0, duplicate_count=0,
                        rejected_count=total_received, upserted_count=0, is_valid=False, errors=[str(exc)],
                        source_system=self.source_system, batch_id=self.batch_id,
                    )
        if total_received == 0:
            valid_empty = not (warehouse and entity_type == "inventory")
            if upsert_to_db:
                self._record_health(entity_type, entity_type != "inventory", 0, 0, 0)
            return df, IngestionResult(
                entity_type=entity_type,
                total_received=0,
                valid_count=0,
                duplicate_count=0,
                rejected_count=0,
                upserted_count=0,
                source_system=self.source_system,
                batch_id=self.batch_id,
                is_valid=valid_empty,
                errors=[] if valid_empty else ["An empty inventory snapshot has no warehouse coverage"],
            )

        cleaner = CLEANERS[entity_type]
        clean_df, errors = cleaner(df, self.source_system, self.batch_id)

        # ---------------------------------------------------------------------
        # Pydantic Row-Level Validation & Business Constraint Enforcement
        # ---------------------------------------------------------------------
        schema = PYDANTIC_SCHEMAS[entity_type]
        validated_records = []
        for idx, row in clean_df.iterrows():
            row_dict = {}
            for col, val in row.items():
                if pd.isna(val):
                    row_dict[col] = None
                else:
                    row_dict[col] = val
            row_dict.setdefault("source", self.source_system)
            row_dict.setdefault("source_system", self.source_system)
            row_dict.setdefault("batch_id", self.batch_id)
            row_dict.setdefault("ingested_at", dt.datetime.now(dt.timezone.utc))

            try:
                validated_model = schema.model_validate(row_dict)
                validated_records.append(validated_model.model_dump())
            except Exception as v_err:
                msg = f"Validation rejected row {idx}: {v_err}"
                errors.append(msg)

        if not validated_records:
            valid_df = pd.DataFrame(columns=clean_df.columns)
        else:
            valid_df = pd.DataFrame(validated_records)

        valid_before_dedup = len(valid_df)
        rejected_count = total_received - valid_before_dedup

        # Deduplication on natural keys
        keys = NATURAL_KEYS[entity_type]
        if entity_type in {"orders", "shipments"} and not valid_df.empty:
            # Keep distinct revisions in a single export and canonicalize equivalent time offsets.
            valid_df["source_updated_at"] = pd.to_datetime(valid_df.source_updated_at, utc=True)
            keys = [*keys, "source_updated_at"]
        if entity_type == "orders" and "state_date" in valid_df:
            keys = [*keys, "state_date"]
        dedup_df = valid_df.drop_duplicates(subset=keys, keep="last")
        duplicate_count = valid_before_dedup - len(dedup_df)

        upserted_count = 0
        failed_db_writes = 0
        complete = not errors and rejected_count == 0
        if upsert_to_db and not dedup_df.empty and (complete or not warehouse):
            try:
                upserted_count = self._upsert_to_db(entity_type, dedup_df)
            except Exception as exc:
                failed_db_writes = len(dedup_df)
                err_msg = f"Database write error for {entity_type}: {exc}"
                errors.append(err_msg)
                self._record_health(entity_type, False, total_received, 0, len(dedup_df))
                if self.raise_on_db_error:
                    raise RuntimeError(err_msg) from exc

        is_valid = (len(errors) == 0) and (failed_db_writes == 0) and (rejected_count == 0)

        result = IngestionResult(
            entity_type=entity_type,
            total_received=total_received,
            valid_count=len(dedup_df),
            duplicate_count=duplicate_count,
            rejected_count=rejected_count,
            upserted_count=upserted_count,
            failed_db_writes=failed_db_writes,
            is_valid=is_valid,
            errors=errors,
            source_system=self.source_system,
            batch_id=self.batch_id,
        )
        if upsert_to_db:
            event_column = {"inventory": "date", "demand": "date", "orders": "po_date", "shipments": "ship_date"}.get(entity_type)
            event_date = pd.to_datetime(dedup_df[event_column]).max().date() if event_column in dedup_df and not dedup_df.empty else None
            self._record_health(entity_type, is_valid, total_received, upserted_count, rejected_count, event_date)
        return dedup_df, result

    def _record_health(self, entity_type, success, received, accepted, rejected, event_date=None):
        from supplypulse.config import get_settings
        from supplypulse.ingestion.health import record
        if get_settings().environment == "production":
            record(entity_type, success, received, accepted, rejected, self.batch_id, event_date)

    def _validate_reference_dimensions(self, cur, entity_type: str, df: pd.DataFrame) -> list[str]:
        """Validate foreign keys against master dimensions prior to fact table insertion."""
        warnings = []
        if entity_type == "orders":
            sids = set(df["supplier_id"].dropna().unique())
            cids = set(df["component_id"].dropna().unique())
            wids = set(df["warehouse_id"].dropna().unique())
            if sids:
                cur.execute("SELECT supplier_id FROM dwh.dim_supplier WHERE supplier_id = ANY(%s)", (list(sids),))
                found_s = {r[0] for r in cur.fetchall()}
                missing = sids - found_s
                if missing:
                    warnings.append(f"Orders reference unseeded suppliers: {list(missing)[:5]}")
            if cids:
                cur.execute("SELECT component_id FROM dwh.dim_component WHERE component_id = ANY(%s)", (list(cids),))
                found_c = {r[0] for r in cur.fetchall()}
                missing = cids - found_c
                if missing:
                    warnings.append(f"Orders reference unseeded components: {list(missing)[:5]}")
            if wids:
                cur.execute("SELECT warehouse_id FROM dwh.dim_warehouse WHERE warehouse_id = ANY(%s)", (list(wids),))
                found_w = {r[0] for r in cur.fetchall()}
                missing = wids - found_w
                if missing:
                    warnings.append(f"Orders reference unseeded warehouses: {list(missing)[:5]}")

        elif entity_type == "shipments":
            cur.execute("""
                INSERT INTO dwh.dim_carrier (carrier_id, carrier_name, mode, on_time_rate_baseline)
                VALUES ('CARRIER_GEN', 'Generic Default Carrier', 'sea', 0.85)
                ON CONFLICT (carrier_id) DO NOTHING;
            """)
            carr_ids = set(df["carrier_id"].dropna().unique()) - {"CARRIER_GEN"}
            if carr_ids:
                cur.execute("SELECT carrier_id FROM dwh.dim_carrier WHERE carrier_id = ANY(%s)", (list(carr_ids),))
                found_carr = {r[0] for r in cur.fetchall()}
                missing = carr_ids - found_carr
                if missing:
                    for mc in missing:
                        cur.execute("""
                            INSERT INTO dwh.dim_carrier (carrier_id, carrier_name, mode, on_time_rate_baseline)
                            VALUES (%s, %s, 'sea', 0.85)
                            ON CONFLICT (carrier_id) DO NOTHING;
                        """, (mc, f"Carrier {mc}"))
                    warnings.append(f"Auto-registered {len(missing)} unseeded carriers in dwh.dim_carrier")

        elif entity_type in ("demand", "inventory"):
            wids = set(df["warehouse_id"].dropna().unique())
            cids = set(df["component_id"].dropna().unique())
            if wids:
                cur.execute("SELECT warehouse_id FROM dwh.dim_warehouse WHERE warehouse_id = ANY(%s)", (list(wids),))
                found_w = {r[0] for r in cur.fetchall()}
                missing_w = wids - found_w
                if missing_w:
                    msg = f"{entity_type.capitalize()} records reference unseeded warehouses: {list(missing_w)[:5]}"
                    warnings.append(msg)
                    if self.raise_on_db_error:
                        raise ValueError(msg)
            if cids:
                cur.execute("SELECT component_id FROM dwh.dim_component WHERE component_id = ANY(%s)", (list(cids),))
                found_c = {r[0] for r in cur.fetchall()}
                missing_c = cids - found_c
                if missing_c:
                    msg = f"{entity_type.capitalize()} records reference unseeded components: {list(missing_c)[:5]}"
                    warnings.append(msg)
                    if self.raise_on_db_error:
                        raise ValueError(msg)

        return warnings

    def _upsert_to_db(self, entity_type: str, df: pd.DataFrame, connection=None) -> int:
        """Perform database upserts using psycopg2 connection matching PostgreSQL schema with full lineage."""
        conn = None
        try:
            conn = connection if connection is not None else get_connection()
            with conn.cursor() as cur:
                self._validate_reference_dimensions(cur, entity_type, df)

                if entity_type == "suppliers":
                    for _, r in df.iterrows():
                        cur.execute("""
                            INSERT INTO dwh.dim_supplier (
                                supplier_id, supplier_name, country_iso3, region, lat, lon,
                                tier, category, payment_terms_days, financial_health_score,
                                backup_supplier_id, source, batch_id, ingested_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                            ON CONFLICT (supplier_id) DO UPDATE SET
                                supplier_name = EXCLUDED.supplier_name,
                                country_iso3 = EXCLUDED.country_iso3,
                                region = EXCLUDED.region,
                                lat = EXCLUDED.lat,
                                lon = EXCLUDED.lon,
                                tier = EXCLUDED.tier,
                                category = EXCLUDED.category,
                                payment_terms_days = EXCLUDED.payment_terms_days,
                                financial_health_score = EXCLUDED.financial_health_score,
                                backup_supplier_id = EXCLUDED.backup_supplier_id,
                                source = EXCLUDED.source,
                                batch_id = EXCLUDED.batch_id,
                                ingested_at = CURRENT_TIMESTAMP
                        """, (
                            r.supplier_id, r.supplier_name, r.country_iso3,
                            r.get("region"), r.get("lat"), r.get("lon"),
                            int(r.get("tier", 1)), r.get("category", "General"),
                            int(r.get("payment_terms_days", 30)) if r.get("payment_terms_days") is not None and pd.notna(r.get("payment_terms_days")) else None,
                            float(r.get("financial_health_score", 80.0)),
                            r.get("backup_supplier_id"),
                            self.source_system, self.batch_id
                        ))

                elif entity_type == "orders":
                    for _, r in df.iterrows():
                        qty_rec = int(r.qty_received) if r.get("qty_received") is not None and pd.notna(r.get("qty_received")) else None
                        source_stamp = r.source_updated_at if pd.notna(r.source_updated_at) else None
                        state_date = r.state_date if pd.notna(r.state_date) else None
                        # A legacy placement is known on po_date. A later undated balance
                        # is first known when imported.
                        if source_stamp is None:
                            effective = state_date or (dt.datetime.now(dt.timezone.utc).date()
                                                       if qty_rec or r.status.lower() in {"closed","cancelled","delivered"}
                                                       else r.po_date)
                            source_stamp = dt.datetime.combine(effective, dt.time.min, dt.timezone.utc)
                        due = r.promised_date if pd.notna(r.promised_date) else None
                        cur.execute("""
                            INSERT INTO dwh.fact_orders (
                                order_id, supplier_id, component_id, warehouse_id,
                                po_date, promised_date, qty_ordered, unit_price, qty_received,
                                status, source, batch_id, state_date, source_updated_at, ingested_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                            ON CONFLICT (order_id) DO UPDATE SET
                                qty_received = EXCLUDED.qty_received,
                                status = EXCLUDED.status,
                                state_date = EXCLUDED.state_date,
                                promised_date = EXCLUDED.promised_date,
                                qty_ordered = EXCLUDED.qty_ordered,
                                source_updated_at = EXCLUDED.source_updated_at,
                                source = EXCLUDED.source,
                                batch_id = EXCLUDED.batch_id,
                                ingested_at = CURRENT_TIMESTAMP
                            WHERE EXCLUDED.source_updated_at > coalesce(dwh.fact_orders.source_updated_at,
                                dwh.fact_orders.state_date::timestamp AT TIME ZONE 'UTC', '-infinity'::timestamptz)
                        """, (
                            r.order_id, r.supplier_id, r.component_id, r.warehouse_id,
                            r.po_date, due, int(r.qty_ordered), float(r.unit_price),
                            qty_rec, r.status, self.source_system, self.batch_id, state_date or source_stamp.date(), source_stamp
                        ))
                        cur.execute("""
                            INSERT INTO dwh.order_plan_revision
                              (order_id,source_updated_at,qty_ordered,promised_date,qty_received,status,batch_id)
                            VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
                        """, (r.order_id, source_stamp, int(r.qty_ordered), due, qty_rec, r.status, self.batch_id))

                elif entity_type == "shipments":
                    for _, r in df.iterrows():
                        c_val = r.get("carrier_id")
                        carrier_id = "CARRIER_GEN" if not c_val or str(c_val).strip() in ("", "None", "nan") else str(c_val).strip()
                        stamp = r.source_updated_at if pd.notna(r.source_updated_at) else None
                        actual = r.actual_arrival if pd.notna(r.actual_arrival) else None
                        due = r.promised_arrival if pd.notna(r.promised_arrival) else None
                        if stamp is None:
                            stamp = dt.datetime.combine(actual or r.ship_date, dt.time.min, dt.timezone.utc)
                        shipped = int(r.qty_shipped) if pd.notna(r.qty_shipped) else None
                        received = int(r.qty_received) if pd.notna(r.qty_received) else None
                        cur.execute("""
                            INSERT INTO dwh.fact_shipments (
                                shipment_id, order_id, carrier_id, mode, origin_port, destination_port,
                                ship_date, promised_arrival, actual_arrival, delay_days,
                                status, source, batch_id, qty_shipped, qty_received, source_updated_at, ingested_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                            ON CONFLICT (shipment_id) DO UPDATE SET
                                actual_arrival = EXCLUDED.actual_arrival,
                                source_updated_at = EXCLUDED.source_updated_at,
                                promised_arrival = EXCLUDED.promised_arrival,
                                ship_date = EXCLUDED.ship_date,
                                origin_port = EXCLUDED.origin_port,
                                destination_port = EXCLUDED.destination_port,
                                qty_shipped = EXCLUDED.qty_shipped,
                                qty_received = EXCLUDED.qty_received,
                                delay_days = EXCLUDED.delay_days,
                                status = EXCLUDED.status,
                                mode = EXCLUDED.mode,
                                source = EXCLUDED.source,
                                batch_id = EXCLUDED.batch_id,
                                ingested_at = CURRENT_TIMESTAMP
                            WHERE EXCLUDED.source_updated_at > coalesce(dwh.fact_shipments.source_updated_at,
                                coalesce(dwh.fact_shipments.actual_arrival, dwh.fact_shipments.ship_date)::timestamp AT TIME ZONE 'UTC',
                                '-infinity'::timestamptz)
                        """, (
                            r.shipment_id, r.order_id, carrier_id, r["mode"],
                            r.origin_port, r.destination_port, r.ship_date, due,
                            actual, r.delay_days, r.status, self.source_system, self.batch_id,
                            shipped, received, stamp,
                        ))

                        cur.execute("""
                            INSERT INTO dwh.shipment_plan_revision
                              (shipment_id,source_updated_at,ship_date,promised_arrival,actual_arrival,qty_shipped,
                               qty_received,status,origin_port,destination_port,batch_id)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING
                        """, (r.shipment_id, stamp, r.ship_date, due, actual, shipped, received,
                              r.status, r.origin_port, r.destination_port, self.batch_id))

                elif entity_type == "inventory":
                    for _, r in df.iterrows():
                        reorder_val = int(r.reorder_point) if r.get("reorder_point") is not None and pd.notna(r.get("reorder_point")) else None
                        cur.execute("""
                            INSERT INTO dwh.fact_inventory_daily (
                                date, warehouse_id, component_id, on_hand, on_order,
                                safety_stock, reorder_point, avg_daily_usage, source, batch_id, ingested_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                            ON CONFLICT (date, warehouse_id, component_id) DO UPDATE SET
                                on_hand = EXCLUDED.on_hand,
                                on_order = EXCLUDED.on_order,
                                safety_stock = EXCLUDED.safety_stock,
                                reorder_point = EXCLUDED.reorder_point,
                                avg_daily_usage = EXCLUDED.avg_daily_usage,
                                source = EXCLUDED.source,
                                batch_id = EXCLUDED.batch_id,
                                ingested_at = CURRENT_TIMESTAMP
                        """, (
                            r["date"], r.warehouse_id, r.component_id, int(r.on_hand),
                            int(r.on_order), int(r.safety_stock), reorder_val, float(r.avg_daily_usage),
                            self.source_system, self.batch_id
                        ))

                elif entity_type == "demand":
                    for _, r in df.iterrows():
                        cur.execute("""
                            INSERT INTO dwh.fact_demand_daily (
                                date, warehouse_id, component_id, demand_qty, promo_flag, source, batch_id, ingested_at
                            ) VALUES (%s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                            ON CONFLICT (date, warehouse_id, component_id) DO UPDATE SET
                                demand_qty = EXCLUDED.demand_qty,
                                promo_flag = EXCLUDED.promo_flag,
                                source = EXCLUDED.source,
                                batch_id = EXCLUDED.batch_id,
                                ingested_at = CURRENT_TIMESTAMP
                        """, (
                            r["date"], r.warehouse_id, r.component_id, float(r.demand_qty), bool(r.promo_flag),
                            self.source_system, self.batch_id
                        ))

            if connection is None:
                conn.commit()
            return len(df)
        finally:
            if connection is None and conn:
                conn.close()

    def ingest_csv(self, entity_type: str, file_path: str | Path, upsert_to_db: bool = True) -> tuple[pd.DataFrame, IngestionResult]:
        """Ingest operational records from a CSV file."""
        p = Path(file_path)
        if not p.exists():
            raise FileNotFoundError(f"ERP CSV file not found: {p}")
        df = pd.read_csv(p)
        return self.ingest_records(entity_type, df, upsert_to_db=upsert_to_db)


# -----------------------------------------------------------------------------
# 5. Operational Ingestion Helpers for Scheduled Workflows
# -----------------------------------------------------------------------------
def compute_entity_checksum(filepath: Path | str, entity_type: str) -> str:
    """Compute deterministic SHA-256 checksum scoped strictly to the operational entity type."""
    import hashlib
    hasher = hashlib.sha256()
    hasher.update(str(entity_type).strip().lower().encode("utf-8"))
    hasher.update(b"\0")
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _compute_file_checksum(filepath: Path | str, entity_type: str = "") -> str:
    return compute_entity_checksum(filepath, entity_type)


def record_registry_entry(
    file_name: str,
    file_checksum: str,
    entity_type: str,
    source_system: str,
    batch_id: str,
    row_count: int,
    valid_count: int,
    rejected_count: int,
    status: str,
    error_message: str | None = None,
) -> bool:
    """Record ingestion status into dwh.erp_ingestion_registry using an independent transaction."""
    try:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO dwh.erp_ingestion_registry (
                        file_name, file_checksum, entity_type, source_system, batch_id,
                        row_count, valid_count, rejected_count, status, error_message, ingested_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (file_checksum) DO UPDATE SET
                        batch_id = EXCLUDED.batch_id,
                        file_name = EXCLUDED.file_name,
                        source_system = EXCLUDED.source_system,
                        status = EXCLUDED.status,
                        error_message = EXCLUDED.error_message,
                        row_count = EXCLUDED.row_count,
                        valid_count = EXCLUDED.valid_count,
                        rejected_count = EXCLUDED.rejected_count,
                        ingested_at = CURRENT_TIMESTAMP
                """, (
                    file_name, file_checksum, entity_type, source_system, batch_id,
                    row_count, valid_count, rejected_count, status, error_message
                ))
            conn.commit()
            return True
        finally:
            conn.close()
    except Exception as reg_exc:
        log.error("Failed to record entry in dwh.erp_ingestion_registry: %s", reg_exc)
        return False


_record_registry_entry = record_registry_entry



def validate_warehouse_export(frame, kind, warehouse):
    """Check scope and update versions before submitting a pilot file to the normal loader."""
    if kind in {"orders", "shipments"}:
        if "source_updated_at" not in frame:
            raise ValueError(f"{kind} pilot files need source_updated_at on every row")
        stamps = pd.to_datetime(frame.source_updated_at, format="mixed", utc=True, errors="coerce")
        if stamps.isna().any():
            raise ValueError("Missing or invalid pilot source_updated_at")
        date_columns = ("po_date", "promised_date", "promised_delivery_date") if kind == "orders" else (
            "ship_date", "shipped_date", "promised_arrival", "actual_arrival")
        for column in date_columns:
            if column in frame:
                supplied = frame[column].dropna()
                supplied = supplied[supplied.astype(str).str.strip() != ""]
                if pd.to_datetime(supplied, format="mixed", errors="coerce").isna().any():
                    raise ValueError(f"{kind} contains an invalid {column}")
    if kind == "inventory":
        if "avg_daily_usage" not in frame or pd.to_numeric(frame.avg_daily_usage, errors="coerce").isna().any():
            raise ValueError("Pilot inventory needs observed avg_daily_usage on each row")
    if kind in {"orders", "inventory", "demand"}:
        if "warehouse_id" not in frame or not frame.warehouse_id.fillna("").eq(warehouse).all():
            raise ValueError(f"{kind} contains rows outside the selected pilot warehouse")
    if kind in {"orders", "shipments"}:
        if "order_id" not in frame or frame.order_id.isna().any():
            raise ValueError(f"{kind} needs an order_id on every row")
        order_ids = set(frame.order_id.astype(str).str.strip())
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT order_id,warehouse_id FROM dwh.fact_orders WHERE order_id=ANY(%s)",
                            (sorted(order_ids),))
                existing = dict(cur.fetchall())
                if any(w != warehouse for w in existing.values()):
                    raise ValueError("Pilot order identifier belongs to another warehouse")
                if kind == "shipments" and set(existing) != order_ids:
                    raise ValueError("Pilot shipment references a missing order or another warehouse")
                if kind == "shipments":
                    if "shipment_id" not in frame:
                        raise ValueError("Pilot shipments need shipment_id on every row")
                    pairs = frame[["shipment_id", "order_id"]].drop_duplicates()
                    if pairs.shipment_id.isna().any() or pairs.shipment_id.duplicated().any():
                        raise ValueError("Each pilot shipment identifier must belong to a single order")
                    supplied = dict(zip(pairs.shipment_id.astype(str).str.strip(), pairs.order_id.astype(str).str.strip()))
                    cur.execute("SELECT shipment_id,order_id FROM dwh.fact_shipments WHERE shipment_id=ANY(%s)",
                                (list(supplied),))
                    if any(supplied[sid] != oid for sid, oid in cur.fetchall()):
                        raise ValueError("Pilot shipment identifier belongs to another order")
        finally:
            conn.close()


def ingest_pending_erp(
    entity_types: list[str] | str | None = None,
    erp_dir: Path | str | None = None,
    source_system: str = "daily_pipeline",
    raise_on_db_error: bool = True,
    mode: str | None = None,
) -> dict[str, Any]:
    """Ingest pending operational ERP CSV drops for scheduled workflows.

    Provides genuine operational data ingestion across suppliers, orders, shipments,
    inventory, and demand records in production mode, with SHA-256 deduplication registry.
    """
    from supplypulse.config import get_settings

    current_mode = (mode or os.getenv("SUPPLYPULSE_MODE") or get_settings().environment).lower()

    if isinstance(entity_types, str):
        entity_types = [entity_types]
    targets = entity_types or ["suppliers", "orders", "shipments", "inventory", "demand"]

    p = Path(erp_dir or os.getenv("ERP_EXPORT_DIR") or "data/erp")
    warehouse = os.getenv("ERP_PILOT_WAREHOUSE")
    results = {}
    if warehouse and not p.is_dir():
        for entity in targets:
            loader = ERPLoader(source_system=source_system)
            _record_registry_entry("ERP_EXPORT_DIR", f"missing_dir_{warehouse}_{entity}", entity, source_system,
                                   loader.batch_id, 0, 0, 0, "FAILED", "Pilot drop directory unavailable")
            loader._record_health(entity, False, 0, 0, 0)
        raise FileNotFoundError("The selected pilot drop directory is unavailable")

    if p.exists():
        files = sorted(p.glob("*.csv"))
        for etype in targets:
            for f in files:
                if etype in f.name.lower():
                    checksum = compute_entity_checksum(f, etype)
                    loader = ERPLoader(source_system=source_system, raise_on_db_error=raise_on_db_error,
                                       batch_id="erp_" + checksum)

                    # Check if file has already been ingested successfully for this entity type
                    already_done = False
                    try:
                        chk_conn = get_connection()
                        try:
                            with chk_conn.cursor() as chk_cur:
                                chk_cur.execute(
                                    """
                                    SELECT status, batch_id
                                    FROM dwh.erp_ingestion_registry
                                    WHERE file_checksum = %s
                                      AND entity_type = %s
                                    """,
                                    (checksum, etype)
                                )
                                row = chk_cur.fetchone()
                                if row and row[0] == "SUCCESS":
                                    already_done = True
                        finally:
                            chk_conn.close()
                    except Exception as chk_exc:
                        log.warning("Could not query duplicate registry for %s (%s): %s", f.name, etype, chk_exc)
                        if raise_on_db_error:
                            raise

                    if already_done:
                        log.info("File %s (entity %s, checksum %s) already ingested; skipping duplicate", f.name, etype, checksum[:10])
                        results[f.name] = {
                            "entity": etype,
                            "status": "ALREADY_INGESTED",
                            "batch_id": row[1],
                            "checksum": checksum,
                            "message": "File already ingested; skipped duplicate processing",
                        }
                        continue

                    reg_recorded = False
                    r = None
                    try:
                        if warehouse:
                            frame = pd.read_csv(f, dtype=str)
                            df, r = loader.ingest_records(etype, frame, upsert_to_db=True)
                        else:
                            df, r = loader.ingest_csv(etype, f, upsert_to_db=True)
                        ingest_status = "SUCCESS" if (r.failed_db_writes == 0 and r.is_valid) else "FAILED"
                        err_msg = "; ".join(r.errors)[:500] if r.errors else None

                        reg_ok = _record_registry_entry(
                            f.name, checksum, etype, source_system, r.batch_id,
                            r.total_received, r.valid_count, r.rejected_count,
                            ingest_status, err_msg
                        )
                        if reg_ok:
                            reg_recorded = True
                        if not reg_ok and raise_on_db_error:
                            raise RuntimeError(f"Failed to record registry entry for {f.name}")

                        if r.failed_db_writes > 0 or not r.is_valid:
                            if raise_on_db_error:
                                raise RuntimeError(f"ERP ingestion failed for {f.name}: {r.errors}")

                        results[f.name] = {
                            "entity": etype,
                            "upserted": r.upserted_count,
                            "valid": r.valid_count,
                            "rejected": r.rejected_count,
                            "batch_id": r.batch_id,
                            "checksum": checksum,
                            "status": ingest_status,
                        }
                    except Exception as exc:
                        # Record FAILED in registry using dedicated independent transaction ONLY IF
                        # we haven't already recorded the real batch metrics from ingestion above!
                        if not reg_recorded:
                            if warehouse and r is None:
                                loader._record_health(etype, False, 0, 0, 0)
                            # Preserve the original result object and its row metrics if available
                            row_count = getattr(r, "total_received", 0) if r is not None else 0
                            valid_count = getattr(r, "valid_count", 0) if r is not None else 0
                            rejected_count = getattr(r, "rejected_count", 0) if r is not None else 0
                            batch_id = getattr(r, "batch_id", loader.batch_id) if r is not None else loader.batch_id

                            reg_fallback_ok = _record_registry_entry(
                                file_name=f.name,
                                file_checksum=checksum,
                                entity_type=etype,
                                source_system=source_system,
                                batch_id=batch_id,
                                row_count=row_count,
                                valid_count=valid_count,
                                rejected_count=rejected_count,
                                status="FAILED",
                                error_message=str(exc)[:500],
                            )
                            if not reg_fallback_ok:
                                log.critical(
                                    "CRITICAL UNRESOLVED AUDIT FAILURE: Failed to record FAILED status in registry for batch %s (checksum %s)",
                                    batch_id, checksum
                                )
                        results[f.name] = {
                            "entity": etype,
                            "status": "FAILED",
                            "checksum": checksum,
                            "error": str(exc),
                            "valid": getattr(r, "valid_count", 0) if r is not None else 0,
                            "rejected": getattr(r, "rejected_count", 0) if r is not None else 0,
                        }
                        if raise_on_db_error:
                            raise

    if not results:
        # Record explicit NO_NEW_DATA audit record in registry so freshness SLA checker can inspect it
        no_data_ok = _record_registry_entry(
            file_name="NO_NEW_DATA",
            file_checksum=f"no_data_{dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d_%H%M%S')}",
            entity_type="all",
            source_system=source_system,
            batch_id="erp_scan_" + uuid.uuid4().hex,
            row_count=0,
            valid_count=0,
            rejected_count=0,
            status="NO_NEW_DATA",
            error_message=None,
        )
        if not no_data_ok:
            log.critical("CRITICAL AUDIT FAILURE: Failed to record NO_NEW_DATA audit entry in dwh.erp_ingestion_registry")
            if raise_on_db_error:
                raise RuntimeError("Failed to record NO_NEW_DATA audit entry in dwh.erp_ingestion_registry")
        return {
            "status": "NO_NEW_DATA",
            "mode": current_mode,
            "message": f"Operational tables ready; no pending drops for {targets}",
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
        }

    return results


# -----------------------------------------------------------------------------
# 6. Strict Date Consistency Verification Gate
# -----------------------------------------------------------------------------
def verify_pipeline_date_consistency(
    eng=None,
    stage: Literal["features", "full"] = "features",
) -> dict[str, Any]:
    """Check that feature, inventory, demand, and risk-score dates are strictly consistent.

    stage="features": Validates pre-scoring gate (inventory, demand, supplier features, stockpoint features).
    stage="full": Validates end-to-end post-scoring pipeline (including risk scores and forecasts).

    A status of 'PASS' is strictly returned ONLY when all required tables exist, contain data,
    and have their latest dates aligned with the reference inventory date.
    """
    from sqlalchemy import text
    eng = eng or get_engine()
    results = {
        "status": "PASS",
        "stage": stage,
        "dates": {},
        "mismatches": [],
        "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    try:
        with eng.connect() as conn:
            max_inv = conn.execute(text("SELECT max(date) FROM dwh.fact_inventory_daily")).scalar()
            max_dem = conn.execute(text("SELECT max(date) FROM dwh.fact_demand_daily")).scalar()
            max_sup_feat = conn.execute(text("SELECT max(as_of_date) FROM features.supplier_daily")).scalar()
            max_sp_feat = conn.execute(text("SELECT max(as_of_date) FROM features.stockpoint_daily")).scalar()

            results["dates"]["inventory_latest"] = str(max_inv) if max_inv else None
            results["dates"]["demand_latest"] = str(max_dem) if max_dem else None
            results["dates"]["supplier_features_latest"] = str(max_sup_feat) if max_sup_feat else None
            results["dates"]["stockpoint_features_latest"] = str(max_sp_feat) if max_sp_feat else None

            # 1. Gate: Inventory must exist
            if not max_inv:
                results["status"] = "FAIL_MISSING_DATA"
                results["mismatches"].append("CRITICAL: dwh.fact_inventory_daily has no records.")
                return results

            inv_d = pd.Timestamp(max_inv).date()

            # 2. Gate: Demand must exist and align
            if not max_dem:
                results["status"] = "FAIL_MISSING_DATA"
                results["mismatches"].append("CRITICAL: dwh.fact_demand_daily has no records.")
            elif pd.Timestamp(max_dem).date() != inv_d:
                results["status"] = "FAIL_MISMATCH"
                results["mismatches"].append(
                    f"Demand date ({max_dem}) does not match inventory date ({max_inv})"
                )

            # 3. Gate: Supplier features must exist and align
            if not max_sup_feat:
                results["status"] = "FAIL_MISSING_DATA"
                results["mismatches"].append("CRITICAL: features.supplier_daily has no records.")
            elif pd.Timestamp(max_sup_feat).date() != inv_d:
                results["status"] = "FAIL_MISMATCH"
                results["mismatches"].append(
                    f"Supplier features date ({max_sup_feat}) does not match inventory date ({max_inv})"
                )

            # 4. Gate: Stockpoint features must exist and align
            if not max_sp_feat:
                results["status"] = "FAIL_MISSING_DATA"
                results["mismatches"].append("CRITICAL: features.stockpoint_daily has no records.")
            elif pd.Timestamp(max_sp_feat).date() != inv_d:
                results["status"] = "FAIL_MISMATCH"
                results["mismatches"].append(
                    f"Stockpoint features date ({max_sp_feat}) does not match inventory date ({max_inv})"
                )

            # 5. Full Stage Checks (Risk Scores & Forecasts Consistency)
            if stage == "full":
                max_risk_sup = conn.execute(text("SELECT max(as_of_date) FROM serving.risk_scores_supplier")).scalar()
                max_risk_sp = conn.execute(text("SELECT max(as_of_date) FROM serving.risk_scores_stockpoint")).scalar()
                max_fcst = conn.execute(text("SELECT max(generated_on) FROM serving.forecasts")).scalar()
                results["dates"]["supplier_risk_scores_latest"] = str(max_risk_sup) if max_risk_sup else None
                results["dates"]["stockpoint_risk_scores_latest"] = str(max_risk_sp) if max_risk_sp else None
                results["dates"]["forecasts_latest"] = str(max_fcst) if max_fcst else None

                if not max_risk_sup:
                    results["status"] = "FAIL_MISSING_DATA"
                    results["mismatches"].append("CRITICAL: serving.risk_scores_supplier has no records.")
                elif pd.Timestamp(max_risk_sup).date() != inv_d:
                    results["status"] = "FAIL_MISMATCH"
                    results["mismatches"].append(
                        f"Supplier risk scores date ({max_risk_sup}) does not match inventory date ({max_inv})"
                    )

                if not max_risk_sp:
                    results["status"] = "FAIL_MISSING_DATA"
                    results["mismatches"].append("CRITICAL: serving.risk_scores_stockpoint has no records.")
                elif pd.Timestamp(max_risk_sp).date() != inv_d:
                    results["status"] = "FAIL_MISMATCH"
                    results["mismatches"].append(
                        f"Stockpoint risk scores date ({max_risk_sp}) does not match inventory date ({max_inv})"
                    )

                if not max_fcst:
                    results["status"] = "FAIL_MISSING_DATA"
                    results["mismatches"].append("CRITICAL: serving.forecasts has no records.")
                elif pd.Timestamp(max_fcst).date() != inv_d:
                    results["status"] = "FAIL_MISMATCH"
                    results["mismatches"].append(
                        f"Forecasts generated_on date ({max_fcst}) does not match inventory date ({max_inv})"
                    )

    except Exception as exc:
        results["status"] = "ERROR"
        results["error"] = str(exc)

    return results


def main():
    ap = argparse.ArgumentParser(description="SupplyPulse ERP Operational Data Ingestion CLI")
    ap.add_argument("--type", choices=["suppliers", "orders", "shipments", "inventory", "demand"], required=True)
    ap.add_argument("--file", type=str, required=True, help="Path to CSV file")
    ap.add_argument("--source", type=str, default="csv_import")
    ap.add_argument("--no-db", action="store_true", help="Validate only without DB upsert")
    args = ap.parse_args()

    loader = ERPLoader(source_system=args.source)
    _, res = loader.ingest_csv(args.type, args.file, upsert_to_db=not args.no_db)
    print(json.dumps(res.__dict__, indent=2, default=str))


if __name__ == "__main__":
    main()
