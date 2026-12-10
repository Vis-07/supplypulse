"""Unit tests for Stage A (Pre-feature) and Stage B (Post-model) Data Quality Separation.

Verifies:
- Separation of pre-feature validation from post-model validation.
- Non-critical contextual feeds (PortWatch maritime activity, commodity prices) are WARNINGS, NOT pipeline-blocking errors.
- Critical feed failures (negative inventory, order integrity violations, weather freshness SLA) are CRITICAL and block the pipeline.
- Clean database bootstrap support: pre-feature checks do not fail on unpopulated downstream feature/scoring tables.
- Pipeline _dq_pre and _dq_post integration.
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from supplypulse.pipeline import _dq_post, _dq_pre
from supplypulse.transform.dq_checks import (
    DQCheckItem,
    checks_post_model,
    checks_pre_features,
    run,
)


def test_dq_check_item_backward_compatibility():
    """Verify DQCheckItem behaves like a 4-tuple while providing severity classification."""
    item = DQCheckItem("dwh.fact_port_activity", "row_count>0", False, "0 rows", severity="WARNING")

    # 4-element unpacking
    table, check, passed, details = item
    assert table == "dwh.fact_port_activity"
    assert check == "row_count>0"
    assert passed is False
    assert details == "0 rows"

    # Severity attribute
    assert item.severity == "WARNING"
    assert item[4] == "WARNING"


def test_pre_feature_dq_non_critical_contextual_warning_does_not_block():
    """Verify that empty PortWatch or commodity tables produce non-blocking WARNINGS."""
    def fake_read_sql(sql_text, eng):
        query = str(sql_text).lower()
        # Violation checks must return 0
        if "on_hand < 0" in query or "on_order < 0" in query or "demand_qty < 0" in query or "is null" in query or "distinct" in query:
            return pd.DataFrame([[0]])
        if "promised_date < po_date" in query or "available_date" in query:
            return pd.DataFrame([[0]])
        # PortWatch and commodities are empty
        if "fact_port_activity" in query or "fact_commodity_prices" in query or "fact_events" in query:
            return pd.DataFrame([[0]])
        # Core tables have rows
        if "count(*)" in query and "fact_" in query:
            return pd.DataFrame([[100]])
        if "max(date)" in query or "max(record_date)" in query:
            return pd.DataFrame([[pd.Timestamp("2026-11-01")]])
        return pd.DataFrame([[0]])

    mock_engine = MagicMock()
    with patch("pandas.read_sql", side_effect=fake_read_sql):
        items = checks_pre_features(mock_engine)

    # Contextual feeds should have severity WARNING
    port_item = next(i for i in items if i.table == "dwh.fact_port_activity")
    assert port_item.passed is False
    assert port_item.severity == "WARNING"

    comm_item = next(i for i in items if i.table == "dwh.fact_commodity_prices")
    assert comm_item.passed is False
    assert comm_item.severity == "WARNING"

    # Core ERP tables should pass with severity CRITICAL
    orders_item = next(i for i in items if i.table == "dwh.fact_orders" and i.name == "row_count>0")
    assert orders_item.passed is True
    assert orders_item.severity == "CRITICAL"

    # Now verify run() does not mark these warnings as blocking critical failures
    mock_conn = MagicMock()
    with patch("pandas.read_sql", side_effect=fake_read_sql), \
         patch("supplypulse.transform.dq_checks.get_connection", return_value=mock_conn), \
         patch("supplypulse.transform.data_contract.run_full_contract_checks", return_value={"critical_failures": [], "warnings": ["portwatch lag"], "all_passed": True}):
        res = run(mock_engine, stage="pre")

    assert res["all_passed"] is True
    assert len(res["failed_critical"]) == 0
    assert len(res["warnings"]) > 0

    # Pipeline _dq_pre must not raise an exception when only warnings exist
    with patch("supplypulse.transform.dq_checks.run", return_value=res):
        out = _dq_pre()
        assert out["all_passed"] is True


def test_pre_feature_dq_critical_failure_blocks_pipeline():
    """Verify that core ERP violations (negative inventory) are CRITICAL and block pipeline."""
    def fake_read_sql(sql_text, eng):
        query = str(sql_text).lower()
        # Report negative stock violation
        if "on_hand < 0" in query:
            return pd.DataFrame([[5]])  # 5 negative inventory records
        if "count(*)" in query and "fact_" in query:
            return pd.DataFrame([[100]])
        if "max(date)" in query or "max(record_date)" in query:
            return pd.DataFrame([[pd.Timestamp("2026-11-01")]])
        return pd.DataFrame([[0]])

    mock_engine = MagicMock()
    mock_conn = MagicMock()
    with patch("pandas.read_sql", side_effect=fake_read_sql), \
         patch("supplypulse.transform.dq_checks.get_connection", return_value=mock_conn), \
         patch("supplypulse.transform.data_contract.run_full_contract_checks", return_value={"critical_failures": [], "warnings": [], "all_passed": True}):
        res = run(mock_engine, stage="pre")

    assert res["all_passed"] is False
    assert ("dwh.fact_inventory_daily", "no_negative_stock") in res["failed_critical"]

    # Pipeline _dq_pre must raise RuntimeError
    with patch("supplypulse.transform.dq_checks.run", return_value=res):
        with pytest.raises(RuntimeError, match="Stage A pre-feature data quality checks failed"):
            _dq_pre()


def test_post_model_dq_bounds_and_null_rates():
    """Verify Stage B post-model DQ validates risk score bounds [0, 100] and null rates."""
    def fake_read_sql(sql_text, eng):
        query = str(sql_text).lower()
        if "score < 0 or score > 100" in query:
            return pd.DataFrame([[2]])  # 2 scores out of bounds!
        if "count(*)" in query:
            return pd.DataFrame([[50]])
        if "delay_mean_14d is null" in query:
            return pd.DataFrame([[0.05]])  # 5% null rate (ok)
        if "cover_days is null" in query:
            return pd.DataFrame([[0.02]])  # 2% null rate (ok)
        if "max(date)" in query or "max(generated_on)" in query:
            return pd.DataFrame([[pd.Timestamp("2026-11-01")]])
        return pd.DataFrame([[0]])

    mock_engine = MagicMock()
    mock_conn = MagicMock()
    with patch("pandas.read_sql", side_effect=fake_read_sql), \
         patch("supplypulse.transform.dq_checks.get_connection", return_value=mock_conn):
        res = run(mock_engine, stage="post")

    assert res["all_passed"] is False
    assert ("serving.risk_scores_stockpoint", "score_in_0_100") in res["failed_critical"]

    with patch("supplypulse.transform.dq_checks.run", return_value=res):
        with pytest.raises(RuntimeError, match="Stage B post-model data quality checks failed"):
            _dq_post()


def test_missing_forecasts_is_critical_failure():
    """Verify that missing forecasts in Stage B is CRITICAL, not a warning."""
    def fake_read_sql(sql_text, eng):
        query = str(sql_text).lower()
        if "serving.forecasts" in query and "count(*)" in query:
            return pd.DataFrame([[0]])  # 0 forecast rows!
        if "count(*)" in query:
            return pd.DataFrame([[50]])
        if "max(date)" in query or "max(generated_on)" in query:
            return pd.DataFrame([[pd.Timestamp("2026-11-01")]])
        return pd.DataFrame([[0]])

    mock_engine = MagicMock()
    items = checks_post_model(mock_engine)
    fc_item = next(i for i in items if i.table == "serving.forecasts" and i.name == "row_count>0")
    assert fc_item.passed is False
    assert fc_item.severity == "CRITICAL"


def test_clean_database_bootstrap_stage_a_does_not_require_downstream_tables():
    """Verify Stage A pre-feature validation does NOT check or require downstream features or risk tables."""
    executed_queries = []

    def fake_read_sql(sql_text, eng):
        q = str(sql_text).lower()
        executed_queries.append(q)
        if "count(*)" in q and "fact_" in q:
            return pd.DataFrame([[100]])
        if "max(date)" in q or "max(record_date)" in q:
            return pd.DataFrame([[pd.Timestamp("2026-11-01")]])
        return pd.DataFrame([[0]])

    mock_engine = MagicMock()
    with patch("pandas.read_sql", side_effect=fake_read_sql):
        items = checks_pre_features(mock_engine)

    # Assert NO query or check targets features.* or serving.*
    for item in items:
        assert not item.table.startswith("features.")
        assert not item.table.startswith("serving.")

    for q in executed_queries:
        assert "features." not in q
        assert "serving." not in q


def test_individual_erp_entity_freshness_slas():
    """Verify that each ERP entity (inventory, demand, orders, shipments, suppliers) has independent freshness checks."""
    from datetime import date

    from supplypulse.transform.data_contract import verify_freshness_slas

    ref_date = date(2026, 11, 5)

    def fake_read_sql(sql_text, eng):
        q = str(sql_text).lower()
        if "fact_inventory_daily" in q:
            return pd.DataFrame([[pd.Timestamp("2026-11-05")]])  # Inventory is today (healthy)
        if "fact_demand_daily" in q:
            return pd.DataFrame([[pd.Timestamp("2026-11-05")]])  # Demand is today (healthy)
        if "fact_orders" in q:
            return pd.DataFrame([[pd.Timestamp("2026-10-20")]])  # Orders is 16 days stale!
        if "fact_shipments" in q:
            return pd.DataFrame([[pd.Timestamp("2026-11-04")]])  # Shipments is 1 day ago (healthy)
        if "dim_supplier" in q:
            return pd.DataFrame([[pd.Timestamp("2026-11-01")]])  # Suppliers is 4 days ago (healthy within 14d)
        if "fact_weather_daily" in q:
            return pd.DataFrame([[pd.Timestamp("2026-11-05")]])
        if "gscpi" in q:
            return pd.DataFrame([[pd.Timestamp("2026-11-01")]])
        if "fact_port_activity" in q:
            return pd.DataFrame([[pd.Timestamp("2026-11-01")]])
        if "fact_commodity_prices" in q:
            return pd.DataFrame([[pd.Timestamp("2026-11-01")]])
        return pd.DataFrame([[None]])

    mock_engine = MagicMock()
    with patch("pandas.read_sql", side_effect=fake_read_sql):
        results = verify_freshness_slas(mock_engine, as_of_date=ref_date)

    res_map = {r.source_name: r for r in results}

    # Verify all 5 entities exist in freshness results
    assert "erp_inventory" in res_map
    assert "erp_demand" in res_map
    assert "erp_orders" in res_map
    assert "erp_shipments" in res_map
    assert "erp_suppliers" in res_map

    # Inventory is fresh today
    assert res_map["erp_inventory"].passed is True
    assert res_map["erp_inventory"].status == "HEALTHY"

    # Orders is 16 days stale vs SLA of 3 days -> must NOT be reported as healthy
    assert res_map["erp_orders"].passed is False
    assert res_map["erp_orders"].status == "SLA_BREACH"
    assert res_map["erp_orders"].lag_days == 16


def test_reconcile_pipeline_erp_reporting():
    """Verify ERP entities report direct validated upsert reconciliation across both SUCCESS and FAILED batches."""
    from supplypulse.transform.data_contract import reconcile_pipeline

    def fake_read_sql(sql_text, eng):
        q = str(sql_text).lower()
        if "erp_ingestion_registry" in q:
            # Check latest batch: Batch 2 succeeded
            if "status" in q and "order by" in q:
                return pd.DataFrame([{"status": "SUCCESS"}])
            # Aggregate across both Batch 1 (FAILED: incoming=100, valid=90, rejected=10) and Batch 2 (SUCCESS: incoming=400, valid=400, rejected=0)
            return pd.DataFrame([{"incoming": 500, "valid": 490, "rejected": 10, "db_write_failures": 0}])
        if "fact_" in q or "dim_" in q:
            return pd.DataFrame([[490]])
        return pd.DataFrame([[100]])

    mock_engine = MagicMock()
    with patch("pandas.read_sql", side_effect=fake_read_sql):
        results = reconcile_pipeline(mock_engine)

    res_map = {r.source_name: r for r in results}
    assert "orders" in res_map
    assert "shipments" in res_map
    assert "inventory" in res_map
    assert "demand" in res_map
    assert "suppliers" in res_map
    assert "ERP Direct Validated Upsert" in res_map["orders"].details
    assert res_map["orders"].file_or_api_rows == 500
    assert res_map["orders"].staging_rows == 490
    assert res_map["orders"].drop_rate_pct == 2.0  # (10 rejected across failed+success batches) / 500 = 2%
    assert res_map["orders"].passed is True


def test_actual_sql_freshness_queries_against_postgres(db_ready):
    """Verify that actual SQL freshness queries run against PostgreSQL without missing column or table errors."""
    from sqlalchemy import text

    from supplypulse.db import get_engine
    from supplypulse.transform.data_contract import reconcile_pipeline, verify_freshness_slas

    eng = get_engine()

    # 1. Execute full freshness SLA suite directly against live PostgreSQL database (no mocks)
    freshness = verify_freshness_slas(eng)
    assert len(freshness) >= 5
    names = {f.source_name for f in freshness}
    assert "erp_inventory" in names
    assert "erp_demand" in names
    assert "erp_orders" in names
    assert "erp_shipments" in names
    assert "erp_suppliers" in names
    assert "erp_operational" in names

    # 2. Test each individual SQL query directly to guarantee schema adherence (no undefined columns)
    queries = [
        "SELECT max(date) FROM dwh.fact_inventory_daily",
        "SELECT max(date) FROM dwh.fact_demand_daily",
        "SELECT max(po_date) FROM dwh.fact_orders",
        "SELECT max(ship_date) FROM dwh.fact_shipments",
        "SELECT max(ingested_at::date) FROM dwh.dim_supplier",
        "SELECT max(ingested_at::date) FROM dwh.fact_orders",
        "SELECT max(ingested_at::date) FROM dwh.fact_shipments",
        "SELECT max(ingested_at)::date FROM dwh.erp_ingestion_registry WHERE entity_type = 'orders' AND status = 'SUCCESS'",
        "SELECT max(ingested_at)::date FROM dwh.erp_ingestion_registry WHERE entity_type = 'suppliers' AND status = 'SUCCESS'",
    ]
    with eng.connect() as conn:
        for q in queries:
            # Must succeed without throwing psycopg2.errors.UndefinedColumn or UndefinedTable
            conn.execute(text(q)).scalar()

    # 3. Test actual reconcile_pipeline on PostgreSQL
    recon = reconcile_pipeline(eng)
    assert len(recon) >= 5
    recon_names = {r.source_name for r in recon}
    assert {"orders", "shipments", "inventory", "demand", "suppliers"}.issubset(recon_names)


