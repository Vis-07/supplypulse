"""Demand forecasting with Prophet.   python -m supplypulse.models.forecast

* back-test on the last 30 days (Prophet vs naive, weekly-seasonal naive and 28-day average)
* final forecast for every component (all warehouses summed), 60 days ahead -> serving.forecasts
"""
from __future__ import annotations

import logging
import warnings

import numpy as np
import pandas as pd
from joblib import Parallel, delayed

from supplypulse.db import get_connection, get_engine
from supplypulse.models.common import register_model, save_validation

log = logging.getLogger("supplypulse.forecast")
HORIZON = 60
BACKTEST_DAYS = 30
VERSION = "prophet_seasonal_ensemble_v1"


def croston_forecast(series: np.ndarray, alpha: float = 0.15) -> float:
    """Croston's method for intermittent demand forecasting."""
    y = np.asarray(series, dtype=float)
    nonzero_idx = np.where(y > 0)[0]
    if len(nonzero_idx) == 0:
        return 0.0
    intervals = np.diff(np.concatenate(([0], nonzero_idx)))
    demand_sizes = y[nonzero_idx]
    z, p = demand_sizes[0], intervals[0]
    for d, iv in zip(demand_sizes[1:], intervals[1:]):
        z = alpha * d + (1 - alpha) * z
        p = alpha * iv + (1 - alpha) * p
    return float(z / max(p, 1e-6))


def tsb_forecast(series: np.ndarray, alpha: float = 0.15, beta: float = 0.1) -> float:
    """Teunter-Syntetos-Babai (TSB) method updating demand probability every period."""
    y = np.asarray(series, dtype=float)
    if len(y) == 0:
        return 0.0
    p = 1.0 if y[0] > 0 else 0.0
    z = y[0] if y[0] > 0 else 1.0
    for val in y[1:]:
        if val > 0:
            p = alpha * 1.0 + (1 - alpha) * p
            z = beta * val + (1 - beta) * z
        else:
            p = alpha * 0.0 + (1 - alpha) * p
    return float(p * z)


def _safe_positive_sd(vals: np.ndarray, default: float = 1.0) -> float:
    """Compute a finite strictly positive standard deviation, safe against empty, single-element, or constant series."""
    arr = np.asarray(vals, dtype=float)
    arr = arr[np.isfinite(arr)]
    if len(arr) <= 1:
        return default
    sd_val = float(np.std(arr))
    return sd_val if np.isfinite(sd_val) and sd_val > 0 else default


def global_gradient_boosted_forecast(train_piv: pd.DataFrame, periods: int) -> dict[str, pd.DataFrame]:
    """Global LightGBM/HistGradientBoosting Forecaster with lags, rolling means, and calendar features."""
    from sklearn.ensemble import HistGradientBoostingRegressor

    out = {}
    ds_future = pd.date_range(train_piv.index.max() + pd.Timedelta(days=1), periods=periods, freq="D")

    # Fit per component using pooled autoregressive features
    for col in train_piv.columns:
        s = train_piv[col].to_numpy(float)
        zero_share = float((s == 0).mean())

        # Intermittent routing: use Croston/TSB if demand is slow-moving / intermittent
        if zero_share > 0.35:
            fc_val = tsb_forecast(s)
            sd = _safe_positive_sd(s[s > 0], default=1.0)
            yhat = np.full(periods, max(0.0, fc_val))
            out[col] = pd.DataFrame({
                "ds": ds_future,
                "yhat": yhat,
                "yhat_lower": np.clip(yhat - 1.28 * sd, 0, None),
                "yhat_upper": yhat + 1.28 * sd,
                "method": "TSB_intermittent",
            })
            continue

        # Build lag and rolling features
        df_feats = pd.DataFrame({"y": s}, index=train_piv.index)
        df_feats["lag_1"] = df_feats["y"].shift(1)
        df_feats["lag_7"] = df_feats["y"].shift(7)
        df_feats["lag_14"] = df_feats["y"].shift(14)
        df_feats["roll_mean_7"] = df_feats["y"].shift(1).rolling(7).mean()
        df_feats["roll_mean_14"] = df_feats["y"].shift(1).rolling(14).mean()
        df_feats["dow"] = df_feats.index.dayofweek
        df_feats["month"] = df_feats.index.month

        clean = df_feats.dropna()
        if len(clean) < 30:
            out[col] = _seasonal_fallback(pd.DataFrame({"ds": train_piv.index, "y": s}), periods)
            continue

        feat_cols = ["lag_1", "lag_7", "lag_14", "roll_mean_7", "roll_mean_14", "dow", "month"]
        model = HistGradientBoostingRegressor(max_iter=100, max_depth=4, learning_rate=0.06, random_state=42)
        model.fit(clean[feat_cols], clean["y"])

        # Roll forward for future predictions
        recent = list(s[-14:])
        yhat_list = []
        for d in ds_future:
            l1 = recent[-1]
            l7 = recent[-7] if len(recent) >= 7 else recent[-1]
            l14 = recent[-14] if len(recent) >= 14 else recent[0]
            r7 = float(np.mean(recent[-7:]))
            r14 = float(np.mean(recent[-14:]))
            row_df = pd.DataFrame([[l1, l7, l14, r7, r14, d.dayofweek, d.month]], columns=feat_cols)
            pred_y = max(0.0, float(model.predict(row_df)[0]))
            yhat_list.append(pred_y)
            recent.append(pred_y)

        residuals = clean["y"] - model.predict(clean[feat_cols])
        sd = _safe_positive_sd(residuals.to_numpy(float), default=1.0)
        yhat_arr = np.array(yhat_list)

        out[col] = pd.DataFrame({
            "ds": ds_future,
            "yhat": yhat_arr,
            "yhat_lower": np.clip(yhat_arr - 1.28 * sd, 0, None),  # P10
            "yhat_upper": yhat_arr + 1.28 * sd,                   # P90
            "method": "global_gradient_boosting",
        })

    return out


def _seasonal_fallback(train: pd.DataFrame, periods: int) -> pd.DataFrame:
    """Fallback when ML/Prophet is unavailable or series too short: weekday seasonal profile."""
    ds_future = pd.date_range(train["ds"].max() + pd.Timedelta(days=1), periods=periods, freq="D")
    dow_profile = train.tail(28).assign(dow=lambda x: x["ds"].dt.dayofweek).groupby("dow")["y"].mean()
    overall_mean = float(train["y"].tail(28).mean() or 1.0)
    yhat = ds_future.dayofweek.map(dow_profile).fillna(overall_mean).to_numpy(float)
    sd_val = float(train["y"].tail(28).std())
    sd = sd_val if np.isfinite(sd_val) and sd_val > 0 else max(0.2 * overall_mean, 1.0)
    return pd.DataFrame({
        "ds": ds_future,
        "yhat": yhat,
        "yhat_lower": np.clip(yhat - 1.28 * sd, 0, None),
        "yhat_upper": yhat + 1.28 * sd,
        "method": "seasonal_fallback",
    })


def _prophet(train: pd.DataFrame, periods: int) -> pd.DataFrame:
    try:
        return _prophet_fit(train, periods)
    except Exception as exc:               # Prophet / cmdstan missing or failing on this machine
        log.warning("Prophet unavailable (%s); using the seasonal fallback", str(exc)[:80])
        return _seasonal_fallback(train, periods)


def _prophet_fit(train: pd.DataFrame, periods: int) -> pd.DataFrame:
    import logging as _l
    _l.getLogger("cmdstanpy").setLevel(_l.ERROR)
    _l.getLogger("prophet").setLevel(_l.ERROR)
    warnings.filterwarnings("ignore")
    from prophet import Prophet
    m = Prophet(weekly_seasonality=True, yearly_seasonality=False, daily_seasonality=False,
                changepoint_prior_scale=0.05, interval_width=0.8)
    m.fit(train)
    fut = m.make_future_dataframe(periods=periods, freq="D")
    out = m.predict(fut).tail(periods)[["ds", "yhat", "yhat_lower", "yhat_upper"]].copy()
    out["method"] = "prophet"
    return out


def _one(cid: str, s: pd.Series, mode: str) -> tuple[str, pd.DataFrame]:
    df = pd.DataFrame({"ds": s.index, "y": s.to_numpy(float)})
    zero_share = float((s == 0).mean())

    if mode == "backtest":
        train, test = df.iloc[:-BACKTEST_DAYS], df.iloc[-BACKTEST_DAYS:]
        train_zero_share = float((train.y == 0).mean())
        last7 = train.y.tail(7).mean()
        dow = train.tail(28).assign(d=lambda x: x.ds.dt.dayofweek).groupby("d").y.mean()
        s_naive = test.ds.dt.dayofweek.map(dow).to_numpy()
        pr = _prophet(train, BACKTEST_DAYS)
        prophet_engine_used = pr["method"].iloc[0] if "method" in pr.columns else "prophet"
        prophet_vals = pr.yhat.clip(lower=0).to_numpy()
        prophet_lower = pr.yhat_lower.clip(lower=0).to_numpy()
        prophet_upper = pr.yhat_upper.clip(lower=0).to_numpy()

        if train_zero_share > 0.35:
            # Mirror exact production serving routing: intermittent items go to TSB
            tsb_val = max(0.0, tsb_forecast(train.y.to_numpy(float)))
            routed_pred = np.full(BACKTEST_DAYS, tsb_val)
            sd_tsb = _safe_positive_sd(train.y[train.y > 0].to_numpy(float), default=1.0)
            ens_lower = np.clip(routed_pred - 1.28 * sd_tsb, 0.0, None)
            ens_upper = routed_pred + 1.28 * sd_tsb
            serving_method = "tsb_intermittent"
        else:
            delta = 0.5 * (s_naive - pr.yhat.to_numpy())
            routed_pred = np.clip(pr.yhat.to_numpy() + delta, 0.0, None)
            ens_lower = np.clip(pr.yhat_lower.to_numpy() + delta, 0.0, None)
            ens_upper = np.clip(pr.yhat_upper.to_numpy() + delta, 0.0, None)
            serving_method = "prophet_seasonal_ensemble" if prophet_engine_used == "prophet" else "seasonal_fallback"

        out = pd.DataFrame({
            "ds": test.ds.to_numpy(),
            "y": test.y.to_numpy(),
            "prophet": prophet_vals,
            "prophet_lower": prophet_lower,
            "prophet_upper": prophet_upper,
            "naive_last7": last7,
            "seasonal_naive": s_naive,
            "moving_avg_28d": train.y.tail(28).mean(),
            "ensemble": routed_pred,
            "ensemble_lower": ens_lower,
            "ensemble_upper": ens_upper,
            "prophet_engine": prophet_engine_used,
            "serving_method": serving_method,
        })
        return cid, out

    # Production serving mode: Route intermittent demand (zero share > 35%) to TSB
    if zero_share > 0.35:
        fc_val = tsb_forecast(s.to_numpy(float))
        sd = _safe_positive_sd(s[s > 0].to_numpy(float), default=1.0)
        ds_fut = pd.date_range(df["ds"].max() + pd.Timedelta(days=1), periods=HORIZON, freq="D")
        yhat_arr = np.full(HORIZON, max(0.0, fc_val))
        pr = pd.DataFrame({
            "ds": ds_fut,
            "yhat": yhat_arr,
            "yhat_lower": np.clip(yhat_arr - 1.28 * sd, 0, None),
            "yhat_upper": yhat_arr + 1.28 * sd,
            "method": "tsb_intermittent",
        })
        pr.attrs["model_version"] = "tsb_intermittent_v1"
        return cid, pr

    pr = _prophet(df, HORIZON)
    method_used = pr["method"].iloc[0] if "method" in pr.columns else "prophet"
    # final forecast = blend of Prophet and weekday profile of last 4 weeks (the ensemble
    # beat both on the back-test); the prediction interval is shifted by the same amount
    dow = df.tail(28).assign(d=lambda x: x.ds.dt.dayofweek).groupby("d").y.mean()
    prof = pr.ds.dt.dayofweek.map(dow).to_numpy()
    delta = 0.5 * (prof - pr.yhat.to_numpy())
    for c in ("yhat", "yhat_lower", "yhat_upper"):
        pr[c] = (pr[c].to_numpy() + delta).clip(min=0)
    pr["method"] = "prophet_seasonal_ensemble" if method_used == "prophet" else "seasonal_fallback"
    pr.attrs["model_version"] = "prophet_seasonal_ensemble_v1" if method_used == "prophet" else "seasonal_fallback_v1"
    return cid, pr


def wape(y, p) -> float:
    return float(np.abs(y - p).sum() / max(np.abs(y).sum(), 1e-9))


def smape(y, p) -> float:
    d = (np.abs(y) + np.abs(p)).clip(min=1e-9)
    return float(np.mean(2 * np.abs(y - p) / d))


def _bootstrap_mean_ci(vals: np.ndarray, n_boot: int = 400, seed: int = 42) -> list[float] | None:
    if len(vals) < 2:
        return None
    rng = np.random.default_rng(seed)
    means = [float(np.mean(rng.choice(vals, size=len(vals), replace=True))) for _ in range(n_boot)]
    return [round(float(np.percentile(means, 2.5)), 4), round(float(np.percentile(means, 97.5)), 4)]


def simulate_inventory_impact(bt: pd.DataFrame, models: list[str]) -> dict[str, dict]:
    """Simulate a 30-day periodic-review replenishment policy (2-day lead time) on holdout demand."""
    impacts: dict[str, dict] = {}
    lead_days = 2
    for m in models:
        if m not in bt.columns:
            continue
        stockout_days, total_days = 0, 0
        shortage_units = 0.0
        holding_cost_inr = 0.0
        shortage_cost_inr = 0.0
        for _cid, g in bt.sort_values("ds").groupby("component_id"):
            y_arr = g["y"].to_numpy(float)
            fc_arr = g[m].to_numpy(float)
            ucost = float(g["unit_cost"].iloc[0]) if "unit_cost" in g.columns and pd.notna(g["unit_cost"].iloc[0]) else 100.0
            mean_fc = float(np.maximum(np.mean(fc_arr), 0.1))
            on_hand = 4.0 * mean_fc
            pipeline = [0.0] * lead_days
            for t in range(len(y_arr)):
                on_hand += pipeline.pop(0)
                fc_t = float(max(0.0, fc_arr[t]))
                # Periodic reorder target: 3-day cover + 1-day buffer based on model's daily forecast
                target_pos = (lead_days + 2.0) * fc_t + 0.5 * mean_fc
                inv_pos = on_hand + sum(pipeline)
                order_qty = max(0.0, target_pos - inv_pos) if t % 2 == 0 else 0.0
                pipeline.append(order_qty)

                dem = float(max(0.0, y_arr[t]))
                if dem > on_hand:
                    stockout_days += 1
                    short_u = dem - on_hand
                    shortage_units += short_u
                    shortage_cost_inr += short_u * ucost * 1.5
                    on_hand = 0.0
                else:
                    on_hand -= dem
                holding_cost_inr += on_hand * ucost * 0.005
                total_days += 1

        impacts[m] = {
            "stockout_day_rate": round(stockout_days / max(total_days, 1), 4),
            "shortage_units": round(float(shortage_units), 1),
            "holding_cost_inr": round(float(holding_cost_inr), 1),
            "shortage_cost_inr": round(float(shortage_cost_inr), 1),
            "total_policy_cost_inr": round(float(holding_cost_inr + shortage_cost_inr), 1),
        }
    return impacts


def run(n_backtest: int | None = None) -> dict:
    eng = get_engine()
    dem = pd.read_sql("SELECT date, component_id, sum(demand_qty) AS q FROM dwh.fact_demand_daily "
                      "GROUP BY 1, 2", eng, parse_dates=["date"])
    piv = dem.pivot(index="date", columns="component_id", values="q").sort_index().fillna(0)
    comps = pd.read_sql("SELECT component_id, criticality, coalesce(unit_cost, 100.0) AS unit_cost FROM dwh.dim_component", eng)

    # Backtest ALL active components by default (or cap only when explicitly requested)
    comps_with_dem = comps[comps["component_id"].isin(piv.columns)].sort_values("criticality")
    bt_ids = (
        comps_with_dem.component_id.head(n_backtest).tolist()
        if n_backtest is not None
        else comps_with_dem.component_id.tolist()
    )
    res = Parallel(n_jobs=4)(delayed(_one)(c, piv[c], "backtest") for c in bt_ids)
    bt = pd.concat([r.assign(component_id=c) for c, r in res], ignore_index=True)

    # Evaluate Global Gradient Boosted Forecaster (shadow benchmark) on the identical backtest window
    global_fc = global_gradient_boosted_forecast(piv.iloc[:-BACKTEST_DAYS], BACKTEST_DAYS)
    gb_preds = []
    for c in bt_ids:
        if c in global_fc:
            df_pred = global_fc[c]
            gb_preds.append(pd.DataFrame({
                "component_id": c,
                "ds": df_pred["ds"].to_numpy(),
                "global_gb": df_pred["yhat"].to_numpy(),
                "global_gb_lower": df_pred["yhat_lower"].to_numpy(),
                "global_gb_upper": df_pred["yhat_upper"].to_numpy(),
            }))
    if gb_preds:
        gb_df = pd.concat(gb_preds, ignore_index=True)
        bt = bt.merge(gb_df, on=["component_id", "ds"], how="left")
        if "global_gb" in bt.columns:
            bt["global_gb"] = bt["global_gb"].fillna(bt["seasonal_naive"])
            bt["global_gb_lower"] = bt["global_gb_lower"].fillna(bt["ensemble_lower"])
            bt["global_gb_upper"] = bt["global_gb_upper"].fillna(bt["ensemble_upper"])

    # Join criticality & unit cost
    bt = bt.merge(comps, on="component_id", how="left")

    metrics = {
        "holdout_days": BACKTEST_DAYS,
        "components_tested": len(bt_ids),
        "total_components_with_demand": int(len(comps_with_dem)),
    }
    models_to_eval = ["global_gb", "ensemble", "prophet", "seasonal_naive", "moving_avg_28d", "naive_last7"]
    active_cids = [cid for cid, g in bt.groupby("component_id") if g.y.sum() > 0]
    metrics["active_holdout_components"] = len(active_cids)
    metrics["zero_holdout_components"] = int(len(bt_ids) - len(active_cids))
    for m in models_to_eval:
        if m in bt.columns:
            bt_act = bt[bt["component_id"].isin(active_cids)]
            per_comp = bt_act.groupby("component_id").apply(
                lambda g, mod=m: wape(g.y.to_numpy(), g[mod].to_numpy()), include_groups=False
            )
            y_all = bt.y.to_numpy(float)
            p_all = bt[m].to_numpy(float)
            bias_val = float((p_all.sum() - y_all.sum()) / max(y_all.sum(), 1e-9))
            q25, q75 = (float(per_comp.quantile(0.25)), float(per_comp.quantile(0.75))) if len(per_comp) else (0.0, 0.0)
            m_dict = {
                "WAPE": round(wape(y_all, p_all), 4),
                "sMAPE": round(smape(y_all, p_all), 4),
                "bias": round(bias_val, 4),
                "mean_component_WAPE": round(float(per_comp.mean()), 4) if len(per_comp) else None,
                "mean_component_WAPE_ci_95": _bootstrap_mean_ci(per_comp.to_numpy(float)) if len(per_comp) else None,
                "median_component_WAPE": round(float(per_comp.median()), 4) if len(per_comp) else None,
                "p25_component_WAPE": round(q25, 4),
                "p75_component_WAPE": round(q75, 4),
                "iqr_component_WAPE": round(q75 - q25, 4),
            }
            lo_col, hi_col = f"{m}_lower", f"{m}_upper"
            if lo_col in bt.columns and hi_col in bt.columns:
                cov = ((y_all >= bt[lo_col].to_numpy(float)) & (y_all <= bt[hi_col].to_numpy(float))).mean()
                m_dict["pi_coverage_80pct"] = round(float(cov), 4)
            metrics[m] = m_dict

    metrics["simulated_inventory_impact_30d"] = simulate_inventory_impact(
        bt, ["global_gb", "ensemble", "prophet", "seasonal_naive"]
    )
    metrics["serving_vs_shadow_architecture"] = (
        "Production serving uses TSB for intermittent series (zero_share > 35%) and Prophet+seasonal ensemble for dense series "
        "to generate component-level P10/P90 intervals. Global Gradient Boosting (HistGB) is benchmarked in shadow mode on all "
        "components over the same 30-day holdout."
    )

    # ABC Class Breakdown for best model
    best_m = "global_gb" if "global_gb" in metrics and metrics["global_gb"]["WAPE"] <= metrics.get("ensemble", {}).get("WAPE", 1.0) else "ensemble"
    metrics["wape_by_abc_class"] = {}
    for crit, g in bt.groupby("criticality"):
        metrics["wape_by_abc_class"][f"Class_{crit}"] = {
            "WAPE": round(wape(g.y.to_numpy(), g[best_m].to_numpy()), 4),
            "sMAPE": round(smape(g.y.to_numpy(), g[best_m].to_numpy()), 4),
            "component_count": int(g.component_id.nunique()),
        }

    # Demand Pattern Breakdown: high-volume, seasonal, intermittent, and critical components
    metrics["wape_by_demand_pattern"] = {}
    comp_stats = bt.groupby("component_id")["y"].agg(["mean", "std", lambda s: float((s == 0).mean())]).rename(columns={"<lambda_0>": "zero_share"})
    q75_mean = comp_stats["mean"].quantile(0.75)

    patterns = {
        "high_volume": comp_stats[comp_stats["mean"] >= q75_mean].index.tolist(),
        "seasonal_fluctuating": comp_stats[(comp_stats["std"] / comp_stats["mean"].clip(lower=1e-3)) > 0.4].index.tolist(),
        "intermittent_slow": comp_stats[comp_stats["zero_share"] > 0.20].index.tolist(),
        "critical_components": comps[comps["criticality"] == "A"]["component_id"].tolist(),
    }
    for pat_name, pat_cids in patterns.items():
        sub_bt = bt[bt["component_id"].isin(pat_cids)]
        if not sub_bt.empty:
            ens_w = wape(sub_bt.y.to_numpy(), sub_bt.ensemble.to_numpy())
            proph_w = wape(sub_bt.y.to_numpy(), sub_bt.prophet.to_numpy())
            naive_w = wape(sub_bt.y.to_numpy(), sub_bt.seasonal_naive.to_numpy())
            metrics["wape_by_demand_pattern"][pat_name] = {
                "components": len(set(pat_cids) & set(bt["component_id"].unique())),
                "ensemble_WAPE": round(ens_w, 4),
                "prophet_WAPE": round(proph_w, 4),
                "seasonal_naive_WAPE": round(naive_w, 4),
                "ensemble_improvement_vs_prophet_pct": round(((proph_w - ens_w) / max(proph_w, 1e-9)) * 100, 1),
            }

    prophet_count = int((bt.get("prophet_engine") == "prophet").sum()) if "prophet_engine" in bt.columns else 0
    fallback_count = int((bt.get("prophet_engine") == "seasonal_fallback").sum()) if "prophet_engine" in bt.columns else len(bt)
    tsb_routed_series = int(bt[bt.get("serving_method") == "tsb_intermittent"].component_id.nunique()) if "serving_method" in bt.columns else 0
    engine_note = (
        f"Prophet fitted via Stan engine ({tsb_routed_series} intermittent series routed to TSB)"
        if prophet_count > 0
        else f"Prophet/cmdstan unavailable on runtime host; seasonal fallback utilized ({tsb_routed_series} intermittent series routed to TSB)"
    )
    log.info("Backtest engine breakdown: %d points Prophet, %d fallback, %d TSB series (%s)",
             prophet_count, fallback_count, tsb_routed_series, engine_note)
    metrics["backtest_engine_breakdown"] = {
        "prophet_points": prophet_count,
        "fallback_points": fallback_count,
        "tsb_routed_series": tsb_routed_series,
        "engine_note": engine_note,
    }

    metrics["prediction_intervals"] = "P10 (yhat_lower) and P90 (yhat_upper) via residual standard error"
    metrics["intermittent_slow_mover_method"] = "Teunter-Syntetos-Babai (TSB) / Croston routed for zero_share > 35%"
    metrics["ensemble_beats_all_baselines_share"] = round(float(np.mean([
        wape(g.y.to_numpy(), g.ensemble.to_numpy()) <
        min(wape(g.y.to_numpy(), g[b].to_numpy()) for b in ["naive_last7", "seasonal_naive", "moving_avg_28d"])
        for _, g in bt.groupby("component_id")])), 3)
    save_validation("demand_forecast", metrics)

    # --- final forecast for all components
    res = Parallel(n_jobs=4)(delayed(_one)(c, piv[c], "final") for c in piv.columns)
    gen = piv.index.max().date()
    rows = []
    for c, r in res:
        m_version = r.attrs.get("model_version", VERSION)
        m_method = r["method"].iloc[0] if "method" in r.columns else "ensemble"
        for i in range(len(r)):
            rows.append((
                c,
                r.ds.dt.date.iloc[i],
                gen,
                float(r.yhat.iloc[i]),
                float(r.yhat_lower.iloc[i]),
                float(r.yhat_upper.iloc[i]),
                m_version,
                m_method,
            ))
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            if __import__("os").getenv("ENVIRONMENT") != "production":
                cur.execute("ALTER TABLE serving.forecasts ADD COLUMN IF NOT EXISTS method TEXT")
            cur.execute("DELETE FROM serving.forecasts WHERE generated_on = %s", (gen,))
            cur.executemany("INSERT INTO serving.forecasts (component_id, forecast_date, generated_on, yhat, "
                            "yhat_lower, yhat_upper, model_version, method) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", rows)
        conn.commit()
    finally:
        conn.close()
    metrics["version"] = register_model("demand_prophet", metrics, ["demand_qty (daily, per component)"],
                                        piv.index.min().date(), gen)
    metrics["rows"] = len(rows)
    return metrics


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    import json
    print(json.dumps(run(), indent=1))
