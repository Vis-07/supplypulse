import pandas as pd
import pytest

from scripts.check_live_drift import summarize
from supplypulse.models.monitoring import MONITORED_FEATURES


def history():
    dates = pd.date_range("2026-10-27", periods=60)
    base = pd.DataFrame(dict(date=dates, component_id="C1", warehouse_id="W1"))
    for k in MONITORED_FEATURES + ["on_hand", "avg_daily_usage", "on_order", "safety_stock", "demand_qty"]:
        base[k] = list(range(1, 31)) * 2
    return base


def test_new_location_does_not_change_continuous_cohort():
    base = history()
    extra = base.tail(30).assign(warehouse_id="W2", cover_days=100, on_hand=0)
    result = summarize(pd.concat([base, extra]), base.date.max())
    assert result["all"]["rows"] == [30, 60]
    assert result["all"]["metrics"]["cover_days"]["psi"] > 0.25
    assert result["all"]["below_safety"] == [0, 30]
    assert result["continuous"]["metrics"]["cover_days"]["psi"] == 0
    assert result["continuous"]["empty"] == [0, 0]


def test_disjoint_cohorts_do_not_imply_stability():
    base = history()
    base.loc[30:, "warehouse_id"] = "W2"
    result = summarize(base, base.date.max())
    assert result["continuous"]["points"] == 0
    assert result["continuous"]["metrics"]["cover_days"]["psi"] is None


def test_reject_incomplete_or_duplicate_data():
    base = history()
    with pytest.raises(ValueError, match="Duplicate"):
        summarize(pd.concat([base, base.tail(1)]), base.date.max())
    with pytest.raises(ValueError, match="60 consecutive"):
        summarize(base.tail(59), base.date.max())
    base.loc[4, "sm_late_pct_30d"] = float("nan")
    with pytest.raises(ValueError, match="sm_late_pct_30d"):
        summarize(base, base.date.max())
