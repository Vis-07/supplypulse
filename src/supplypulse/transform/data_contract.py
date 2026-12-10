"""Data Contract, Pipeline Reconciliation, and Freshness SLA Verification.

Validates:
1. Pipeline Stage Reconciliation (File / API -> raw -> staging -> dwh)
2. Schema & Value Contracts (ranges, non-nullability, referential integrity)
3. Realistic Freshness SLAs per source (flags stale sources honestly)
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Any

import pandas as pd
from sqlalchemy import text

from supplypulse.config import get_settings
from supplypulse.db import get_connection, get_engine

log = logging.getLogger("supplypulse.data_contract")


@dataclass
class ReconciliationResult:
    source_name: str
    file_or_api_rows: int
    raw_rows: int
    staging_rows: int
    dwh_rows: int
    drop_rate_pct: float
    passed: bool
    details: str


@dataclass
class FreshnessResult:
    source_name: str
    last_record_date: date | None
    erp_as_of_date: date
    lag_days: int
    sla_days: int
    passed: bool
    status: str  # "HEALTHY", "WARNING", "SLA_BREACH"


def reconcile_pipeline(eng=None) -> list[ReconciliationResult]:
    """Check row counts from raw to staging to dwh for each ingested domain."""
    eng = eng or get_engine()
    results = []

    def count(q_sql: str) -> int:
        try:
            return int(pd.read_sql(text(q_sql), eng).iloc[0, 0])
        except Exception:
            return 0

    # 1. External Multi-Stage Domains (raw -> staging -> dwh)
    external_domains = [
        {
            "name": "weather",
            "raw": "SELECT count(*) FROM raw.weather_ingestion",
            "stg": "SELECT count(*) FROM staging.stg_weather_daily",
            "dwh": "SELECT count(*) FROM dwh.fact_weather_daily",
        },
        {
            "name": "indicators",
            "raw": "SELECT count(*) FROM raw.indicators_ingestion",
            "stg": "SELECT count(*) FROM staging.stg_indicators",
            "dwh": "SELECT count(*) FROM dwh.fact_indicators",
        },
        {
            "name": "commodities",
            "raw": "SELECT count(*) FROM raw.indicators_ingestion WHERE indicator_code LIKE 'COMM_%'",
            "stg": "SELECT count(*) FROM staging.stg_commodity_prices",
            "dwh": "SELECT count(*) FROM dwh.fact_commodity_prices",
        },
        {
            "name": "ports",
            "raw": "SELECT count(*) FROM raw.watermarks WHERE source_name = 'portwatch'",
            "stg": "SELECT count(*) FROM staging.stg_port_activity",
            "dwh": "SELECT count(*) FROM dwh.fact_port_activity",
        },
    ]

    for d in external_domains:
        n_raw = count(d["raw"])
        n_stg = count(d["stg"])
        n_dwh = count(d["dwh"])

        is_optional = d["name"] in ("commodities", "ports")
        if is_optional and n_stg == 0 and n_raw == 0:
            drop_rate = 0.0
            passed = True
        else:
            base = max(n_stg, 1)
            drop = max(0, n_stg - n_dwh)
            drop_rate = (drop / base) * 100.0
            passed = drop_rate <= 5.0 and n_dwh > 0

        detail = f"raw={n_raw}, stg={n_stg}, dwh={n_dwh}, drop_rate={drop_rate:.1f}%"
        results.append(
            ReconciliationResult(
                source_name=d["name"],
                file_or_api_rows=n_raw,
                raw_rows=n_raw,
                staging_rows=n_stg,
                dwh_rows=n_dwh,
                drop_rate_pct=round(drop_rate, 2),
                passed=passed,
                details=detail,
            )
        )

    # 2. ERP Ingestion Domains (Direct Validated Upsert Audited via erp_ingestion_registry)
    # SupplyPulse ERP ingestion uses a direct, Pydantic-validated upsert pipeline into DWH.
    # Registry tracks incoming batch records, validated rows, and quarantined invalid rows.
    # DWH tables store active validated records; updates to existing keys do not inflate drop rate.
    erp_entities = [
        {"name": "orders", "entity": "orders", "dwh": "SELECT count(*) FROM dwh.fact_orders"},
        {"name": "shipments", "entity": "shipments", "dwh": "SELECT count(*) FROM dwh.fact_shipments"},
        {"name": "inventory", "entity": "inventory", "dwh": "SELECT count(*) FROM dwh.fact_inventory_daily"},
        {"name": "demand", "entity": "demand", "dwh": "SELECT count(*) FROM dwh.fact_demand_daily"},
        {"name": "suppliers", "entity": "suppliers", "dwh": "SELECT count(*) FROM dwh.dim_supplier"},
    ]

    for e in erp_entities:
        n_dwh = count(e["dwh"])
        incoming, valid, rejected, db_write_failures = 0, 0, 0, 0
        try:
            reg_stats = pd.read_sql(
                text(f"""
                    SELECT
                        coalesce(sum(row_count), 0) AS incoming,
                        coalesce(sum(valid_count), 0) AS valid,
                        coalesce(sum(rejected_count), 0) AS rejected,
                        count(*) FILTER (WHERE status = 'FAILED' AND (error_message LIKE '%Database write error%' OR error_message LIKE '%DB%')) AS db_write_failures
                    FROM dwh.erp_ingestion_registry
                    WHERE entity_type = '{e['entity']}'
                      AND status IN ('SUCCESS', 'FAILED')
                """),
                eng,
            )
            if not reg_stats.empty:
                if "incoming" in reg_stats.columns:
                    incoming = int(reg_stats.iloc[0]["incoming"])
                    valid = int(reg_stats.iloc[0]["valid"])
                    rejected = int(reg_stats.iloc[0]["rejected"])
                    db_write_failures = int(reg_stats.iloc[0]["db_write_failures"]) if "db_write_failures" in reg_stats.columns else 0
                else:
                    incoming = int(reg_stats.iloc[0, 0])
                    valid = incoming
                    rejected = 0
                    db_write_failures = 0
        except Exception:
            pass

        latest_status = None
        try:
            latest_reg = pd.read_sql(
                text(f"SELECT status FROM dwh.erp_ingestion_registry WHERE entity_type = '{e['entity']}' ORDER BY ingested_at DESC LIMIT 1"),
                eng,
            )
            if not latest_reg.empty:
                latest_status = str(latest_reg.iloc[0]["status"])
        except Exception:
            pass

        if incoming > 0:
            drop_rate = (rejected / max(incoming, 1)) * 100.0
            passed = (n_dwh > 0) and (drop_rate <= 5.0) and (latest_status != "FAILED") and (db_write_failures == 0)
            detail = (
                f"ERP Direct Validated Upsert: incoming={incoming}, "
                f"valid_upserted={valid}, rejected={rejected} "
                f"(rejection_rate={drop_rate:.1f}%), dwh_active={n_dwh}"
            )
            if db_write_failures > 0:
                detail += f", db_write_failures={db_write_failures}"
            raw_count = incoming
            stg_count = valid
        else:
            # Bootstrap/demo data without registry entries yet
            drop_rate = 0.0
            passed = n_dwh > 0
            detail = f"ERP Direct Validated Upsert (Bootstrap): dwh_active={n_dwh}"
            raw_count = n_dwh
            stg_count = n_dwh

        results.append(
            ReconciliationResult(
                source_name=e["name"],
                file_or_api_rows=raw_count,
                raw_rows=raw_count,
                staging_rows=stg_count,
                dwh_rows=n_dwh,
                drop_rate_pct=round(drop_rate, 2),
                passed=passed,
                details=detail,
            )
        )

    return results


def verify_freshness_slas(eng=None, as_of_date: date | None = None) -> list[FreshnessResult]:
    """Check data freshness against realistic operational SLAs per entity (not relaxed limits)."""
    eng = eng or get_engine()
    settings = get_settings()

    def get_date(q_sql: str) -> date | None:
        try:
            val = pd.read_sql(text(q_sql), eng).iloc[0, 0]
            if val is not None and not pd.isna(val):
                return pd.Timestamp(val).date()
            return None
        except Exception:
            return None

    def get_entity_registry_status(entity: str) -> str | None:
        try:
            df_reg = pd.read_sql(
                text(f"SELECT status FROM dwh.erp_ingestion_registry WHERE entity_type='{entity}' ORDER BY ingested_at DESC LIMIT 1"),
                eng,
            )
            if not df_reg.empty:
                return str(df_reg.iloc[0]["status"])
        except Exception:
            pass
        return None

    last_inv_date = get_date("SELECT max(date) FROM dwh.fact_inventory_daily")
    if as_of_date is not None:
        ref_date = as_of_date
    elif settings.environment == "production":
        ref_date = date.today()
    else:
        ref_date = last_inv_date or date.today()

    erp_date = last_inv_date or ref_date
    results: list[FreshnessResult] = []

    # 1. Entity-Specific ERP Operational Freshness Checks (Business-Event Freshness)
    # Each entity is evaluated with individual operational dates and update frequency SLAs
    erp_entity_configs = [
        {
            "name": "erp_inventory",
            "entity": "inventory",
            "sql": "SELECT max(date) FROM dwh.fact_inventory_daily",
            "sla": settings.sla_erp_days,  # Daily operational SLA (1-2 days)
        },
        {
            "name": "erp_demand",
            "entity": "demand",
            "sql": "SELECT max(date) FROM dwh.fact_demand_daily",
            "sla": settings.sla_erp_days,  # Daily operational SLA (1-2 days)
        },
        {
            "name": "erp_orders",
            "entity": "orders",
            "sql": "SELECT max(po_date) FROM dwh.fact_orders",
            "sla": max(3, settings.sla_erp_days),  # Event-driven (3 days)
        },
        {
            "name": "erp_shipments",
            "entity": "shipments",
            "sql": "SELECT max(ship_date) FROM dwh.fact_shipments",
            "sla": max(3, settings.sla_erp_days),  # Event-driven (3 days)
        },
        {
            "name": "erp_suppliers",
            "entity": "suppliers",
            "sql": "SELECT max(ingested_at::date) FROM dwh.dim_supplier",
            "sla": 14,  # Master data SLA (14 days)
        },
    ]

    for cfg in erp_entity_configs:
        # For suppliers master data, check authoritative registry first; fallback to dim_supplier.ingested_at where not null
        if cfg["entity"] == "suppliers":
            last_d = get_date("SELECT max(ingested_at)::date FROM dwh.erp_ingestion_registry WHERE entity_type = 'suppliers' AND status = 'SUCCESS'")
            if last_d is None:
                last_d = get_date("SELECT max(ingested_at::date) FROM dwh.dim_supplier WHERE ingested_at IS NOT NULL")
        else:
            last_d = get_date(cfg["sql"])
        reg_status = get_entity_registry_status(cfg["entity"])
        sla = cfg["sla"]

        if last_d is None:
            lag = 999
            status = "FAILED"
            passed = False
        else:
            lag = max(0, (ref_date - last_d).days)
            if reg_status == "FAILED":
                status = "FAILED"
                passed = False
            elif reg_status == "NO_NEW_DATA" and lag > sla:
                status = "NO_NEW_DATA"
                passed = False
            elif lag <= sla:
                status = "HEALTHY"
                passed = True
            elif lag <= sla * 2:
                status = "WARNING"
                passed = False
            else:
                status = "SLA_BREACH"
                passed = False

        results.append(
            FreshnessResult(
                source_name=cfg["name"],
                last_record_date=last_d,
                erp_as_of_date=erp_date,
                lag_days=lag,
                sla_days=sla,
                passed=passed,
                status=status,
            )
        )

    # 2. Option B: Dedicated Ingestion Freshness SLAs tracked via dwh.erp_ingestion_registry
    erp_ingestion_configs = [
        {"name": "erp_ingestion_inventory", "entity": "inventory", "fallback_sql": "SELECT max(ingested_at::date) FROM dwh.fact_inventory_daily WHERE ingested_at IS NOT NULL", "sla": settings.sla_erp_days},
        {"name": "erp_ingestion_demand", "entity": "demand", "fallback_sql": "SELECT max(ingested_at::date) FROM dwh.fact_demand_daily WHERE ingested_at IS NOT NULL", "sla": settings.sla_erp_days},
        {"name": "erp_ingestion_orders", "entity": "orders", "fallback_sql": "SELECT max(ingested_at::date) FROM dwh.fact_orders WHERE ingested_at IS NOT NULL", "sla": max(3, settings.sla_erp_days)},
        {"name": "erp_ingestion_shipments", "entity": "shipments", "fallback_sql": "SELECT max(ingested_at::date) FROM dwh.fact_shipments WHERE ingested_at IS NOT NULL", "sla": max(3, settings.sla_erp_days)},
        {"name": "erp_ingestion_suppliers", "entity": "suppliers", "fallback_sql": "SELECT max(ingested_at::date) FROM dwh.dim_supplier WHERE ingested_at IS NOT NULL", "sla": 14},
    ]

    for icfg in erp_ingestion_configs:
        reg_d = get_date(f"SELECT max(ingested_at)::date FROM dwh.erp_ingestion_registry WHERE entity_type = '{icfg['entity']}' AND status = 'SUCCESS'")
        last_d = reg_d or get_date(icfg["fallback_sql"])
        reg_status = get_entity_registry_status(icfg["entity"])
        sla = icfg["sla"]

        if last_d is None:
            lag = 999
            status = "FAILED"
            passed = False
        else:
            lag = max(0, (ref_date - last_d).days)
            if reg_status == "FAILED":
                status = "FAILED"
                passed = False
            elif lag <= sla:
                status = "HEALTHY"
                passed = True
            elif lag <= sla * 2:
                status = "WARNING"
                passed = False
            else:
                status = "SLA_BREACH"
                passed = False

        results.append(
            FreshnessResult(
                source_name=icfg["name"],
                last_record_date=last_d,
                erp_as_of_date=erp_date,
                lag_days=lag,
                sla_days=sla,
                passed=passed,
                status=status,
            )
        )

    # Backward-compatibility: overall erp_operational summary
    inv_freshness = next(r for r in results if r.source_name == "erp_inventory")
    results.append(
        FreshnessResult(
            source_name="erp_operational",
            last_record_date=inv_freshness.last_record_date,
            erp_as_of_date=erp_date,
            lag_days=inv_freshness.lag_days,
            sla_days=inv_freshness.sla_days,
            passed=inv_freshness.passed,
            status=inv_freshness.status,
        )
    )

    # 2. External Contextual Signals SLAs
    sla_configs = [
        {"name": "weather", "sql": "SELECT max(record_date) FROM dwh.fact_weather_daily", "sla": settings.sla_weather_days},
        {"name": "portwatch_ports", "sql": "SELECT max(record_date) FROM dwh.fact_port_activity WHERE port_or_chokepoint_id LIKE 'port%'", "sla": 14},
        {"name": "portwatch_chokepoints", "sql": "SELECT max(record_date) FROM dwh.fact_port_activity WHERE port_or_chokepoint_id LIKE 'choke%'", "sla": 7},
        {"name": "economic_gscpi", "sql": "SELECT max(record_date) FROM dwh.fact_indicators WHERE indicator_code='GSCPI'", "sla": settings.sla_indicators_days},
        {"name": "commodity_prices", "sql": "SELECT max(record_date) FROM dwh.fact_commodity_prices", "sla": 5},
    ]

    for cfg in sla_configs:
        last_d = get_date(cfg["sql"])
        if last_d:
            lag = (erp_date - last_d).days
        else:
            lag = 999

        sla = cfg["sla"]
        passed = lag <= sla

        if lag <= sla:
            status = "HEALTHY"
        elif lag <= sla * 2:
            status = "WARNING"
        else:
            status = "SLA_BREACH"

        results.append(
            FreshnessResult(
                source_name=cfg["name"],
                last_record_date=last_d,
                erp_as_of_date=erp_date,
                lag_days=lag,
                sla_days=sla,
                passed=passed,
                status=status,
            )
        )

    return results


def run_full_contract_checks(eng=None, as_of_date: date | None = None) -> dict[str, Any]:
    """Execute reconciliation and SLA checks, recording results into serving.dq_results."""
    eng = eng or get_engine()
    recon = reconcile_pipeline(eng)
    freshness = verify_freshness_slas(eng, as_of_date=as_of_date)

    critical_recon = {"orders", "weather", "indicators", "inventory", "demand"}
    critical_freshness = {
        "erp_operational",
        "erp_inventory",
        "erp_demand",
        "erp_orders",
        "erp_shipments",
        "weather",
    }

    critical_failures = []
    warnings = []

    for r in recon:
        if not r.passed:
            if r.source_name in critical_recon:
                critical_failures.append(f"Reconciliation critical failure: {r.source_name} ({r.details})")
            else:
                warnings.append(f"Reconciliation warning: {r.source_name} ({r.details})")

    for f in freshness:
        if not f.passed:
            if f.source_name in critical_freshness:
                critical_failures.append(f"Freshness critical failure: {f.source_name} (status={f.status}, lag={f.lag_days}d vs sla={f.sla_days}d)")
            else:
                warnings.append(f"Freshness warning: {f.source_name} (status={f.status}, lag={f.lag_days}d vs sla={f.sla_days}d)")

    all_passed = (len(critical_failures) == 0)

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            for r in recon:
                cur.execute(
                    """
                    INSERT INTO serving.dq_results (table_name, check_name, passed, details)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (f"reconcile.{r.source_name}", "raw_to_dwh_reconciliation", r.passed, r.details),
                )
            for f in freshness:
                detail = f"Lag {f.lag_days}d vs SLA {f.sla_days}d (last date: {f.last_record_date}, status: {f.status})"
                cur.execute(
                    """
                    INSERT INTO serving.dq_results (table_name, check_name, passed, details)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (f"freshness_sla.{f.source_name}", f"sla_{f.sla_days}_days", f.passed, detail),
                )
        conn.commit()
    finally:
        conn.close()

    return {
        "reconciliation": [r.__dict__ for r in recon],
        "freshness_slas": [f.__dict__ for f in freshness],
        "critical_failures": critical_failures,
        "warnings": warnings,
        "all_passed": all_passed,
    }

