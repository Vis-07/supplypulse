"""Data-quality checks -> serving.dq_results.   python -m supplypulse.transform.dq_checks"""
from __future__ import annotations

import logging
from typing import Any, Literal

import pandas as pd
from sqlalchemy import text

from supplypulse.db import get_connection, get_engine
from supplypulse.ingestion.common import record_dq

log = logging.getLogger("supplypulse.dq")


class DQCheckItem:
    """Represents a data quality check result with severity classification."""

    def __init__(
        self,
        table: str,
        name: str,
        passed: bool,
        details: str,
        severity: str = "CRITICAL",
    ):
        self.table = table
        self.name = name
        self.passed = bool(passed)
        self.details = str(details)
        self.severity = severity.upper()

    def __iter__(self):
        return iter((self.table, self.name, self.passed, self.details))

    def __getitem__(self, idx: int):
        return (self.table, self.name, self.passed, self.details, self.severity)[idx]

    def __repr__(self) -> str:
        return f"DQCheckItem({self.table}, {self.name}, passed={self.passed}, severity={self.severity})"


def checks_pre_features(eng) -> list[DQCheckItem]:
    """Stage A: Pre-feature data quality validation.

    Validates:
    - Core ERP table integrity (orders, shipments, inventory, demand)
    - Foreign keys and non-negative constraints
    - Critical external feeds (weather, economic indicators)
    - Non-critical contextual feeds (PortWatch maritime activity, commodity prices) as non-blocking WARNINGS
    - Data freshness SLAs for ERP and external feeds
    """
    def v(sql, default=0):
        try:
            val = pd.read_sql(text(sql), eng).iloc[0, 0]
            return default if (val is None or pd.isna(val)) else val
        except Exception as exc:
            log.warning("Pre-feature check query failed: %s (%s)", sql, exc)
            out.append(DQCheckItem("query", "ERROR", False, "DQ query failed: " + type(exc).__name__))
            return None if default is None else float("nan")

    out: list[DQCheckItem] = []

    def add(table: str, name: str, passed: bool, details: Any, severity: str = "CRITICAL"):
        out.append(DQCheckItem(table, name, bool(passed), str(details), severity=severity))

    # 1. Critical Core ERP tables row_count > 0
    for t in [
        "dwh.fact_orders",
        "dwh.fact_shipments",
        "dwh.fact_inventory_daily",
        "dwh.fact_demand_daily",
    ]:
        n = v(f"SELECT count(*) FROM {t}")
        add(t, "row_count>0", n > 0, f"{n} rows", severity="CRITICAL")

    # 2. Critical external feeds row_count > 0
    for t in ["dwh.fact_weather_daily", "dwh.fact_indicators"]:
        n = v(f"SELECT count(*) FROM {t}")
        add(t, "row_count>0", n > 0, f"{n} rows", severity="CRITICAL")

    # 3. Non-critical contextual feeds (WARNING only - non-blocking)
    for t in ["dwh.fact_port_activity", "dwh.fact_commodity_prices", "dwh.fact_events"]:
        n = v(f"SELECT count(*) FROM {t}")
        add(t, "row_count>0", n > 0, f"{n} rows (contextual feed)", severity="WARNING")

    # 4. Inventory data integrity
    add(
        "dwh.fact_inventory_daily",
        "no_negative_stock",
        v("SELECT count(*) FROM dwh.fact_inventory_daily WHERE on_hand < 0") == 0,
        "min on_hand >= 0",
        severity="CRITICAL",
    )
    bad_inv = v("SELECT count(*) FROM dwh.fact_inventory_daily WHERE on_order < 0 OR safety_stock < 0 OR reorder_point < 0")
    add(
        "dwh.fact_inventory_daily",
        "non_negative_params",
        bad_inv == 0,
        f"{bad_inv} invalid inventory params",
        severity="CRITICAL",
    )
    add(
        "dwh.fact_inventory_daily",
        "unique_key",
        v("SELECT count(*) - count(DISTINCT (date, warehouse_id, component_id)) FROM dwh.fact_inventory_daily") == 0,
        "no duplicate (date, warehouse, component)",
        severity="CRITICAL",
    )

    # 5. Demand data integrity
    neg_demand = v("SELECT count(*) FROM dwh.fact_demand_daily WHERE demand_qty < 0")
    add(
        "dwh.fact_demand_daily",
        "no_negative_demand",
        neg_demand == 0,
        f"{neg_demand} negative demand records",
        severity="CRITICAL",
    )
    orphan_demand = v(
        "SELECT count(*) FROM dwh.fact_demand_daily d "
        "LEFT JOIN dwh.dim_warehouse w USING (warehouse_id) WHERE w.warehouse_id IS NULL"
    )
    add(
        "dwh.fact_demand_daily",
        "warehouse_foreign_key",
        orphan_demand == 0,
        f"{orphan_demand} orphan demand records",
        severity="CRITICAL",
    )

    # 6. Orders and shipments integrity
    bad = v("SELECT count(*) FROM dwh.fact_orders WHERE promised_date < po_date")
    add("dwh.fact_orders", "promised_date>=po_date", bad == 0, f"{bad} violations", severity="CRITICAL")
    orphan = v(
        "SELECT count(*) FROM dwh.fact_orders o "
        "LEFT JOIN dwh.dim_supplier s USING (supplier_id) WHERE s.supplier_id IS NULL"
    )
    add("dwh.fact_orders", "supplier_foreign_key", orphan == 0, f"{orphan} orphan orders", severity="CRITICAL")
    orphan = v(
        "SELECT count(*) FROM dwh.fact_shipments s "
        "LEFT JOIN dwh.fact_orders o USING (order_id) WHERE o.order_id IS NULL"
    )
    add("dwh.fact_shipments", "order_foreign_key", orphan == 0, f"{orphan} orphan shipments", severity="CRITICAL")

    # 7. Feed point-in-time / available dates
    bad = v("SELECT count(*) FROM dwh.fact_weather_daily WHERE available_date <= record_date")
    add(
        "dwh.fact_weather_daily",
        "available_after_record",
        bad == 0,
        f"{bad} rows with available_date <= record_date",
        severity="CRITICAL",
    )
    bad = v("SELECT count(*) FROM dwh.fact_indicators WHERE available_date < record_date")
    add(
        "dwh.fact_indicators",
        "available_after_record",
        bad == 0,
        f"{bad} violations",
        severity="CRITICAL",
    )

    # 8. Feed freshness SLAs
    max_inv = v("SELECT max(date) FROM dwh.fact_inventory_daily", default=None)
    if max_inv is not None and not pd.isna(max_inv):
        erp_end = pd.Timestamp(max_inv)
        # Critical freshness feeds
        for name, sql, limit in [
            ("weather", "SELECT max(record_date) FROM dwh.fact_weather_daily", 7),
        ]:
            val = v(sql, default=None)
            if val is not None and not pd.isna(val):
                lag = (erp_end - pd.Timestamp(val)).days
                add(f"freshness.{name}", f"within_{limit}_days", lag <= limit, f"{lag} days behind ERP data (SLA: {limit}d)", severity="CRITICAL")
            else:
                add(f"freshness.{name}", f"within_{limit}_days", False, "No data found", severity="CRITICAL")

        # Contextual non-critical feeds (WARNING only - non-blocking when raw monthly/maritime archives are absent or lagged)
        for name, sql, limit in [
            ("gscpi", "SELECT max(record_date) FROM dwh.fact_indicators WHERE indicator_code='GSCPI'", 35),
            ("port_activity", "SELECT max(record_date) FROM dwh.fact_port_activity", 14),
            ("commodity_prices", "SELECT max(record_date) FROM dwh.fact_commodity_prices", 5),
        ]:
            val = v(sql, default=None)
            if val is not None and not pd.isna(val):
                lag = (erp_end - pd.Timestamp(val)).days
                add(f"freshness.{name}", f"within_{limit}_days", lag <= limit, f"{lag} days behind ERP data (contextual SLA: {limit}d)", severity="WARNING")
            else:
                add(f"freshness.{name}", f"within_{limit}_days", False, "No contextual data found (warning only)", severity="WARNING")

    return out


def checks_post_model(eng) -> list[DQCheckItem]:
    """Stage B: Post-model data quality validation.

    Validates:
    - Point-in-time feature completeness (stockpoint and supplier daily features)
    - Risk score bounds [0, 100] (stockpoint and supplier risk scores)
    - Feature null rates (delay_mean_14d < 30%, cover_days < 5%)
    - Forecast consistency and feature look-ahead boundaries
    """
    def v(sql, default=0):
        try:
            val = pd.read_sql(text(sql), eng).iloc[0, 0]
            return default if (val is None or pd.isna(val)) else val
        except Exception as exc:
            log.warning("Post-model check query failed: %s (%s)", sql, exc)
            out.append(DQCheckItem("query", "ERROR", False, "DQ query failed: " + type(exc).__name__))
            return None if default is None else float("nan")

    out: list[DQCheckItem] = []

    def add(table: str, name: str, passed: bool, details: Any, severity: str = "CRITICAL"):
        out.append(DQCheckItem(table, name, bool(passed), str(details), severity=severity))

    # 1. Feature and Risk score tables completeness
    for t in [
        "features.stockpoint_daily",
        "features.supplier_daily",
        "serving.risk_scores_stockpoint",
        "serving.risk_scores_supplier",
    ]:
        n = v(f"SELECT count(*) FROM {t}")
        add(t, "row_count>0", n > 0, f"{n} rows", severity="CRITICAL")

    # 2. Risk score bounded range [0, 100]
    rng_sp = v("SELECT count(*) FROM serving.risk_scores_stockpoint WHERE score < 0 OR score > 100")
    add("serving.risk_scores_stockpoint", "score_in_0_100", rng_sp == 0, f"{rng_sp} out of range", severity="CRITICAL")
    rng_su = v("SELECT count(*) FROM serving.risk_scores_supplier WHERE score < 0 OR score > 100")
    add("serving.risk_scores_supplier", "score_in_0_100", rng_su == 0, f"{rng_su} out of range", severity="CRITICAL")

    # 3. Null rate bounds
    na_su = v("SELECT avg((delay_mean_14d IS NULL)::int) FROM features.supplier_daily", default=None)
    if na_su is not None and not pd.isna(na_su):
        add("features.supplier_daily", "null_rate<30%", float(na_su) < 0.3, f"delay_mean_14d null rate {float(na_su):.1%}", severity="CRITICAL")
    else:
        add("features.supplier_daily", "null_rate<30%", False, "No supplier feature rows", severity="CRITICAL")

    na_sp = v("SELECT avg((cover_days IS NULL)::int) FROM features.stockpoint_daily", default=None)
    if na_sp is not None and not pd.isna(na_sp):
        add("features.stockpoint_daily", "null_rate<5%", float(na_sp) < 0.05, f"cover_days null rate {float(na_sp):.1%}", severity="CRITICAL")
    else:
        add("features.stockpoint_daily", "null_rate<5%", False, "No stockpoint feature rows", severity="CRITICAL")

    # 4. Forecast and Feature consistency: no feature rows beyond last inventory data day
    fut = v("SELECT count(*) FROM features.stockpoint_daily WHERE as_of_date > (SELECT max(date) FROM dwh.fact_inventory_daily)")
    add("features.stockpoint_daily", "no_rows_after_last_data_day", fut == 0, f"{fut} look-ahead rows", severity="CRITICAL")

    # 5. Serving forecasts completeness and validity
    n_fc = v("SELECT count(*) FROM serving.forecasts")
    add("serving.forecasts", "row_count>0", n_fc > 0, f"{n_fc} forecast rows", severity="CRITICAL")
    neg_fc = v("SELECT count(*) FROM serving.forecasts WHERE yhat < 0")
    add("serving.forecasts", "no_negative_forecasts", neg_fc == 0, f"{neg_fc} negative forecasts", severity="CRITICAL")

    # 6. Serving forecasts operational date alignment
    max_fcst = v("SELECT max(generated_on) FROM serving.forecasts", default=None)
    max_inv = v("SELECT max(date) FROM dwh.fact_inventory_daily", default=None)
    if max_fcst is not None and max_inv is not None and not pd.isna(max_fcst) and not pd.isna(max_inv):
        fc_date_match = pd.Timestamp(max_fcst).date() == pd.Timestamp(max_inv).date()
        add(
            "serving.forecasts",
            "forecast_date_matches_operational_date",
            fc_date_match,
            f"forecast generated_on ({max_fcst}) vs inventory date ({max_inv})",
            severity="CRITICAL",
        )
    else:
        add(
            "serving.forecasts",
            "forecast_date_matches_operational_date",
            False,
            f"Missing forecast generated_on ({max_fcst}) or inventory date ({max_inv})",
            severity="CRITICAL",
        )

    return out


def checks(eng) -> list[DQCheckItem]:
    """Execute all checks across Stage A and Stage B (backward compatibility)."""
    return checks_pre_features(eng) + checks_post_model(eng)


def run(eng=None, as_of=None, stage: Literal["pre", "post", "all"] = "pre") -> dict[str, Any]:
    """Run data quality checks for Stage A (pre), Stage B (post), or all stages."""
    from supplypulse.transform.data_contract import run_full_contract_checks
    eng = eng or get_engine()

    if stage == "pre":
        items = checks_pre_features(eng)
        contract_res = run_full_contract_checks(eng, as_of_date=as_of)
    elif stage == "post":
        items = checks_post_model(eng)
        contract_res = {"critical_failures": [], "warnings": [], "all_passed": True}
    else:  # "all"
        items = checks_pre_features(eng) + checks_post_model(eng)
        contract_res = run_full_contract_checks(eng, as_of_date=as_of)

    # Persist checks into serving.dq_results
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM serving.dq_results WHERE checked_at < now() - interval '30 days'")
            for item in items:
                detail_str = f"[{item.severity}] {item.details}" if item.severity == "WARNING" else item.details
                record_dq(cur, item.table, item.name, item.passed, detail_str)
        conn.commit()
    finally:
        conn.close()

    failed_critical = [(item.table, item.name) for item in items if not item.passed and item.severity == "CRITICAL"]
    warnings = [(item.table, item.name) for item in items if not item.passed and item.severity == "WARNING"]
    if contract_res.get("warnings"):
        for w in contract_res["warnings"]:
            warnings.append(("data_contract", str(w)))

    contract_critical = contract_res.get("critical_failures", [])
    all_passed = (len(failed_critical) == 0 and len(contract_critical) == 0)

    return {
        "stage": stage,
        "checks": len(items),
        "failed_critical": failed_critical,
        "warnings": warnings,
        "failed": failed_critical,  # Backward compatibility: callers checking `if result.get("failed")` will only block on critical failures
        "contracts": contract_res,
        "all_passed": all_passed,
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print(run(stage="all"))
