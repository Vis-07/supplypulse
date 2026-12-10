"""Unit tests for intermittent demand forecasting (Croston, TSB), global forecaster, and WAPE."""
import numpy as np
import pandas as pd

from supplypulse.models.forecast import (
    croston_forecast,
    global_gradient_boosted_forecast,
    smape,
    tsb_forecast,
    wape,
)


def test_croston_forecast():
    demand = np.array([0, 10, 0, 0, 15, 0, 0, 0, 12, 0, 0, 14, 0])
    fc = croston_forecast(demand, alpha=0.1)
    assert fc > 0.0
    # Mean non-zero demand ~ 12.75, mean inter-arrival ~ 3.25 -> rate ~ 3.5 - 7.5
    assert 2.0 <= fc <= 10.0


def test_tsb_forecast():
    # Obsolescence pattern: demand occurring at first, then dying off
    demand = np.array([15, 0, 12, 0, 10, 0, 0, 0, 0, 0, 0, 0, 0])
    fc = tsb_forecast(demand, alpha=0.15, beta=0.15)
    # TSB decays under continuous zero streak
    assert 0.0 <= fc < 5.0


def test_global_gradient_boosted_forecast():
    dates = pd.date_range("2026-01-01", periods=60, freq="D")
    df_piv = pd.DataFrame({
        "C001": np.sin(np.linspace(0, 10, 60)) * 10 + 20,
        "C002": [0, 5, 0, 0, 8, 0, 0, 0] * 7 + [0, 5, 0, 0],
    }, index=dates)

    fc_dict = global_gradient_boosted_forecast(df_piv, periods=14)
    assert "C001" in fc_dict
    assert "C002" in fc_dict
    res_c1 = fc_dict["C001"]
    assert len(res_c1) == 14
    assert "yhat" in res_c1.columns
    assert "yhat_lower" in res_c1.columns
    assert "yhat_upper" in res_c1.columns
    # Interval bounds check
    assert (res_c1["yhat_lower"] <= res_c1["yhat"]).all()
    assert (res_c1["yhat"] <= res_c1["yhat_upper"]).all()


def test_wape_and_smape():
    actual = np.array([100.0, 95.0, 10.0, 12.0, 1.0, 2.0])
    pred = np.array([90.0, 100.0, 12.0, 10.0, 1.5, 1.0])

    val_wape = wape(actual, pred)
    val_smape = smape(actual, pred)

    assert 0.0 <= val_wape <= 1.0
    assert 0.0 <= val_smape <= 1.0
