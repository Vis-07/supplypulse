"""Unit tests for historical disruption backtests on PortWatch and NY Fed GSCPI."""
from __future__ import annotations

from datetime import date

import pytest

from supplypulse.ingestion.common import find_file
from supplypulse.risk.backtest import (
    BacktestEventResult,
    _load_real_gscpi,
    run_all_backtests,
    run_covid_congestion_backtest,
    run_red_sea_backtest,
)


def _require_raw(subdir: str, pattern: str) -> None:
    try:
        find_file(subdir, pattern)
    except FileNotFoundError:
        pytest.skip(f"raw dataset missing under data/raw/{subdir}/ ({pattern})")


def test_load_real_gscpi():
    """GSCPI parser loads real NY Fed index spreadsheet without errors."""
    _require_raw("gscpi", "*.xls*")
    df = _load_real_gscpi()
    assert not df.empty
    assert "date" in df.columns
    assert "value" in df.columns
    assert len(df) > 100


def test_run_red_sea_backtest_on_real_portwatch():
    """Red Sea backtest detects real Houthi maritime disruption on PortWatch Bab el-Mandeb data."""
    _require_raw("portwatch", "Daily_Chokepoints_Data.csv")
    res = run_red_sea_backtest()
    assert isinstance(res, BacktestEventResult)
    assert res.chokepoint_or_port == "Bab el-Mandeb Strait"
    assert res.detected_disruption_signal is True

    # Signal & alert dates must fall in December 2023
    assert res.first_signal_date.year == 2023
    assert res.first_signal_date.month == 12
    assert res.first_alert_date.year == 2023
    assert res.first_alert_date.month == 12
    assert res.first_signal_date <= res.first_alert_date

    # Verified drop on real PortWatch data
    assert res.peak_traffic_drop_pct <= -50.0
    assert res.baseline_volume > 10.0
    assert len(res.timeline) >= 4
    assert res.quiet_period_false_alarm_rate_pct < 5.0
    assert res.quiet_period_days_evaluated > 1000
    assert "limitation_note" in res.__dict__
    assert len(res.limitation_note) > 10


def test_run_covid_congestion_backtest_on_real_portwatch():
    """Covid congestion backtest captures LA-LB port throughput drop and high GSCPI index."""
    _require_raw("portwatch", "Daily_Ports_Data.csv")
    _require_raw("gscpi", "*.xls*")
    res = run_covid_congestion_backtest()
    assert isinstance(res, BacktestEventResult)
    assert "Los Angeles-Long Beach" in res.chokepoint_or_port
    assert res.detected_disruption_signal is True

    # Alert date in late 2020
    assert res.first_alert_date >= date(2020, 11, 1)

    # Historical GSCPI peak during 2020-2021 was > 4 standard deviations
    assert res.gscpi_peak_value >= 4.0
    assert res.peak_traffic_drop_pct <= -20.0
    assert res.quiet_period_false_alarm_rate_pct < 10.0
    assert res.quiet_period_days_evaluated > 200


def test_run_all_backtests_dict_structure():
    """run_all_backtests formats both events into dictionary suitable for reporting."""
    _require_raw("portwatch", "Daily_Chokepoints_Data.csv")
    _require_raw("portwatch", "Daily_Ports_Data.csv")
    all_res = run_all_backtests()
    assert "red_sea_2023_2024" in all_res
    assert "covid_congestion_2020_2021" in all_res

    rs = all_res["red_sea_2023_2024"]
    assert rs["chokepoint_or_port"] == "Bab el-Mandeb Strait"
    assert rs["peak_traffic_drop_pct"] <= -50.0

    cv = all_res["covid_congestion_2020_2021"]
    assert cv["gscpi_peak_value"] >= 4.0

