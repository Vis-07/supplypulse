"""Unit tests for SupplyPulse scoring formulas, hand-calculated examples, and cost-based tuning."""
import numpy as np
import pandas as pd

from supplypulse import config as C
from supplypulse.risk.scoring import (
    clip01,
    fit_optimal_score_weights,
    level_of,
    supplier_rule_score,
    supplier_score,
)
from supplypulse.risk.tune import (
    tune_cost_based_threshold,
)


def test_clip01_bounds():
    assert clip01(-0.5) == 0.0
    assert clip01(0.0) == 0.0
    assert clip01(0.55) == 0.55
    assert clip01(1.0) == 1.0
    assert clip01(1.5) == 1.0


def test_level_of_thresholds():
    assert level_of(0.0) == "low"
    assert level_of(24.9) == "low"
    assert level_of(25.0) == "medium"
    assert level_of(49.9) == "medium"
    assert level_of(50.0) == "high"
    assert level_of(74.9) == "high"
    assert level_of(75.0) == "critical"
    assert level_of(100.0) == "critical"


def test_hand_calculated_scoring_example():
    """Verify hand-calculated composite risk score against formula."""
    # Hand-calculated subscores:
    sub = pd.DataFrame([{
        "reliability": 60.0,
        "leadtime": 70.0,
        "inventory": 40.0,
        "financial": 20.0,
        "weather": 50.0,
        "country": 10.0,
        "event": 80.0,
        "port": 30.0,
        "dependency": 50.0,
    }])

    # Expected weighted sum with C.SUPPLIER_WEIGHTS:
    # 60*0.18 + 70*0.20 + 40*0.18 + 20*0.08 + 50*0.05 + 10*0.04 + 80*0.07 + 30*0.08 + 50*0.12
    # = 10.8 + 14.0 + 7.2 + 1.6 + 2.5 + 0.4 + 5.6 + 2.4 + 6.0 = 50.5
    raw_expected = 50.5
    rule_score = float(supplier_rule_score(sub, weights=C.SUPPLIER_WEIGHTS).iloc[0])
    assert abs(rule_score - raw_expected) < 1e-4

    # Also verify that learned weights evaluation runs without error
    learned_rule_score = float(supplier_rule_score(sub).iloc[0])
    assert 0.0 <= learned_rule_score <= 100.0

    # Blending with ML disruption probability
    # ML prob = 0.45, P_REF = 0.60 -> ML score = 100 * (0.45 / 0.60) = 75.0
    # Blend: (1 - 0.30) * 50.5 + 0.30 * 75.0 = 35.35 + 22.50 = 57.85
    ml_prob = pd.Series([0.45])
    final_score = float(supplier_score(ml_prob, rule_score).iloc[0])
    assert abs(final_score - 57.85) < 1e-2
    assert level_of(final_score) == "high"


def test_fit_optimal_weights():
    """Verify constrained SLSQP weight optimization sums to 1.0."""
    X_parts = pd.DataFrame({
        "reliability": [80.0, 20.0, 90.0, 10.0, 70.0, 15.0],
        "leadtime": [75.0, 15.0, 85.0, 20.0, 65.0, 25.0],
        "inventory": [30.0, 10.0, 70.0, 15.0, 50.0, 10.0],
    })
    y = pd.Series([1, 0, 1, 0, 1, 0])
    baseline_weights = {"reliability": 0.40, "leadtime": 0.40, "inventory": 0.20}
    res = fit_optimal_score_weights(X_parts, y, baseline_weights)

    assert "learned_weights" in res
    assert abs(sum(res["learned_weights"].values()) - 1.0) < 1e-2
    for _k, w in res["learned_weights"].items():
        assert w >= 0.0


def test_cost_based_threshold_evaluation():
    """Verify expected cost minimization under asymmetric false-alert vs missed-stockout penalties."""
    y_true = np.array([1, 1, 0, 0, 1, 0, 0, 0, 1, 0])
    y_prob = np.array([0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1, 0.05])

    # If missed stockout cost is high ($10,000) and false alert is low ($200),
    # optimal threshold should be low to maximize recall.
    opt_low = tune_cost_based_threshold(
        y_true, y_prob, cost_missed_stockout=10000.0, cost_false_alert=200.0
    )
    assert opt_low.optimal_threshold <= 0.60
    assert opt_low.recall >= 0.75

    # If false alert cost is high ($10,000) and missed stockout is low ($200),
    # optimal threshold should be high to avoid false alerts.
    opt_high = tune_cost_based_threshold(
        y_true, y_prob, cost_missed_stockout=200.0, cost_false_alert=10000.0
    )
    assert opt_high.optimal_threshold >= 0.70
