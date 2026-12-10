import json

import numpy as np
import pandas as pd
import pytest
from plotly.utils import PlotlyJSONEncoder

from supplypulse.dashboard.monitoring_view import fig_backtest_timeline, fig_psi_drift, monitoring_summary
from supplypulse.models.monitoring import calculate_psi, calibration_metrics


@pytest.mark.parametrize("status,expected", [
    ("unavailable", "Drift measurement unavailable"), ("error", "Monitoring failed"),
])
def test_missing_monitoring_cannot_indicate_stability(status, expected):
    report = {"status": status, "retrain_recommended": False}
    display = json.dumps(monitoring_summary(report), cls=PlotlyJSONEncoder)
    assert expected in display and "Measured features stable" not in display


def test_calibration_and_partial_feature_measurements_render_together():
    measurements = pd.DataFrame({"probability": [0.2, 0.8] * 30, "y_stockout_14d": [0, 1] * 30})
    report = {"status": "measured", "as_of_date": "2026-10-31", "calibration": calibration_metrics(measurements),
              "feature_drifts": {"cover_days": {"psi": .02}, "absent": {"psi": None}, "invalid": {"psi": np.inf}}}
    output = json.dumps(monitoring_summary(report), cls=PlotlyJSONEncoder)
    for text in ["0.0400", "0.2000", "60", "2026-10-31", "Partial drift measurements", "absent", "invalid"]:
        assert text in output
    assert list(fig_psi_drift(report).data[0].x) == [.02]
    assert calculate_psi(np.array([np.nan, np.inf]), np.array([1.0])) is None
    assert calibration_metrics(measurements.iloc[:3])["status"] == "insufficient_matured_outcomes"


def test_replay_uses_observed_traffic_and_thresholds():
    event = {"period_end": "2024-02-28", "first_signal_date": "2023-12-20",
             "timeline": [{"date": "2023-12-25", "pct_vs_baseline": -35}]}
    result = fig_backtest_timeline({"red_sea_2023_2024": event}).to_plotly_json()
    assert list(result["data"][0]["y"]) == [-35]
    assert result["layout"]["shapes"][0]["x0"] == event["first_signal_date"]
    assert event["period_end"] not in str(result)


def test_replay_uses_saved_points_when_raw_files_are_absent(monkeypatch):
    from supplypulse.api import main
    from supplypulse.risk import backtest

    def missing():
        raise FileNotFoundError("PortWatch input missing")

    metrics = {"red_sea_2023_2024": {"timeline": [{"date": "2024-01-17", "pct_vs_baseline": -42.0}]}}
    frame = pd.DataFrame([{"created_at": pd.Timestamp("2026-11-10"), "metrics": metrics}])
    monkeypatch.setattr(backtest, "run_all_backtests", missing)
    monkeypatch.setattr(main, "q", lambda *args, **kwargs: frame)
    monkeypatch.setattr(main, "_cache_get_or_set", lambda key, ttl, load: load())
    result = main.real_event_backtest()
    assert result["source"] == "saved_validation" and result["recorded_at"].startswith("2026-11-10")
    assert list(fig_backtest_timeline(result).data[0].y) == [-42.0]
    monkeypatch.setattr(main, "q", lambda *args, **kwargs: frame.iloc[:0])
    assert main.real_event_backtest()["status"] == "unavailable"
