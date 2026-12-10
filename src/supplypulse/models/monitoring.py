"""Model Monitoring, Feature Drift (PSI), Calibration Drift, and Retrain Triggers.

Tracks:
1. Population Stability Index (PSI) on core risk features:
   - PSI < 0.10: No significant drift (Stable)
   - 0.10 <= PSI < 0.25: Moderate drift (Monitor)
   - PSI >= 0.25: Significant drift (Retrain Recommended)
2. Calibration Drift: Brier score degradation and observed vs expected probability tracking.
3. Automated Retrain Triggers.
"""
from __future__ import annotations

import logging

import numpy as np
import pandas as pd
from sklearn.metrics import brier_score_loss

from supplypulse.db import get_engine
from supplypulse.models.common import save_validation

log = logging.getLogger("supplypulse.monitoring")

MONITORED_FEATURES = [
    "inv_vs_safety",
    "cover_days",
    "sm_delay_mean_14d",
    "sm_late_pct_30d",
    "sm_wx_severe_7d",
]


def calculate_psi(expected: np.ndarray, actual: np.ndarray, num_buckets: int = 10) -> float | None:
    """Calculate Population Stability Index (PSI) between baseline and production feature distributions."""
    exp = expected[np.isfinite(expected)]
    act = actual[np.isfinite(actual)]
    if len(exp) == 0 or len(act) == 0:
        return None

    # Quantile binning on baseline distribution
    percentiles = np.linspace(0, 100, num_buckets + 1)
    bins = np.percentile(exp, percentiles)
    bins[0] = -np.inf
    bins[-1] = np.inf
    # Ensure strictly monotonic bin edges
    bins = np.unique(bins)
    if len(bins) < 3:
        return None

    exp_counts, _ = np.histogram(exp, bins=bins)
    act_counts, _ = np.histogram(act, bins=bins)

    exp_pct = np.maximum(exp_counts / len(exp), 1e-4)
    act_pct = np.maximum(act_counts / len(act), 1e-4)

    psi_val = np.sum((act_pct - exp_pct) * np.log(act_pct / exp_pct))
    return float(round(psi_val, 4))


def calibration_metrics(frame):
    """Metrics on actual issued probabilities with matured binary outcomes."""
    from supplypulse.models.common import compute_ece_and_reliability
    clean = frame.dropna(subset=["probability", "y_stockout_14d"])
    clean = clean[clean.probability.between(0, 1) & clean.y_stockout_14d.isin([0, 1])]
    if len(clean) < 50:
        return {"status": "insufficient_matured_outcomes", "n": len(clean), "brier": None, "ece": None}
    y, p = clean.y_stockout_14d.to_numpy(float), clean.probability.to_numpy(float)
    reliability = compute_ece_and_reliability(y, p, n_bins=10)
    return {"status": "measured", "n": len(clean), "brier": float(brier_score_loss(y, p)),
            "ece": reliability["ece"], "reliability": reliability["bins"]}


def run_model_monitoring(eng=None):
    import json

    from sqlalchemy import text

    from supplypulse.models.common import MODEL_DIR
    from supplypulse.models.provenance import stockpoint_version
    eng = eng or get_engine()
    report = {"status": "unavailable", "feature_drifts": {}, "calibration": {},
              "retrain_recommended": False, "trigger_reasons": []}
    try:
        from supplypulse.models.bundles import active_directory
        directory = active_directory(MODEL_DIR)
        version = stockpoint_version(directory)
        report["model_version"] = version
        sp = pd.read_sql("SELECT * FROM features.stockpoint_daily WHERE as_of_date >= "
                         "(SELECT max(as_of_date)-30 FROM features.stockpoint_daily)", eng,
                         parse_dates=["as_of_date"])
        baseline_path = directory / "monitoring_baseline.json"
        baseline = json.loads(baseline_path.read_text()) if baseline_path.exists() else {}
        report["drift_status"] = "unavailable"
        if baseline.get("model_version") == version and not sp.empty:
            report["drift_status"] = "measured"
            for feature in MONITORED_FEATURES:
                expected = np.asarray(baseline.get("features", {}).get(feature, []), dtype=float)
                actual = sp[feature].dropna().to_numpy(float) if feature in sp else np.array([])
                if not len(expected) or not len(actual):
                    report["feature_drifts"][feature] = {"status": "UNKNOWN", "psi": None}
                    continue
                psi = calculate_psi(expected, actual)
                if psi is None:
                    report["feature_drifts"][feature] = {"status": "UNKNOWN", "psi": None}
                    continue
                status = "SIGNIFICANT_DRIFT" if psi >= .25 else "MODERATE_DRIFT" if psi >= .1 else "STABLE"
                report["feature_drifts"][feature] = {"psi": psi, "status": status}
                if psi >= .25:
                    report["retrain_recommended"] = True
                    report["trigger_reasons"].append(f"Feature drift: {feature}")
        else:
            report["trigger_reasons"].append("Matching training baseline unavailable; PSI not verified")
        rows = pd.read_sql(text("""SELECT p.probability, p.as_of_date, f.y_stockout_14d
            FROM serving.prediction_history p JOIN features.stockpoint_daily f
            USING(component_id, warehouse_id, as_of_date)
            WHERE p.model_version=:version AND p.recorded_at < p.as_of_date + interval '1 day'
            AND p.as_of_date + 14 <= (SELECT max(date) FROM dwh.fact_inventory_daily)
            AND f.y_stockout_14d IS NOT NULL ORDER BY p.as_of_date"""), eng,
            params={"version": version}, parse_dates=["as_of_date"])
        report["calibration"] = calibration_metrics(rows)
        report["calibration"]["method"] = "stored_predictions_with_matured_outcomes"
        report["status"] = "measured" if report["calibration"]["status"] == "measured" else "awaiting_outcomes"
        report["as_of_date"] = str(sp.as_of_date.max().date()) if not sp.empty else None
    except Exception as exc:
        report["status"] = "error"
        report["error"] = type(exc).__name__
        log.warning("Model monitoring unavailable (%s)", type(exc).__name__)
    save_validation("model_monitoring", report)
    return report
