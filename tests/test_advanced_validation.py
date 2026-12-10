"""Unit tests for advanced validation: cluster bootstrap, rolling origin, and multi-seed evaluations."""
from __future__ import annotations

import numpy as np
import pandas as pd

from supplypulse.models.advanced_validation import (
    cluster_bootstrap_ci,
    label_sensitivity_analysis,
    multi_seed_disruption_evaluation,
    rolling_origin_evaluation,
)


def test_cluster_bootstrap_confidence_intervals():
    """Cluster bootstrapping computes valid non-degenerate 95% confidence intervals."""
    rng = np.random.default_rng(42)
    n_clusters = 20
    rows_per_cluster = 30
    records = []

    for c in range(n_clusters):
        cluster_bias = rng.normal(0, 0.5)
        for _ in range(rows_per_cluster):
            score = float(rng.uniform(0, 1) + 0.3 * cluster_bias)
            score_clamped = min(max(score, 0.0), 1.0)
            target = 1 if (score_clamped + rng.normal(0, 0.2)) > 0.5 else 0
            records.append({
                "cluster_id": f"CL_{c}",
                "y_true": target,
                "y_pred": score_clamped,
            })

    df = pd.DataFrame(records)
    res = cluster_bootstrap_ci(df, cluster_col="cluster_id", y_col="y_true", pred_col="y_pred", n_bootstraps=100)

    assert "roc_auc" in res
    assert "pr_auc" in res

    roc = res["roc_auc"]
    assert roc["ci_lower"] <= roc["mean"] <= roc["ci_upper"]
    assert 0.0 <= roc["ci_lower"] <= 1.0
    assert 0.0 <= roc["ci_upper"] <= 1.0

    pr = res["pr_auc"]
    assert pr["ci_lower"] <= pr["mean"] <= pr["ci_upper"]


def test_rolling_origin_evaluation_edge_cases():
    """Insufficient or malformed data should return clean status structures instead of raising."""
    res_none = rolling_origin_evaluation(None)
    assert res_none["status"] == "skipped_no_data"

    small_df = pd.DataFrame({"as_of_date": pd.date_range("2026-01-01", periods=10), "y_stockout_14d": [0] * 10})
    res_small = rolling_origin_evaluation(small_df)
    assert res_small["status"] in ("skipped_no_data", "insufficient_time_span")


def test_validation_rejects_days_to_stockout_leakage():
    """Passing days_to_stockout or future lookahead columns must raise ValueError to prevent label leakage."""
    import pytest

    df = pd.DataFrame({
        "as_of_date": pd.date_range("2026-01-01", periods=250),
        "days_to_stockout": np.random.uniform(1, 30, size=250),
        "f1": np.random.normal(0, 1, size=250),
        "y_stockout_14d": np.random.binomial(1, 0.2, size=250),
    })

    # Must raise ValueError when days_to_stockout is passed to rolling_origin_evaluation
    with pytest.raises(ValueError) as excinfo:
        rolling_origin_evaluation(df, feature_cols=["f1", "days_to_stockout"])
    assert "leakage" in str(excinfo.value).lower()

    # Must raise ValueError when days_to_stockout is passed to label_sensitivity_analysis
    with pytest.raises(ValueError) as excinfo2:
        label_sensitivity_analysis(df_stockpoint=df, feature_cols=["f1", "days_to_stockout"])
    assert "leakage" in str(excinfo2.value).lower()


def test_rolling_origin_evaluation_with_gap():
    """Rolling-origin evaluation fits models across sequential temporal origins with 14d gap."""
    rng = np.random.default_rng(42)
    n_days = 150
    dates = pd.date_range("2026-01-01", periods=n_days, freq="D")
    records = []

    for d in dates:
        for entity in range(10):
            f1 = float(rng.normal(0, 1))
            f2 = float(rng.normal(0, 1))
            prob = 1.0 / (1.0 + np.exp(-(0.8 * f1 - 0.5 * f2)))
            y = int(rng.uniform() < prob)
            records.append({
                "as_of_date": d,
                "entity_id": f"E_{entity}",
                "f1": f1,
                "f2": f2,
                "y_stockout_14d": y,
            })

    df = pd.DataFrame(records)
    res = rolling_origin_evaluation(
        df,
        time_col="as_of_date",
        target_col="y_stockout_14d",
        feature_cols=["f1", "f2"],
        n_splits=2,
        gap_days=14,
        test_window_days=30,
    )

    assert res["status"] == "success"
    assert len(res["splits"]) >= 1
    assert "mean_roc_auc" in res["summary"]
    assert res["summary"]["mean_roc_auc"] > 0.5


def test_label_sensitivity_analysis_horizons_and_thresholds():
    """Sensitivity analysis checks multi-horizon stockout labels and shipment delay thresholds."""
    rng = np.random.default_rng(42)
    n_days = 90
    dates = pd.date_range("2026-01-01", periods=n_days, freq="D")

    sp_records = []
    for d in dates:
        for _ in range(5):
            feat = float(rng.normal(0, 1))
            sp_records.append({
                "as_of_date": d,
                "feat1": feat,
                "y_stockout_7d": int(rng.uniform() < 0.15),
                "y_stockout_14d": int(rng.uniform() < 0.25),
                "y_stockout_21d": int(rng.uniform() < 0.35),
                "y_stockout_28d": int(rng.uniform() < 0.45),
            })
    df_sp = pd.DataFrame(sp_records)

    ship_records = []
    for d in dates:
        for _ in range(5):
            delay = float(rng.exponential(2.0))
            ship_records.append({
                "po_date": d,
                "distance": float(rng.uniform(100, 2000)),
                "delay_days": delay,
            })
    df_ship = pd.DataFrame(ship_records)

    res = label_sensitivity_analysis(df_stockpoint=df_sp, df_shipment=df_ship, time_col="as_of_date", gap_days=7)

    assert "stockpoint_prediction_horizons" in res
    assert "shipment_delay_thresholds" in res

    sp_h = res["stockpoint_prediction_horizons"]
    assert len(sp_h) >= 2
    for h_row in sp_h:
        assert h_row["horizon_days"] in [7, 14, 21, 28]
        assert "roc_auc" in h_row
        assert "pr_auc" in h_row

    ship_th = res["shipment_delay_thresholds"]
    assert len(ship_th) >= 2
    for th_row in ship_th:
        assert th_row["late_threshold_days"] in [1, 3, 5]
        assert "roc_auc" in th_row


def test_multi_seed_disruption_evaluation():
    """Multi-seed evaluation regenerates synthetic data per seed and measures real detection & delay."""
    # Test on 2 seeds with small configuration for test execution speed
    res = multi_seed_disruption_evaluation(seeds=[42, 101], months=4, n_suppliers=8, n_components=15)

    assert res["status"] == "success"
    assert res["seeds_evaluated"] == 2
    assert "mean_detection_rate" in res
    assert 0.0 <= res["mean_detection_rate"] <= 1.0
    assert "mean_detection_delay_days" in res
    assert res["mean_detection_delay_days"] >= 0.0
    assert "per_seed_results" in res
    assert len(res["per_seed_results"]) == 2
    assert "per_event_type_breakdown" in res

