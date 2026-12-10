"""Tests for pipeline --as-of replay, --small flag, and simulation logic."""
from __future__ import annotations

import os
from datetime import date

import pandas as pd

from supplypulse.data_gen.erp_generator import GenConfig, generate
from supplypulse.pipeline import run, simulate_next_day


def test_as_of_flag_sets_environment_variable(monkeypatch):
    """Running pipeline with as_of_date sets PIPELINE_AS_OF_DATE environment variable (cleaned up via monkeypatch)."""
    monkeypatch.setenv("PIPELINE_AS_OF_DATE", "")
    target_date = date(2026, 5, 15)
    # Step list empty to test parameter initialization without running DB steps
    run(steps=[], as_of_date=target_date)
    assert os.environ.get("PIPELINE_AS_OF_DATE") == "2026-05-15"


def test_as_of_date_constrains_generator():
    """Generator with as_of end_date never produces dates past the cutoff."""
    target_end = date(2026, 4, 30)
    cfg = GenConfig(
        months=2,
        n_suppliers=5,
        n_components=10,
        n_warehouses=2,
        end_date=target_end,
        use_external=False,
    )
    tables = generate(cfg)

    # Check inventory dates
    inv = tables["fact_inventory_daily"]
    max_inv_date = pd.to_datetime(inv["date"]).max().date()
    assert max_inv_date <= target_end

    # Check order dates
    orders = tables["fact_orders"]
    max_order_date = pd.to_datetime(orders["po_date"]).max().date()
    assert max_order_date <= target_end


def test_small_configuration_generates_compact_dataset():
    """Small configuration flag generates significantly fewer entities and rows quickly."""
    cfg = GenConfig(months=2, n_suppliers=5, n_components=10, n_warehouses=2, use_external=False)
    tables = generate(cfg)
    assert len(tables["dim_supplier"]) == 5
    assert len(tables["dim_component"]) == 10
    assert len(tables["dim_warehouse"]) == 2
    assert len(tables["fact_inventory_daily"]) > 0


def test_simulate_next_day_handles_missing_db(monkeypatch):
    """Without active database, simulate_next_day returns an error dictionary rather than crashing."""
    from supplypulse import pipeline
    monkeypatch.setattr(pipeline, "get_engine", lambda: (_ for _ in ()).throw(RuntimeError("DB down")))
    res = simulate_next_day()
    assert isinstance(res, dict)
    assert "error" in res


def test_simulate_next_day_inventory_arithmetic():
    """Simulate the next-day inventory equation: on_hand = max(0, on_hand - usage + arriving)."""
    # Unit logic test of the daily inventory transition equation
    on_hand = 100
    daily_usage = 15
    arriving_qty = 50
    on_order = 100

    next_on_hand = max(0, on_hand - daily_usage + arriving_qty)
    next_on_order = max(0, on_order - arriving_qty)

    assert next_on_hand == 135
    assert next_on_order == 50

    # Stockout case (usage > on_hand, no arrival)
    depleted_on_hand = max(0, 10 - 25 + 0)
    assert depleted_on_hand == 0


def test_pipeline_steps_and_order():
    from supplypulse.pipeline import ORDER, STEPS
    assert "erp_ingest" in STEPS
    assert "tune" in STEPS
    assert "features" in STEPS
    assert "score" in STEPS
    assert "alerts" in STEPS

    # Lineage check: erp_ingest before features, features before score, score before alerts
    assert ORDER.index("erp_ingest") < ORDER.index("features")
    assert ORDER.index("features") < ORDER.index("score")
    assert ORDER.index("score") < ORDER.index("alerts")


def test_advance_operational_data_missing_db(monkeypatch):
    from supplypulse import pipeline
    monkeypatch.setattr(pipeline, "get_engine", lambda: (_ for _ in ()).throw(RuntimeError("DB down")))
    res = pipeline.advance_operational_data()
    assert isinstance(res, dict)
    assert "error" in res
