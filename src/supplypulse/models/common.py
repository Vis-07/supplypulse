"""Shared pieces for training and scoring: time splits, feature lists, metrics, registry."""
from __future__ import annotations

import json
import logging
import math
import os
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from supplypulse.db import get_connection
from supplypulse.ingestion.common import REPO_ROOT

log = logging.getLogger("supplypulse.models")
MODEL_DIR = Path(os.getenv("MODEL_OUTPUT_DIR", str(REPO_ROOT / "data" / "models")))
MODEL_DIR.mkdir(parents=True, exist_ok=True)

# day offsets from the first day of the data (540 days). 14-day purge gaps separate the sets
# because labels look 14 days ahead.
SPLIT_DAYS = {"train": (120, 330), "val": (345, 430), "test": (445, 525)}


def resolve_first_scored_day(span_days: int) -> int:
    """Return warmup day offset: 120d for standard 18-month runs, scaled down for short CI runs."""
    if span_days >= 450:
        return 120
    return max(20, min(60, int(span_days * 0.16)))


def resolve_split_bounds(span_days: int) -> dict[str, tuple[int, int]]:
    """Return chronological train/val/test day windows with 14-day purge gaps."""
    if span_days >= 450:
        return SPLIT_DAYS
    first = resolve_first_scored_day(span_days)
    last = max(first + 50, span_days - 15)
    usable = max(35, last - first - 28)
    tr_end = first + max(20, int(usable * 0.55))
    va_start = min(last - 20, tr_end + 15)
    va_end = min(last - 16, va_start + max(8, int(usable * 0.22)))
    te_start = va_end + 15
    return {"train": (first, tr_end), "val": (va_start, va_end), "test": (te_start, last)}


def data_origin_and_span(eng, fallback_dates: pd.Series | None = None) -> tuple[pd.Timestamp, int]:
    """Return (first_operational_date, total_span_days) from dwh.fact_inventory_daily with safe fallback."""
    try:
        row = pd.read_sql("SELECT min(date) AS min_d, max(date) AS max_d FROM dwh.fact_inventory_daily", eng).iloc[0]
        if pd.notna(row["min_d"]) and pd.notna(row["max_d"]):
            t0 = pd.Timestamp(row["min_d"])
            t_max = pd.Timestamp(row["max_d"])
            return t0, max(1, int((t_max - t0).days))
    except Exception:
        pass
    if fallback_dates is not None and len(fallback_dates):
        dt = pd.to_datetime(fallback_dates)
        t0 = dt.min()
        return t0, max(1, int((dt.max() - t0).days))
    today = pd.Timestamp.today().normalize()
    return today, 540

STOCK_EXTERNAL = ["sm_wx_severe_7d", "sm_event_sev_14d", "sm_route_choke_min_pct", "sm_origin_port_pct",
                  "sm_country_lpi", "wh_wx_severe_7d"]
STOCK_SUPPLIER = ["sm_delay_mean_14d", "sm_late_pct_30d", "sm_lt_pct_change", "sm_lt_slope_30d",
                  "sm_fill_rate_30d", "sm_financial_health", "sm_consecutive_late", "sm_open_overdue_max",
                  "sm_delay_max_14d"]
STOCK_INVENTORY = ["on_hand", "on_order", "safety_stock", "reorder_point", "avg_daily_usage", "cover_days",
                   "inv_vs_safety", "below_safety", "pos_cover_days", "pos_vs_rop", "lead_time_planned",
                   "cover_vs_lt", "dem_mean_28d", "dem_std_28d", "dem_growth", "n_sources", "single_source",
                   "open_qty", "open_n", "max_overdue", "inbound_14d", "stockout_prob_14d",
                   "cover_after_inbound", "criticality", "log_unit_cost"]
STOCK_FEATURES = STOCK_INVENTORY + STOCK_SUPPLIER + STOCK_EXTERNAL

SUP_EXTERNAL = ["wx_severe_7d", "wx_wind_max_7d", "wx_precip_7d", "origin_port_pct", "route_choke_min_pct",
                "event_sev_14d", "event_cnt_14d", "country_lpi"]
SUP_OWN = ["n_arrivals_30d", "delay_mean_14d", "delay_mean_30d", "delay_mean_90d", "late_pct_30d", "otif_30d",
           "fill_rate_30d", "lt_ratio_30d", "lt_pct_change", "lt_slope_30d", "lt_cv_30d", "consecutive_late",
           "open_n", "open_overdue_max", "open_overdue_n", "financial_health", "tier", "single_source_share"]
SUP_FEATURES = SUP_OWN + SUP_EXTERNAL
IF_FEATURES = ["late_pct_30d", "delay_mean_14d", "lt_pct_change", "lt_slope_30d", "fill_rate_30d",
               "consecutive_late", "open_overdue_max", "lt_cv_30d"]

DESCRIPTIONS = {   # plain-language names used in alert explanations
    "on_hand": "stock on hand", "cover_days": "days of stock cover", "inv_vs_safety": "stock vs safety stock",
    "below_safety": "stock below safety level", "cover_vs_lt": "stock cover relative to lead time",
    "pos_cover_days": "cover including open orders", "cover_after_inbound": "cover including expected inbound",
    "max_overdue": "overdue purchase orders", "open_n": "open purchase orders", "open_qty": "units on order",
    "inbound_14d": "units expected within 14 days", "stockout_prob_14d": "statistical stockout probability",
    "sm_delay_mean_14d": "recent supplier delays", "sm_late_pct_30d": "supplier late-delivery rate",
    "sm_lt_pct_change": "supplier lead-time increase", "sm_lt_slope_30d": "supplier delay trend",
    "sm_fill_rate_30d": "supplier fill rate", "sm_open_overdue_max": "overdue orders at supplier",
    "sm_delay_max_14d": "worst-source delay", "sm_consecutive_late": "consecutive late deliveries",
    "sm_wx_severe_7d": "severe weather near supplier", "sm_event_sev_14d": "disruption news near supplier",
    "sm_route_choke_min_pct": "shipping-route congestion", "sm_origin_port_pct": "origin port activity",
    "wh_wx_severe_7d": "severe weather near warehouse", "dem_growth": "demand growth",
    "dem_mean_28d": "average demand", "dem_std_28d": "demand volatility", "single_source": "single-source dependency",
    "lead_time_planned": "planned lead time", "late_pct_30d": "late-delivery rate",
    "delay_mean_14d": "recent delays", "lt_pct_change": "lead-time increase", "lt_slope_30d": "delay trend",
    "open_overdue_max": "overdue orders", "event_sev_14d": "disruption news", "wx_severe_7d": "severe weather",
}


def split_masks(dates: pd.Series, origin=None) -> dict[str, np.ndarray]:
    """Boolean masks for train/val/test. `origin` = first day of the whole data set (day 0)."""
    dates = pd.to_datetime(dates)
    t0 = pd.to_datetime(origin) if origin is not None else dates.min()
    day = (dates - t0).dt.days.to_numpy()
    bounds = resolve_split_bounds(int(day.max()) if len(day) else 540)
    return {k: (day >= a) & (day <= b) for k, (a, b) in bounds.items()}


def apply_platt_calibration(p: np.ndarray, coef: float, intercept: float) -> np.ndarray:
    """Apply fitted 1D logistic (Platt) calibration to raw probability scores."""
    p_clip = np.clip(np.asarray(p, dtype=float), 1e-6, 1.0 - 1e-6)
    logits = np.log(p_clip / (1.0 - p_clip))
    return 1.0 / (1.0 + np.exp(-np.clip(coef * logits + intercept, -30.0, 30.0)))


def compute_ece_and_reliability(y, p, n_bins: int = 5) -> dict:
    """Compute Expected Calibration Error (ECE) and equal-width reliability curve bins."""
    y_arr = np.asarray(y, dtype=float)
    p_arr = np.clip(np.asarray(p, dtype=float), 0.0, 1.0)
    n = len(y_arr)
    if n == 0:
        return {"ece": None, "bins": []}
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    bins = []
    ece = 0.0
    for i in range(n_bins):
        lo, hi = float(edges[i]), float(edges[i + 1])
        mask = (p_arr >= lo) & (p_arr <= hi) if i == n_bins - 1 else (p_arr >= lo) & (p_arr < hi)
        cnt = int(mask.sum())
        if cnt == 0:
            continue
        mean_pred = float(p_arr[mask].mean())
        obs_rate = float(y_arr[mask].mean())
        ece += (cnt / n) * abs(obs_rate - mean_pred)
        bins.append({
            "bin": f"{lo:.1f}-{hi:.1f}",
            "count": cnt,
            "mean_pred": round(mean_pred, 4),
            "obs_rate": round(obs_rate, 4),
        })
    return {"ece": round(float(ece), 4), "bins": bins}


def clf_metrics(y, p, top_frac: float = 0.05) -> dict:
    y, p = np.asarray(y, float), np.asarray(p, float)
    out = dict(n=int(len(y)), prevalence=round(float(y.mean()), 4))
    if y.min() == y.max():
        return out
    out["roc_auc"] = round(float(roc_auc_score(y, p)), 4)
    out["pr_auc"] = round(float(average_precision_score(y, p)), 4)
    k = max(1, int(len(y) * top_frac))
    top = np.argsort(-p)[:k]
    out[f"precision_at_top{int(top_frac * 100)}pct"] = round(float(y[top].mean()), 4)
    out[f"recall_at_top{int(top_frac * 100)}pct"] = round(float(y[top].sum() / max(y.sum(), 1)), 4)
    if p.min() >= 0 and p.max() <= 1:
        out["brier"] = round(float(brier_score_loss(y, p)), 4)
        rel = compute_ece_and_reliability(y, p, n_bins=5)
        if rel["ece"] is not None:
            out["ece"] = rel["ece"]
    return out


def safe_json_dumps(obj, **kwargs) -> str:
    def _clean(v):
        if isinstance(v, dict):
            return {str(k): _clean(val) for k, val in v.items()}
        elif isinstance(v, (list, tuple)):
            return [_clean(val) for val in v]
        elif isinstance(v, float):
            if math.isnan(v) or math.isinf(v):
                return None
            return v
        elif pd.isna(v) if "pd" in globals() else False:
            return None
        return v
    return json.dumps(_clean(obj), default=str, **kwargs)


def save_validation(name: str, metrics: dict) -> None:
    if os.getenv("MODEL_OUTPUT_DIR"):
        (MODEL_DIR / (name + "_validation.json")).write_text(safe_json_dumps(metrics))
        return
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO serving.validation_results (name, metrics, created_at) VALUES (%s, %s, now()) "
                "ON CONFLICT (name) DO UPDATE SET metrics = EXCLUDED.metrics, created_at = now()",
                (name, safe_json_dumps(metrics)))
        conn.commit()
    finally:
        conn.close()


def load_validation(name: str) -> dict | None:
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT metrics FROM serving.validation_results WHERE name = %s", (name,))
            row = cur.fetchone()
            if row:
                m = row[0]
                return m if isinstance(m, dict) else json.loads(m)
            return None
    finally:
        conn.close()


def model_family_pattern(name: str) -> str:
    """Return LIKE query pattern to match all candidate models in the same task family."""
    for prefix in ("shipment_delay", "supplier_delay", "supplier_anomaly", "stockout"):
        if name.startswith(prefix):
            return f"{prefix}%"
    return name


def register_model(name: str, metrics: dict, features: list[str], t0, t1) -> str:
    if os.getenv("MODEL_OUTPUT_DIR"):
        version = os.getenv("MODEL_TRAINING_ID", "candidate")
        path = MODEL_DIR / (name + "_training.json")
        path.write_text(safe_json_dumps({"training_id": version, "metrics": metrics,
                                       "features": features, "train_start": str(t0), "train_end": str(t1)}))
        return version
    version = datetime.utcnow().strftime("%Y%m%d%H%M%S")
    family = model_family_pattern(name)
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            if "%" in family:
                cur.execute("UPDATE serving.model_registry SET is_champion = FALSE WHERE model_name LIKE %s", (family,))
            else:
                cur.execute("UPDATE serving.model_registry SET is_champion = FALSE WHERE model_name = %s", (name,))
            cur.execute(
                "INSERT INTO serving.model_registry (model_name, version, trained_on_start, trained_on_end, "
                "metrics, feature_list, is_champion) VALUES (%s,%s,%s,%s,%s,%s,TRUE)",
                (name, version, t0, t1, safe_json_dumps(metrics), features))
        conn.commit()
    finally:
        conn.close()
    return version
