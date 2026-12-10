"""Transparent risk-score formulas (rule part) shared by training, scoring, alerts and the API."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from supplypulse import config as C


def clip01(x):
    return np.clip(x, 0.0, 1.0)


def level_of(score) -> pd.Series | str:
    lo, mid, hi = C.RISK_BANDS
    s = pd.Series(score) if not np.isscalar(score) else pd.Series([score])
    out = np.select([s < lo, s < mid, s < hi], ["low", "medium", "high"], default="critical")
    return out[0] if np.isscalar(score) else pd.Series(out, index=s.index)


# ------------------------------ stockpoint (component at a warehouse) ---------------------- #
def stockpoint_parts(df: pd.DataFrame) -> pd.DataFrame:
    s_inv = clip01((1.3 - df.inv_vs_safety) / 1.3)
    s_cov = clip01(1 - df.cover_after_inbound / df.lead_time_planned.clip(lower=1))
    s_over = clip01(df.max_overdue / 14.0)
    s_sup = clip01(0.5 * clip01(df.sm_lt_pct_change.fillna(0) / 60.0) +
                   0.5 * clip01(df.sm_late_pct_30d.fillna(0) / 80.0))
    return pd.DataFrame({"inventory": s_inv, "cover": s_cov, "overdue": s_over, "supplier": s_sup})


def stockpoint_rule_score(df: pd.DataFrame) -> pd.Series:
    parts = stockpoint_parts(df)
    w = C.STOCKPOINT_RULE_WEIGHTS
    return 100 * sum(w[k] * parts[k] for k in w)


def stockpoint_score(p_stockout, rule) -> pd.Series:
    ml = clip01(np.asarray(p_stockout) / C.STOCKPOINT_P_REF)
    idx = rule.index if isinstance(rule, (pd.Series, pd.DataFrame)) else None
    return pd.Series(100 * clip01(C.STOCKPOINT_ML_WEIGHT * ml + (1 - C.STOCKPOINT_ML_WEIGHT) * np.asarray(rule) / 100),
                     index=idx)


# ------------------------------------- supplier -------------------------------------------- #
def supplier_subscores(su: pd.DataFrame, inventory_exposure: pd.Series | None = None) -> pd.DataFrame:
    sub = pd.DataFrame(index=su.index)
    sub["reliability"] = 100 * clip01(0.6 * clip01(su.late_pct_30d / 70.0) + 0.4 * clip01((100 - su.fill_rate_30d) / 15.0))
    sub["leadtime"] = 100 * clip01(0.45 * clip01(su.lt_pct_change / 50.0) + 0.35 * clip01(su.delay_mean_14d / 10.0)
                                   + 0.20 * clip01(su.lt_slope_30d / 0.5))
    sub["inventory"] = 0.0 if inventory_exposure is None else inventory_exposure.fillna(0.0).to_numpy()
    sub["financial"] = 100 - su.financial_health.fillna(70.0)
    sub["weather"] = 100 * clip01(su.wx_severe_7d / 3.0)
    sub["country"] = 100 * clip01((4.4 - su.country_lpi) / 2.2)
    sub["event"] = 100 * clip01(su.event_sev_14d / 12.0)
    sub["port"] = 100 * clip01(-np.minimum(su.origin_port_pct, su.route_choke_min_pct) / 40.0)
    sub["dependency"] = 100 * su.single_source_share
    return sub


def get_supplier_rule_weights() -> dict[str, float]:
    from supplypulse.models.bundles import active_directory
    from supplypulse.models.common import MODEL_DIR
    p = active_directory(MODEL_DIR) / "learned_supplier_weights.json"
    if p.exists():
        try:
            with open(p) as f:
                return json.load(f)
        except Exception:
            pass
    return C.SUPPLIER_WEIGHTS


def supplier_rule_score(sub: pd.DataFrame, weights: dict[str, float] | None = None) -> pd.Series:
    w = weights or get_supplier_rule_weights()
    return sum(w.get(k, 0.0) * sub[k] for k in w if k in sub.columns)


def supplier_score(p_delay, rule) -> pd.Series:
    ml = clip01(np.asarray(p_delay) / C.SUPPLIER_P_REF)
    idx = rule.index if isinstance(rule, (pd.Series, pd.DataFrame)) else None
    return pd.Series(np.clip((1 - C.SUPPLIER_ML_WEIGHT) * np.asarray(rule) + C.SUPPLIER_ML_WEIGHT * 100 * ml, 0, 100),
                     index=idx)


def fit_optimal_score_weights(
    X_parts: pd.DataFrame,
    y: pd.Series | np.ndarray,
    baseline_weights: dict[str, float],
) -> dict:
    """Fit rule weights via constrained optimization (SLSQP: non-negative, sum=1) on the validation period."""
    from scipy.optimize import minimize
    from sklearn.metrics import log_loss, roc_auc_score

    cols = list(baseline_weights.keys())
    valid_cols = [c for c in cols if c in X_parts.columns]
    X = X_parts[valid_cols].fillna(0.0).to_numpy()
    y_arr = np.asarray(y, dtype=float)

    # Initial weights
    w0 = np.array([baseline_weights[c] for c in valid_cols])
    w0 = w0 / w0.sum()

    def loss(w):
        score = X @ w
        p = 1 / (1 + np.exp(-(score - 50) / 10))
        p = np.clip(p, 1e-5, 1 - 1e-5)
        return log_loss(y_arr, p)

    cons = ({'type': 'eq', 'fun': lambda w: np.sum(w) - 1.0})
    bounds = [(0.0, 1.0) for _ in range(len(valid_cols))]

    res = minimize(loss, w0, method='SLSQP', bounds=bounds, constraints=cons)
    w_opt = {c: round(float(w), 3) for c, w in zip(valid_cols, res.x)}

    base_score = X @ w0
    opt_score = X @ res.x

    return {
        "baseline_weights": {c: round(baseline_weights[c], 3) for c in valid_cols},
        "learned_weights": w_opt,
        "baseline_auc": round(float(roc_auc_score(y_arr, base_score)), 4),
        "learned_auc": round(float(roc_auc_score(y_arr, opt_score)), 4),
        "auc_lift": round(float(roc_auc_score(y_arr, opt_score) - roc_auc_score(y_arr, base_score)), 4),
    }
