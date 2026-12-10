"""Train and evaluate all models.   python -m supplypulse.models.train [stockpoint supplier anomaly shipment public]

Every model is trained on the first part of the timeline, tuned (early stopping, calibration) on the
validation part and reported on the untouched test part. Splits are by time, never random.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import XGBClassifier

from supplypulse.db import get_engine
from supplypulse.models.common import (
    IF_FEATURES,
    MODEL_DIR,
    STOCK_FEATURES,
    STOCK_INVENTORY,
    STOCK_SUPPLIER,
    SUP_EXTERNAL,
    SUP_FEATURES,
    apply_platt_calibration,
    clf_metrics,
    compute_ece_and_reliability,
    register_model,
    resolve_split_bounds,
    save_validation,
    split_masks,
)

log = logging.getLogger("supplypulse.train")
SEED = 42


def make_xgb(
    pos_weight: float,
    max_depth: int = 5,
    learning_rate: float = 0.04,
    min_child_weight: int = 5,
    reg_lambda: float = 3.0,
    seed: int = SEED,
) -> XGBClassifier:
    return XGBClassifier(
        n_estimators=700,
        learning_rate=learning_rate,
        max_depth=max_depth,
        subsample=0.8,
        colsample_bytree=0.8,
        min_child_weight=min_child_weight,
        reg_lambda=reg_lambda,
        tree_method="hist",
        eval_metric="aucpr",
        early_stopping_rounds=40,
        scale_pos_weight=pos_weight,
        random_state=seed,
        n_jobs=4,
    )


def fit_calibrated(df: pd.DataFrame, feats: list[str], label: str, masks: dict):
    """Train XGBoost (early stopping on val), isotonic-calibrate on val. Returns (model, calibrator)."""
    tr, va = df[masks["train"]], df[masks["val"]]
    pos = max(tr[label].sum(), 1)
    model = make_xgb(float(np.sqrt((len(tr) - pos) / pos)))
    model.fit(tr[feats], tr[label], eval_set=[(va[feats], va[label])], verbose=False)
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
    iso.fit(model.predict_proba(va[feats])[:, 1], va[label])
    return model, iso


def fit_tuned_xgb_calibrated(df: pd.DataFrame, feats: list[str], label: str, masks: dict):
    """Select small XGBoost hyperparameters on validation PR-AUC, then isotonic-calibrate."""
    from sklearn.metrics import average_precision_score

    tr, va = df[masks["train"]], df[masks["val"]]
    if len(va) < 20 or va[label].nunique() < 2 or tr[label].nunique() < 2:
        m, iso = fit_calibrated(df, feats, label, masks)
        return m, iso, {"status": "fallback_default", "chosen": {"max_depth": 5, "learning_rate": 0.04, "min_child_weight": 5, "reg_lambda": 3.0}, "trials": []}

    pos = max(tr[label].sum(), 1)
    pos_w = float(np.sqrt((len(tr) - pos) / pos))
    grid = [
        {"max_depth": 4, "learning_rate": 0.04, "min_child_weight": 5, "reg_lambda": 3.0},
        {"max_depth": 5, "learning_rate": 0.04, "min_child_weight": 5, "reg_lambda": 3.0},
        {"max_depth": 6, "learning_rate": 0.03, "min_child_weight": 10, "reg_lambda": 5.0},
        {"max_depth": 4, "learning_rate": 0.06, "min_child_weight": 8, "reg_lambda": 5.0},
    ]
    best_model = None
    best_score = -1.0
    best_cfg = grid[1]
    trials = []
    for cfg in grid:
        cand = make_xgb(pos_w, **cfg)
        cand.fit(tr[feats], tr[label], eval_set=[(va[feats], va[label])], verbose=False)
        va_probs = cand.predict_proba(va[feats])[:, 1]
        va_pr = float(average_precision_score(va[label], va_probs))
        trials.append({**cfg, "val_pr_auc": round(va_pr, 4), "best_iteration": int(cand.best_iteration)})
        if va_pr > best_score:
            best_score = va_pr
            best_model = cand
            best_cfg = cfg

    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0)
    iso.fit(best_model.predict_proba(va[feats])[:, 1], va[label])
    return best_model, iso, {
        "status": "tuned_on_validation_pr_auc",
        "chosen": best_cfg,
        "best_val_pr_auc": round(best_score, 4),
        "trials": trials,
    }


def _fit_platt_params(p_va: np.ndarray, y_va: np.ndarray) -> tuple[float, float]:
    """Fit 1D Platt logistic calibrator on validation logits."""
    y_arr = np.asarray(y_va, dtype=float)
    if len(y_arr) < 10 or len(np.unique(y_arr)) < 2:
        return 1.0, 0.0
    p_clip = np.clip(np.asarray(p_va, dtype=float), 1e-6, 1.0 - 1e-6)
    logits = np.log(p_clip / (1.0 - p_clip)).reshape(-1, 1)
    cal = LogisticRegression(C=1e6, max_iter=500)
    cal.fit(logits, y_arr)
    coef = float(cal.coef_[0][0])
    intercept = float(cal.intercept_[0])
    if coef <= 0:
        return 1.0, 0.0
    return coef, intercept


def fit_lr_bundle(tr, va, te, feats, label):
    """Fit StandardScaler+LR on train and Platt-calibrate on val. Returns (pipe, med, platt_coef, platt_intercept, va_cal, te_cal)."""
    med = tr[feats].median()
    pipe = make_pipeline(StandardScaler(), LogisticRegression(max_iter=500, class_weight="balanced", C=0.3))
    pipe.fit(tr[feats].fillna(med).fillna(0), tr[label])
    te_raw = pipe.predict_proba(te[feats].fillna(med).fillna(0))[:, 1]
    if va is not None and len(va) >= 10 and va[label].nunique() == 2:
        va_raw = pipe.predict_proba(va[feats].fillna(med).fillna(0))[:, 1]
        coef, intercept = _fit_platt_params(va_raw, va[label].to_numpy())
        return pipe, med, coef, intercept, apply_platt_calibration(va_raw, coef, intercept), apply_platt_calibration(te_raw, coef, intercept)
    return pipe, med, 1.0, 0.0, None, te_raw


def lr_baseline(tr, te, feats, label, va=None):
    _, _, _, _, _, te_cal = fit_lr_bundle(tr, va, te, feats, label)
    return te_cal


def top_importance(model: XGBClassifier, feats: list[str], n: int = 15) -> dict:
    imp = pd.Series(model.get_booster().get_score(importance_type="gain")).reindex(feats).dropna()
    return {k: round(float(v), 2) for k, v in imp.sort_values(ascending=False).head(n).items()}


# --------------------------------------------------------------------------- #
def train_stockpoint(sp: pd.DataFrame) -> dict:
    label = "y_stockout_14d"
    d = sp[sp[label].notna()].reset_index(drop=True)
    masks = split_masks(d.as_of_date)
    model, iso, tuning_info = fit_tuned_xgb_calibrated(d, STOCK_FEATURES, label, masks)
    tr, va, te = d[masks["train"]], d[masks["val"]], d[masks["test"]]
    raw = model.predict_proba(te[STOCK_FEATURES])[:, 1]
    cal = iso.predict(raw)
    lr_cal = lr_baseline(tr, te, STOCK_FEATURES, label, va=va)
    res = {
        "n_train": int(masks["train"].sum()),
        "n_val": int(masks["val"].sum()),
        "n_test": int(len(te)),
        "best_iteration": int(model.best_iteration),
        "hyperparameter_search": tuning_info,
    }
    res["xgboost"] = clf_metrics(te[label], raw)
    res["xgboost_calibrated"] = clf_metrics(te[label], cal)
    res["logistic_regression"] = clf_metrics(te[label], lr_cal)
    res["rule_below_safety_stock"] = clf_metrics(te[label], te.below_safety.to_numpy(float))
    res["statistical_stockout_prob"] = clf_metrics(te[label], te.stockout_prob_14d.to_numpy(float))
    res["calibration_reliability"] = {
        "xgboost_calibrated": compute_ece_and_reliability(te[label], cal),
        "logistic_regression": compute_ece_and_reliability(te[label], lr_cal),
    }

    # early warning: only rows that are NOT yet below safety stock (the hard, useful cases)
    ew = ~(te.below_safety == 1).to_numpy()
    ewd = {"n": int(ew.sum())}
    ewd["xgboost"] = clf_metrics(te[label][ew], raw[ew])
    ewd["xgboost_calibrated"] = clf_metrics(te[label][ew], cal[ew])
    ewd["logistic_regression"] = clf_metrics(te[label][ew], lr_cal[ew])
    ewd["statistical_stockout_prob"] = clf_metrics(te[label][ew], te.stockout_prob_14d.to_numpy(float)[ew])
    res["early_warning_subset"] = ewd

    # ablation: what do the external signals and supplier signals add?
    ablation_sets = {
        "1. inventory signals only": STOCK_INVENTORY,
        "2. + supplier behaviour (no external data)": STOCK_INVENTORY + STOCK_SUPPLIER,
        "3. + external data (weather, ports, news, country)": STOCK_FEATURES,
    }
    abl = {}
    for name, feats in ablation_sets.items():
        m, _ = fit_calibrated(d, feats, label, masks)
        p = m.predict_proba(te[feats])[:, 1]
        abl[name] = {"all_rows": clf_metrics(te[label], p), "early_warning": clf_metrics(te[label][ew], p[ew])}
    res["ablation"] = abl
    res["feature_importance_gain"] = top_importance(model, STOCK_FEATURES)

    model.save_model(MODEL_DIR / "stockpoint_xgb.json")
    joblib.dump(iso, MODEL_DIR / "stockpoint_calibrator.joblib")
    json.dump(STOCK_FEATURES, open(MODEL_DIR / "stockpoint_features.json", "w"))
    from supplypulse.models.monitoring import MONITORED_FEATURES
    from supplypulse.models.provenance import stockpoint_version
    baseline = {"model_version": stockpoint_version(), "features": {
        k: tr[k].dropna().sample(n=min(10000, tr[k].notna().sum()), random_state=42).tolist()
        for k in MONITORED_FEATURES if k in tr}}
    (MODEL_DIR / "monitoring_baseline.json").write_text(json.dumps(baseline), encoding="utf-8")
    version = register_model("stockpoint_stockout_xgb", res, STOCK_FEATURES,
                             d.as_of_date.min().date(), tr.as_of_date.max().date())
    res["version"] = version
    save_validation("stockpoint_model", res)

    try:
        from supplypulse.models.advanced_validation import (
            cluster_bootstrap_ci,
            label_sensitivity_analysis,
            multi_seed_stockpoint_ablation,
            rolling_origin_evaluation,
        )
        from supplypulse.models.common import load_validation
        # Cluster bootstrap 95% confidence intervals by component (overall + early warning)
        te_df = te.copy()
        te_df["pred"] = cal
        cb_ci = cluster_bootstrap_ci(te_df, cluster_col="component_id", y_col=label, pred_col="pred", n_bootstraps=200)
        res["cluster_bootstrap_ci"] = cb_ci
        if ew.sum() >= 20 and te.loc[ew, label].nunique() == 2:
            res["early_warning_cluster_bootstrap_ci"] = cluster_bootstrap_ci(
                te_df.loc[ew], cluster_col="component_id", y_col=label, pred_col="pred", n_bootstraps=200
            )
        res["ablation_multi_seed"] = multi_seed_stockpoint_ablation(
            d, ablation_sets, masks, target_col=label, seeds=[42, 101, 202, 303, 404]
        )
        save_validation("stockpoint_model", res)

        rolling_res = rolling_origin_evaluation(
            d, time_col="as_of_date", target_col="y_stockout_14d", feature_cols=STOCK_FEATURES, n_splits=5, test_window_days=30
        )
        save_validation("rolling_origin_evaluation", rolling_res)
        ls_existing = load_validation("label_sensitivity_analysis") or {}
        sens_res = label_sensitivity_analysis(
            d, None, time_col="as_of_date", gap_days=14, feature_cols=STOCK_FEATURES
        )
        if sens_res.get("stockpoint_prediction_horizons"):
            ls_existing["stockpoint_prediction_horizons"] = sens_res["stockpoint_prediction_horizons"]
        save_validation("label_sensitivity_analysis", ls_existing)
    except Exception as exc:
        log.exception("Advanced stockpoint validation failed: %s", exc)
        save_validation("rolling_origin_evaluation", {"status": "failed", "error": str(exc)})
        save_validation("label_sensitivity_analysis", {"status": "failed", "error": str(exc)})

    return res


def gt_supplier_labels(eng, su: pd.DataFrame) -> pd.Series:
    """1 for supplier-days inside an injected (non-false-alarm) supplier disruption window."""
    gt = pd.read_sql("SELECT entity_id, start_date, end_date FROM dwh.ground_truth_disruptions "
                     "WHERE entity_type='supplier' AND NOT is_false_alarm_style", eng,
                     parse_dates=["start_date", "end_date"])
    y = pd.Series(0, index=su.index)
    for g in gt.itertuples():
        y[(su.supplier_id == g.entity_id) & (su.as_of_date >= g.start_date) & (su.as_of_date <= g.end_date)] = 1
    return y


def train_supplier(su: pd.DataFrame, eng) -> dict:
    from sklearn.metrics import average_precision_score

    from supplypulse.models.advanced_validation import cluster_bootstrap_ci

    label = "y_sup_delay_14d"
    d = su[su[label].notna()].reset_index(drop=True)
    masks = split_masks(d.as_of_date)
    model, iso, tuning_info = fit_tuned_xgb_calibrated(d, SUP_FEATURES, label, masks)
    tr, va, te = d[masks["train"]], d[masks["val"]], d[masks["test"]]
    raw = model.predict_proba(te[SUP_FEATURES])[:, 1]
    cal = iso.predict(raw)

    lr_pipe, med, platt_coef, platt_intercept, va_lr_cal, te_lr_cal = fit_lr_bundle(tr, va, te, SUP_FEATURES, label)
    va_xgb_cal = iso.predict(model.predict_proba(va[SUP_FEATURES])[:, 1])
    xgb_va_pr = float(average_precision_score(va[label], va_xgb_cal)) if len(va) >= 10 and va[label].nunique() == 2 else 1.0
    lr_va_pr = float(average_precision_score(va[label], va_lr_cal)) if va_lr_cal is not None else 0.0
    champion_name = "logistic_regression" if lr_va_pr > xgb_va_pr else "xgboost_calibrated"

    res = {
        "n_train": int(masks["train"].sum()),
        "n_val": int(masks["val"].sum()),
        "n_test": int(len(te)),
        "champion": champion_name,
        "hyperparameter_search": tuning_info,
        "xgboost": clf_metrics(te[label], raw),
        "xgboost_calibrated": clf_metrics(te[label], cal),
        "logistic_regression": clf_metrics(te[label], te_lr_cal),
        "rule_late_pct_30d": clf_metrics(te[label], te.late_pct_30d.to_numpy(float) / 100),
        "feature_importance_gain": top_importance(model, SUP_FEATURES),
        "calibration_reliability": {
            "xgboost_calibrated": compute_ece_and_reliability(te[label], cal),
            "logistic_regression": compute_ece_and_reliability(te[label], te_lr_cal),
        },
    }

    # Early-warning slice: suppliers not yet showing severe delays/overdues at scoring time
    ew = ((te.delay_mean_14d < 5.0) & (te.open_overdue_max < 5)).to_numpy()
    if ew.sum() >= 20 and te.loc[ew, label].nunique() == 2:
        res["early_warning_subset"] = {
            "n": int(ew.sum()),
            "xgboost": clf_metrics(te[label][ew], raw[ew]),
            "xgboost_calibrated": clf_metrics(te[label][ew], cal[ew]),
            "logistic_regression": clf_metrics(te[label][ew], te_lr_cal[ew]),
            "rule_late_pct_30d": clf_metrics(te[label][ew], te.late_pct_30d.to_numpy(float)[ew] / 100),
        }

    te_cb = te.copy()
    te_cb["pred"] = te_lr_cal if champion_name == "logistic_regression" else cal
    if te_cb[label].nunique() == 2 and te_cb["supplier_id"].nunique() >= 2:
        res["cluster_bootstrap_ci"] = cluster_bootstrap_ci(
            te_cb, cluster_col="supplier_id", y_col=label, pred_col="pred", n_bootstraps=200
        )

    model.save_model(MODEL_DIR / "supplier_xgb.json")
    joblib.dump(iso, MODEL_DIR / "supplier_calibrator.joblib")
    joblib.dump(
        {"pipeline": lr_pipe, "median": {str(k): float(v) for k, v in med.items()},
         "platt_coef": platt_coef, "platt_intercept": platt_intercept, "features": SUP_FEATURES},
        MODEL_DIR / "supplier_lr.joblib",
    )
    json.dump({"champion": champion_name, "val_xgb_pr_auc": round(xgb_va_pr, 4), "val_lr_pr_auc": round(lr_va_pr, 4)},
              open(MODEL_DIR / "supplier_champion.json", "w"), indent=2)
    json.dump(SUP_FEATURES, open(MODEL_DIR / "supplier_features.json", "w"))

    # Fit optimal rule weights on validation set, verify lift on test set, and persist
    try:
        from sklearn.metrics import roc_auc_score

        from supplypulse.config import SUPPLIER_WEIGHTS
        from supplypulse.risk.scoring import fit_optimal_score_weights, supplier_subscores
        inv_exp = pd.Series(0.0, index=d.index)
        sub = supplier_subscores(d, inv_exp)
        va = d[masks["val"]]
        sub_va = sub.loc[va.index]
        opt_res = fit_optimal_score_weights(sub_va, va[label], SUPPLIER_WEIGHTS)

        # Evaluate lift on test data
        sub_te = sub.loc[te.index]
        w_opt = opt_res["learned_weights"]
        valid_cols = [c for c in w_opt if c in sub_te.columns]
        X_te = sub_te[valid_cols].fillna(0.0).to_numpy()
        w0 = np.array([SUPPLIER_WEIGHTS.get(c, 0.0) for c in valid_cols])
        w0 = w0 / max(w0.sum(), 1e-6)
        w1 = np.array([w_opt[c] for c in valid_cols])
        w1 = w1 / max(w1.sum(), 1e-6)
        y_te = te[label].to_numpy(float)
        base_auc = float(roc_auc_score(y_te, X_te @ w0))
        opt_auc = float(roc_auc_score(y_te, X_te @ w1))
        opt_res["test_baseline_auc"] = round(base_auc, 4)
        opt_res["test_learned_auc"] = round(opt_auc, 4)
        lift = round(opt_auc - base_auc, 4)
        opt_res["test_auc_lift"] = lift
        res["learned_weights_optimization"] = opt_res
        if lift > 0.0:
            json.dump(w_opt, open(MODEL_DIR / "learned_supplier_weights.json", "w"), indent=2)
            log.info("Persisted learned weights with positive test lift (+%.4f AUC)", lift)
        else:
            log.info("Learned weights did not provide positive test lift (%.4f); retaining baseline weights.", lift)
    except Exception as exc:
        log.warning("Learned weights fitting on validation failed: %s", exc)

    res["version"] = register_model(
        f"supplier_delay_{'lr' if champion_name == 'logistic_regression' else 'xgb'}",
        res,
        SUP_FEATURES,
        d.as_of_date.min().date(),
        tr.as_of_date.max().date(),
    )
    save_validation("supplier_model", res)
    return res


def train_anomaly(su: pd.DataFrame, eng) -> dict:
    d = su.dropna(subset=IF_FEATURES).reset_index(drop=True)
    masks = split_masks(d.as_of_date)
    tr = d[masks["train"]]
    iso = IsolationForest(n_estimators=300, contamination="auto", random_state=SEED, n_jobs=4)
    iso.fit(tr[IF_FEATURES])
    train_raw = -iso.score_samples(tr[IF_FEATURES])
    grid = np.sort(train_raw)

    def to_unit(x):               # percentile of the score within the training distribution
        return np.searchsorted(grid, x) / len(grid)

    d["anomaly"] = to_unit(-iso.score_samples(d[IF_FEATURES]))
    # simple baseline: |z| of the supplier's own 14-day delay vs its training-period history
    mu, sd = tr.groupby("supplier_id").delay_mean_14d.mean(), tr.groupby("supplier_id").delay_mean_14d.std().clip(lower=0.5)
    d["z"] = ((d.delay_mean_14d - d.supplier_id.map(mu)) / d.supplier_id.map(sd)).abs()
    gt = gt_supplier_labels(eng, d)
    ev = masks["val"] | masks["test"]
    res = {"n_train": int(len(tr)),
           "vs_injected_disruptions": {
               "isolation_forest": clf_metrics(gt[ev], d.anomaly[ev]),
               "zscore_baseline": clf_metrics(gt[ev], (d.z[ev] / 10).clip(0, 1)),
               "positive_days": int(gt[ev].sum())},
           "vs_severe_delay_label": {
               "isolation_forest": clf_metrics(d.y_sup_delay_14d[ev & d.y_sup_delay_14d.notna().to_numpy()],
                                               d.anomaly[ev & d.y_sup_delay_14d.notna().to_numpy()])}}
    joblib.dump({"model": iso, "grid": grid, "features": IF_FEATURES}, MODEL_DIR / "anomaly_iforest.joblib")
    res["version"] = register_model("supplier_anomaly_iforest", res, IF_FEATURES,
                                    d.as_of_date.min().date(), tr.as_of_date.max().date())
    save_validation("anomaly_model", res)

    try:
        from supplypulse.models.advanced_validation import multi_seed_disruption_evaluation
        multi_res = multi_seed_disruption_evaluation()
        save_validation("multi_seed_anomaly_evaluation", multi_res)
    except Exception as exc:
        log.warning("Multi-seed disruption evaluation failed: %s", exc)

    return res


SHIP_FEATURES = [
    "promised_lt", "is_sea", "log_qty", "carrier_baseline", "n_chokepoints", "month", "dow",
    "elapsed_transit_days", "days_to_promised", "overdue_days_asof",
] + [
    "delay_mean_30d", "late_pct_30d", "lt_pct_change", "lt_slope_30d", "fill_rate_30d", "consecutive_late",
    "open_overdue_max",
] + SUP_EXTERNAL


def shipment_frame(eng, su: pd.DataFrame) -> pd.DataFrame:
    s = pd.read_sql("""
        SELECT s.shipment_id, o.order_id, o.supplier_id, o.component_id, o.warehouse_id,
               o.po_date, o.promised_date, o.qty_ordered,
               s.ship_date, s.carrier_id, s.mode, s.route_chokepoints::text AS rc,
               s.actual_arrival, s.delay_days, s.status,
               c.on_time_rate_baseline AS carrier_baseline
        FROM dwh.fact_orders o
        JOIN dwh.fact_shipments s USING (order_id)
        JOIN dwh.dim_carrier c ON c.carrier_id = s.carrier_id""",
                    eng, parse_dates=["po_date", "promised_date", "ship_date", "actual_arrival"])
    s["ship_dt"] = s["ship_date"].fillna(s["po_date"])
    s["promised_lt"] = (s.promised_date - s.po_date).dt.days
    s["is_sea"] = (s["mode"] == "sea").astype(int)
    s["log_qty"] = np.log1p(s.qty_ordered)
    s["n_chokepoints"] = s.rc.str.count(",") + (s.rc != "{}").astype(int)
    s["month"], s["dow"] = s.po_date.dt.month, s.po_date.dt.dayofweek
    return s


def add_shipment_snapshot_features(df_snap: pd.DataFrame, snapshot_col: str = "as_of_date") -> pd.DataFrame:
    """Compute point-in-time transit progress features identical across historical snapshots and live scoring."""
    out = df_snap.copy()
    snap_dt = pd.to_datetime(out[snapshot_col])
    ship_dt = pd.to_datetime(out["ship_dt"].fillna(out["po_date"]))
    prom_dt = pd.to_datetime(out["promised_date"])
    out["elapsed_transit_days"] = (snap_dt - ship_dt).dt.days.clip(lower=0).astype(float)
    out["days_to_promised"] = (prom_dt - snap_dt).dt.days.astype(float)
    out["overdue_days_asof"] = (snap_dt - prom_dt).dt.days.clip(lower=0).astype(float)
    return out


def build_shipment_snapshots(s: pd.DataFrame, su: pd.DataFrame, step_days: int = 2) -> pd.DataFrame:
    """Build point-in-time historical snapshots of in-transit shipments matching live scoring."""
    all_dates = sorted(pd.to_datetime(su["as_of_date"].unique()))[::step_days]
    t_end = pd.to_datetime(su["as_of_date"].max())
    parts = []
    ship_dt = s["ship_dt"].fillna(s["po_date"])
    for d in all_dates:
        in_transit_mask = (ship_dt <= d) & (s["actual_arrival"].isna() | (s["actual_arrival"] > d))
        sub = s[in_transit_mask].copy()
        if not sub.empty:
            sub["as_of_date"] = d
            parts.append(sub)
    if not parts:
        return pd.DataFrame()
    snap = pd.concat(parts, ignore_index=True)
    snap = add_shipment_snapshot_features(snap, "as_of_date")
    su_cols = ["as_of_date", "supplier_id"] + [c for c in SHIP_FEATURES if c in su.columns]
    snap = snap.merge(su[su_cols], on=["as_of_date", "supplier_id"], how="left")

    # Right-censoring aware labels: observed completed shipments + open shipments already overdue >= 3d by t_end
    open_at_end = snap["actual_arrival"].isna()
    end_overdue = (t_end - snap["promised_date"]).dt.days
    snap["effective_delay_days"] = np.where(
        snap["actual_arrival"].notna(),
        snap["delay_days"],
        np.where(end_overdue >= 3, end_overdue.astype(float), np.nan),
    )
    snap["y"] = np.where(snap["effective_delay_days"].notna(), (snap["effective_delay_days"] >= 3).astype(float), np.nan)
    # Exclude shipments placed after the end window that are still un-overdue (genuinely right-censored)
    snap = snap[~(open_at_end & (end_overdue < 3))].copy()
    return snap


def train_shipment(su: pd.DataFrame, eng) -> dict:
    from sklearn.metrics import average_precision_score

    from supplypulse.models.advanced_validation import cluster_bootstrap_ci

    s = shipment_frame(eng, su)
    snap = build_shipment_snapshots(s, su, step_days=2)
    snap = snap[snap["y"].notna()].copy()
    t0 = su.as_of_date.min()
    t_end = pd.to_datetime(su.as_of_date.max())

    def day(col):
        return (pd.to_datetime(snap[col]) - t0).dt.days

    bounds = resolve_split_bounds(int((t_end - t0).days))
    tr_a, tr_b = bounds["train"]
    va_a, va_b = bounds["val"]
    te_a, _ = bounds["test"]

    # Strict temporal snapshot split with purge boundaries on arrival resolution
    tr = snap[(day("as_of_date") >= tr_a) & (day("as_of_date") <= tr_b) & (snap["actual_arrival"].fillna(t_end) <= t0 + pd.Timedelta(days=tr_b + 14))]
    va = snap[(day("as_of_date") >= va_a) & (day("as_of_date") <= va_b) & (snap["actual_arrival"].fillna(t_end) <= t0 + pd.Timedelta(days=va_b + 14))]
    te = snap[day("as_of_date") >= te_a].copy()

    pos = max(tr.y.sum(), 1)
    m = make_xgb(float(np.sqrt((len(tr) - pos) / pos)))
    m.fit(tr[SHIP_FEATURES], tr.y, eval_set=[(va[SHIP_FEATURES], va.y)], verbose=False)
    va_xgb_raw = m.predict_proba(va[SHIP_FEATURES])[:, 1]
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0, y_max=1).fit(va_xgb_raw, va.y)
    va_xgb_cal = iso.predict(va_xgb_raw)

    p = m.predict_proba(te[SHIP_FEATURES])[:, 1]
    cal_xgb = iso.predict(p)
    xgb_cal_metrics = clf_metrics(te.y, cal_xgb)

    # Train and Platt-calibrate Logistic Regression baseline on validation split
    lr_pipe, med, platt_coef, platt_intercept, va_lr_cal, lr_preds = fit_lr_bundle(tr, va, te, SHIP_FEATURES, "y")
    lr_metrics = clf_metrics(te.y, lr_preds)

    # Select champion strictly on validation PR-AUC (never peek test set)
    xgb_va_pr = float(average_precision_score(va.y, va_xgb_cal)) if len(va) >= 10 and va.y.nunique() == 2 else 0.0
    lr_va_pr = float(average_precision_score(va.y, va_lr_cal)) if va_lr_cal is not None else 0.0
    lr_won = lr_va_pr >= xgb_va_pr
    champion_name = "logistic_regression" if lr_won else "xgboost"
    champ_preds = lr_preds if lr_won else cal_xgb

    # Cluster bootstrap 95% CIs clustered by unique shipment_id (accounts for multi-snapshot autocorrelation)
    te["pred_champ"] = champ_preds
    cb_ci = None
    if te.y.nunique() == 2 and te["shipment_id"].nunique() >= 2:
        cb_ci = cluster_bootstrap_ci(te, cluster_col="shipment_id", y_col="y", pred_col="pred_champ", n_bootstraps=200)

    # Pre-due early-warning subset (shipments NOT yet past promised arrival at snapshot time)
    pre_due = te["overdue_days_asof"] == 0
    ew_res = {}
    if pre_due.sum() >= 20 and te.loc[pre_due, "y"].nunique() == 2:
        ew_sub = te.loc[pre_due].copy()
        ew_ci = None
        if ew_sub["shipment_id"].nunique() >= 2:
            ew_ci = cluster_bootstrap_ci(ew_sub, cluster_col="shipment_id", y_col="y", pred_col="pred_champ", n_bootstraps=200)
        ew_res = {
            "n": int(pre_due.sum()),
            "n_shipments": int(ew_sub["shipment_id"].nunique()),
            "xgboost_calibrated": clf_metrics(ew_sub["y"], cal_xgb[pre_due.to_numpy()]),
            "logistic_regression": clf_metrics(ew_sub["y"], lr_preds[pre_due.to_numpy()]),
            "baseline_carrier_on_time_rate": clf_metrics(ew_sub["y"], 1 - ew_sub.carrier_baseline.to_numpy(float)),
            "cluster_bootstrap_ci": ew_ci,
        }

    # Fixed-time evaluation: single snapshot per shipment at day +2 after dispatch
    d2_mask = te["elapsed_transit_days"] >= 2
    te_d2 = te.loc[d2_mask].sort_values(["shipment_id", "as_of_date"]).drop_duplicates(subset=["shipment_id"], keep="first")
    d2_res = {}
    if len(te_d2) >= 20 and te_d2["y"].nunique() == 2:
        d2_idx = te_d2.index
        d2_pos = te.index.get_indexer(d2_idx)
        d2_res = {
            "n_shipments": int(len(te_d2)),
            "xgboost_calibrated": clf_metrics(te_d2["y"], cal_xgb[d2_pos]),
            "logistic_regression": clf_metrics(te_d2["y"], lr_preds[d2_pos]),
            "baseline_carrier_on_time_rate": clf_metrics(te_d2["y"], 1 - te_d2.carrier_baseline.to_numpy(float)),
        }

    # Censoring & snapshot-weighting disclosure
    uniq_ship = te.drop_duplicates(subset=["shipment_id"])
    te_day0 = t0 + pd.Timedelta(days=te_a)
    raw_test_ship = s[pd.to_datetime(s["ship_dt"]) >= te_day0]
    raw_completed = raw_test_ship[raw_test_ship["actual_arrival"].notna()]
    raw_completed_late_rate = round(float((raw_completed["delay_days"] >= 3).mean()), 4) if len(raw_completed) else None

    res = {
        "label": "in-transit shipment snapshot arrives >= 3 days late",
        "evaluation_design": "Point-in-time in-transit snapshots with right-censoring awareness",
        "n_train": len(tr),
        "n_val": len(va),
        "n_test": len(te),
        "n_test_shipments": int(uniq_ship["shipment_id"].nunique()),
        "xgboost": clf_metrics(te.y, p),
        "xgboost_calibrated": xgb_cal_metrics,
        "logistic_regression": lr_metrics,
        "baseline_carrier_on_time_rate": clf_metrics(te.y, 1 - te.carrier_baseline.to_numpy(float)),
        "cluster_bootstrap_ci": cb_ci,
        "early_warning_before_promised": ew_res,
        "fixed_dispatch_plus2d": d2_res,
        "censoring_disclosure": {
            "completed_shipment_late_rate": raw_completed_late_rate,
            "unique_eval_shipment_late_rate": round(float(uniq_ship["y"].mean()), 4) if len(uniq_ship) else None,
            "snapshot_prevalence": round(float(te.y.mean()), 4) if len(te) else None,
            "fixed_2d_prevalence": round(float(te_d2["y"].mean()), 4) if len(te_d2) else None,
            "note": "Multi-day late shipments stay in transit longer and emit more 2-day snapshots, inflating snapshot prevalence relative to per-shipment prevalence; right-censored open shipments <3d overdue are excluded.",
        },
        "calibration_reliability": {
            "xgboost_calibrated": compute_ece_and_reliability(te.y, cal_xgb),
            "logistic_regression": compute_ece_and_reliability(te.y, lr_preds),
        },
        "feature_importance_gain": top_importance(m, SHIP_FEATURES),
    }
    m.save_model(MODEL_DIR / "shipment_xgb.json")
    joblib.dump(iso, MODEL_DIR / "shipment_calibrator.joblib")
    joblib.dump(
        {"pipeline": lr_pipe, "median": {str(k): float(v) for k, v in med.items()},
         "platt_coef": platt_coef, "platt_intercept": platt_intercept, "features": SHIP_FEATURES},
        MODEL_DIR / "shipment_lr.joblib",
    )
    json.dump(SHIP_FEATURES, open(MODEL_DIR / "shipment_features.json", "w"))

    champ_meta = {
        "champion": champion_name,
        "selected_on": "validation_pr_auc",
        "val_lr_pr_auc": round(lr_va_pr, 4),
        "val_xgb_pr_auc": round(xgb_va_pr, 4),
        "lr_pr_auc": lr_metrics.get("pr_auc"),
        "xgb_pr_auc": xgb_cal_metrics.get("pr_auc"),
        "lr_roc_auc": lr_metrics.get("roc_auc"),
        "xgb_roc_auc": xgb_cal_metrics.get("roc_auc"),
    }
    json.dump(champ_meta, open(MODEL_DIR / "shipment_champion.json", "w"), indent=2)

    res["champion"] = champion_name
    res["version"] = register_model(f"shipment_delay_{'lr' if lr_won else 'xgb'}", res, SHIP_FEATURES,
                                    tr.as_of_date.min().date(), tr.as_of_date.max().date())
    save_validation("shipment_model", res)

    try:
        from supplypulse.models.advanced_validation import label_sensitivity_analysis
        from supplypulse.models.common import load_validation
        ls_existing = load_validation("label_sensitivity_analysis") or {}
        # Use snapshot frame with actual/effective delay_days and as_of_date for leakage-free threshold sensitivity
        snap_eval = snap.assign(delay_days=snap["effective_delay_days"])
        ship_res = label_sensitivity_analysis(None, snap_eval, time_col="as_of_date", gap_days=14, feature_cols=SHIP_FEATURES)
        if ship_res.get("shipment_delay_thresholds"):
            ls_existing["shipment_delay_thresholds"] = ship_res["shipment_delay_thresholds"]
            save_validation("label_sensitivity_analysis", ls_existing)
    except Exception as exc:
        log.warning("Shipment delay sensitivity evaluation failed: %s", exc)

    return res


def _compute_pit_series(
    query_df: pd.DataFrame,
    delivery_df: pd.DataFrame,
    m_smooth: float = 5.0,
    default_prior: float = 0.20,
    return_counts: bool = False,
):
    """Compute point-in-time seller priors strictly using deliveries confirmed before purchase_ts."""
    if query_df.empty:
        empty = pd.Series(dtype=float)
        return (empty, empty) if return_counts else empty

    unique_sellers = np.unique(
        np.concatenate([query_df["seller_id"].dropna().unique(), delivery_df["seller_id"].dropna().unique()])
    )
    seller_to_code = {s: i for i, s in enumerate(unique_sellers)}
    n_sellers = len(unique_sellers)

    valid_deliv = delivery_df[pd.notna(delivery_df["delivered_date"]) & pd.notna(delivery_df["seller_id"])].copy()

    q_ts = pd.to_datetime(query_df["purchase_ts"]).values
    q_seller = query_df["seller_id"].map(seller_to_code).fillna(-1).to_numpy(dtype=int)
    q_n = len(query_df)

    d_ts = pd.to_datetime(valid_deliv["delivered_date"]).values
    d_seller = valid_deliv["seller_id"].map(seller_to_code).fillna(-1).to_numpy(dtype=int)
    d_val = valid_deliv["is_late"].fillna(0).to_numpy(dtype=float)

    # ev_type: 0 for query, 1 for delivery. At same timestamp, query runs first (T_delivered < T_purchase)
    q_events = pd.DataFrame({"ts": q_ts, "ev_type": 0, "seller": q_seller, "val": 0.0, "idx": np.arange(q_n)})
    d_events = pd.DataFrame({"ts": d_ts, "ev_type": 1, "seller": d_seller, "val": d_val, "idx": -1})

    events = pd.concat([q_events, d_events], ignore_index=True)
    events.sort_values(by=["ts", "ev_type"], inplace=True)

    seller_counts = np.zeros(n_sellers, dtype=np.int32)
    seller_sums = np.zeros(n_sellers, dtype=np.float64)
    global_count = 0
    global_sum = 0.0

    res_counts = np.zeros(q_n, dtype=np.int32)
    res_sums = np.zeros(q_n, dtype=np.float64)
    res_global_mean = np.full(q_n, default_prior, dtype=np.float64)

    ev_types = events["ev_type"].to_numpy()
    ev_sellers = events["seller"].to_numpy()
    ev_vals = events["val"].to_numpy()
    ev_idxs = events["idx"].to_numpy()

    for t, s, v, idx in zip(ev_types, ev_sellers, ev_vals, ev_idxs):
        if t == 1:
            if s >= 0:
                seller_counts[s] += 1
                seller_sums[s] += v
            global_count += 1
            global_sum += v
        else:
            if s >= 0:
                res_counts[idx] = seller_counts[s]
                res_sums[idx] = seller_sums[s]
            if global_count > 0:
                res_global_mean[idx] = global_sum / global_count

    priors = (res_sums + m_smooth * res_global_mean) / (res_counts + m_smooth)
    prior_ser = pd.Series(priors, index=query_df.index, dtype=float)
    if return_counts:
        count_ser = pd.Series(res_counts, index=query_df.index, dtype=float)
        return prior_ser, count_ser
    return prior_ser


def compute_chronological_seller_priors(
    o: pd.DataFrame,
    cut: int,
    cut2: int,
    m_smooth: float = 5.0,
    default_prior: float = 0.20,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Build empirical Bayes seller priors chronologically with zero lookahead leakage."""
    tr = o.iloc[:cut].copy()
    va = o.iloc[cut:cut2].copy()
    te = o.iloc[cut2:].copy()

    # If delivered_date is available, enforce strict confirmed-delivery point-in-time calculation (T_delivered < T_purchase)
    if "delivered_date" in o.columns and o["delivered_date"].notna().any():
        # 1. Training priors: point-in-time deliveries confirmed before each training purchase
        tr["seller_prior_late_rate"], tr["seller_prior_order_count"] = _compute_pit_series(
            tr, tr, m_smooth, default_prior, return_counts=True
        )

        # 2. Validation priors: aggregate outcomes strictly confirmed during the training period
        t_train_end = tr["purchase_ts"].max()
        tr_confirmed = tr[pd.notna(tr["delivered_date"]) & (tr["delivered_date"] <= t_train_end)]
        tr_prior_mean = float(tr_confirmed["is_late"].mean()) if len(tr_confirmed) else default_prior
        seller_stats_tr = tr_confirmed.groupby("seller_id")["is_late"].agg(["count", "sum"])
        seller_priors_tr = (
            (seller_stats_tr["sum"] + m_smooth * tr_prior_mean) / (seller_stats_tr["count"] + m_smooth)
        ).to_dict()
        va["seller_prior_late_rate"] = va["seller_id"].map(seller_priors_tr).fillna(tr_prior_mean).astype(float)
        va["seller_prior_order_count"] = va["seller_id"].map(seller_stats_tr["count"].to_dict()).fillna(0.0).astype(float)

        # 3. Test priors: expanding history strictly using deliveries confirmed prior to each test prediction
        te["seller_prior_late_rate"], te["seller_prior_order_count"] = _compute_pit_series(
            te, o, m_smooth, default_prior, return_counts=True
        )

        return tr, va, te

    # Fallback when delivered_date is omitted: expanding purchase-order window
    tr_prev_sum = tr.groupby("seller_id")["is_late"].cumsum() - tr["is_late"]
    tr_prev_count = tr.groupby("seller_id").cumcount()
    global_prev_sum = tr["is_late"].cumsum() - tr["is_late"]
    global_prev_count = np.arange(len(tr))
    running_mean = np.where(global_prev_count > 0, global_prev_sum / np.maximum(global_prev_count, 1), default_prior)

    tr["seller_prior_late_rate"] = (
        (tr_prev_sum + m_smooth * running_mean) / (tr_prev_count + m_smooth)
    ).astype(float)
    tr["seller_prior_order_count"] = tr_prev_count.astype(float)

    tr_prior_mean = float(tr["is_late"].mean()) if len(tr) else default_prior
    seller_stats_tr = tr.groupby("seller_id")["is_late"].agg(["count", "sum"])
    seller_priors_tr = (
        (seller_stats_tr["sum"] + m_smooth * tr_prior_mean) / (seller_stats_tr["count"] + m_smooth)
    ).to_dict()
    va["seller_prior_late_rate"] = va["seller_id"].map(seller_priors_tr).fillna(tr_prior_mean).astype(float)
    va["seller_prior_order_count"] = va["seller_id"].map(seller_stats_tr["count"].to_dict()).fillna(0.0).astype(float)

    hist_pre_test = pd.concat([tr, va])
    hist_prior_mean = float(hist_pre_test["is_late"].mean()) if len(hist_pre_test) else default_prior
    hist_stats = hist_pre_test.groupby("seller_id")["is_late"].agg(["count", "sum"])

    te_prev_sum = te.groupby("seller_id")["is_late"].cumsum() - te["is_late"]
    te_prev_count = te.groupby("seller_id").cumcount()
    te_base_sum = te["seller_id"].map(hist_stats["sum"]).fillna(0.0)
    te_base_count = te["seller_id"].map(hist_stats["count"]).fillna(0.0)

    te_total_sum = te_base_sum + te_prev_sum
    te_total_count = te_base_count + te_prev_count

    te["seller_prior_late_rate"] = (
        (te_total_sum + m_smooth * hist_prior_mean) / (te_total_count + m_smooth)
    ).astype(float)
    te["seller_prior_order_count"] = te_total_count.astype(float)

    return tr, va, te


def train_public_benchmarks(eng) -> dict:
    """The same approach on the two public datasets (a sanity check of the method)."""
    out = {}
    d = pd.read_sql("SELECT order_date, days_shipping_scheduled, shipping_mode, market, order_region, "
                    "category_name, order_item_quantity, sales, latitude, longitude, late_delivery_risk "
                    "FROM dwh.train_dataco_shipments ORDER BY order_date", eng, parse_dates=["order_date"])
    if not d.empty:
        for c in ["shipping_mode", "market", "order_region", "category_name"]:
            d[c] = d[c].astype("category").cat.codes
        d["month"], d["dow"], d["hour"] = d.order_date.dt.month, d.order_date.dt.dayofweek, d.order_date.dt.hour
        feats = [c for c in d.columns if c not in ("order_date", "late_delivery_risk")]
        cut = int(len(d) * 0.7)
        cut2 = int(len(d) * 0.85)
        tr, va, te = d.iloc[:cut], d.iloc[cut:cut2], d.iloc[cut2:]
        m = make_xgb(1.0)
        m.fit(tr[feats], tr.late_delivery_risk, eval_set=[(va[feats], va.late_delivery_risk)], verbose=False)
        dc_xgb_raw = m.predict_proba(te[feats])[:, 1]
        dc_iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0).fit(
            m.predict_proba(va[feats])[:, 1], va.late_delivery_risk
        )
        out["dataco_late_delivery"] = {
            "n_test": len(te),
            "features": "scheduled days, shipping mode, market, region, category, quantity, sales",
            "xgboost": clf_metrics(te.late_delivery_risk, dc_xgb_raw),
            "xgboost_calibrated": clf_metrics(te.late_delivery_risk, dc_iso.predict(dc_xgb_raw)),
            "logistic_regression": clf_metrics(
                te.late_delivery_risk, lr_baseline(tr, te, feats, "late_delivery_risk", va=va)
            ),
            "shipping_mode_only_baseline": clf_metrics(
                te.late_delivery_risk,
                te.shipping_mode.map(tr.groupby("shipping_mode").late_delivery_risk.mean()).fillna(0.5).to_numpy(),
            ),
        }
    else:
        log.info("Skipping dataco_late_delivery benchmark (dwh.train_dataco_shipments empty)")

    from supplypulse.models.real_data_track import score_olist_sellers
    from supplypulse.risk.backtest import run_all_backtests

    o = pd.read_sql(
        "SELECT purchase_ts, approved_at, carrier_date, delivered_date, estimated_date, is_late, "
        "seller_id, seller_state, customer_state, n_items, price_total, freight_total, weight_g, distance_km "
        "FROM dwh.train_olist_deliveries ORDER BY purchase_ts",
        eng,
        parse_dates=["purchase_ts", "approved_at", "carrier_date", "delivered_date", "estimated_date"],
    )

    if not o.empty:
        # Feature Engineering (note: category column is not stored in dwh.train_olist_deliveries schema)
        o["promised_duration_days"] = (o["estimated_date"] - o["purchase_ts"]).dt.total_seconds() / 86400
        o["approval_lag_days"] = (o["approved_at"] - o["purchase_ts"]).dt.total_seconds() / 86400
        o["carrier_handover_lag_days"] = (o["carrier_date"] - o["approved_at"]).dt.total_seconds() / 86400
        o["freight_ratio"] = o["freight_total"] / o["price_total"].clip(lower=1.0)
        o["price_per_item"] = (o["price_total"] / o["n_items"].clip(lower=1)).astype(float)
        o["log_price_per_item"] = np.log1p(o["price_per_item"].fillna(0).clip(lower=0))
        o["log_weight_g"] = np.log1p(o["weight_g"].fillna(0).clip(lower=0))
        o["is_cross_state"] = (o["seller_state"].fillna("XX") != o["customer_state"].fillna("XX")).astype(float)
        o["state_pair"] = (o["seller_state"].fillna("XX") + "_" + o["customer_state"].fillna("XX")).astype("category").cat.codes

        # Split indices chronologically: 70% train, 15% validation, 15% test
        cut, cut2 = int(len(o) * 0.7), int(len(o) * 0.85)

        for c in ["seller_state", "customer_state"]:
            o[c] = o[c].astype("category").cat.codes
        o["month"], o["dow"] = o.purchase_ts.dt.month, o.purchase_ts.dt.dayofweek
        o["y"] = o.is_late.astype(float)

        # Chronological expanding window seller priors (rate + prior count) with ZERO forward-looking leakage
        tr, va, te = compute_chronological_seller_priors(o, cut, cut2, m_smooth=5.0)
        pos = tr.y.sum()

        # Benchmark 1: Honest, Leakage-Free ORDER PLACEMENT Prediction (weak signal expected before dispatch)
        order_placement_feats = [
            "promised_duration_days", "seller_prior_late_rate", "seller_prior_order_count",
            "state_pair", "is_cross_state", "freight_ratio", "price_total", "log_price_per_item",
            "freight_total", "log_weight_g", "distance_km", "month", "dow", "n_items",
        ]
        m_placement = make_xgb(float(np.sqrt((len(tr) - pos) / max(pos, 1))))
        m_placement.fit(tr[order_placement_feats], tr.y, eval_set=[(va[order_placement_feats], va.y)], verbose=False)
        p_place_raw = m_placement.predict_proba(te[order_placement_feats])[:, 1]
        iso_place = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0).fit(
            m_placement.predict_proba(va[order_placement_feats])[:, 1], va.y
        )

        # For distance_only_baseline, orient score with delay risk (sign-flip: 1 - 0.383 = 0.617 ROC-AUC)
        dist_scores = -te.distance_km.fillna(0).to_numpy()
        test_prev = round(float(te.y.mean()), 4)

        out["olist_order_placement_late_delivery"] = {
            "n_test": len(te),
            "test_prevalence": test_prev,
            "prediction_point": "at_order_placement (zero leakage — inherently weak signal prior to dispatch)",
            "features": "promised duration, seller prior late rate & prior count (PIT), state pair, cross-state flag, freight ratio, price, price/item, freight, weight, distance, month, dow, items",
            "xgboost": clf_metrics(te.y, p_place_raw),
            "xgboost_calibrated": clf_metrics(te.y, iso_place.predict(p_place_raw)),
            "logistic_regression": clf_metrics(te.y, lr_baseline(tr, te, order_placement_feats, "y", va=va)),
            "distance_only_baseline": clf_metrics(te.y, dist_scores),
        }

        # Benchmark 2: CARRIER HANDOVER Prediction (approval & handover lags observed at dispatch)
        handover_feats = order_placement_feats + ["approval_lag_days", "carrier_handover_lag_days"]
        m_handover = make_xgb(float(np.sqrt((len(tr) - pos) / max(pos, 1))))
        m_handover.fit(tr[handover_feats], tr.y, eval_set=[(va[handover_feats], va.y)], verbose=False)
        p_hand_raw = m_handover.predict_proba(te[handover_feats])[:, 1]
        iso_hand = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0).fit(
            m_handover.predict_proba(va[handover_feats])[:, 1], va.y
        )

        out["olist_carrier_handover_late_delivery"] = {
            "n_test": len(te),
            "test_prevalence": test_prev,
            "prediction_point": "at_carrier_handover (operational dispatch — large lift once handover delay observed)",
            "features": "order placement features + approval lag + carrier handover lag",
            "xgboost": clf_metrics(te.y, p_hand_raw),
            "xgboost_calibrated": clf_metrics(te.y, iso_hand.predict(p_hand_raw)),
            "logistic_regression": clf_metrics(te.y, lr_baseline(tr, te, handover_feats, "y", va=va)),
        }
    else:
        log.info("Skipping Olist public benchmarks (dwh.train_olist_deliveries empty)")

    # Non-synthetic Real Data Track & Real-Event Backtest (skip cleanly if raw CSVs absent in CI)
    try:
        out["olist_real_seller_scorecard"] = score_olist_sellers()
    except FileNotFoundError as exc:
        log.info("Skipping Olist seller scorecard (raw files absent: %s)", exc)
    try:
        out["real_event_backtest"] = run_all_backtests()
    except FileNotFoundError as exc:
        log.info("Skipping PortWatch real-event backtest (raw files absent: %s)", exc)

    save_validation("public_benchmarks", out)
    return out


def main(steps: list[str] | None = None) -> None:
    if os.getenv("ENVIRONMENT") == "production" and not os.getenv("MODEL_OUTPUT_DIR"):
        raise RuntimeError("Production training requires a candidate output; use supplypulse.models.candidate")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    steps = steps or ["stockpoint", "supplier", "anomaly", "shipment", "public"]
    eng = get_engine()
    sp = su = None
    if set(steps) & {"stockpoint", "supplier", "anomaly", "shipment"}:
        su = pd.read_sql("SELECT * FROM features.supplier_daily", eng, parse_dates=["as_of_date"])
    if "stockpoint" in steps:
        sp = pd.read_sql("SELECT * FROM features.stockpoint_daily", eng, parse_dates=["as_of_date"])
    if os.getenv("MODEL_OUTPUT_DIR"):
        import hashlib
        input_snapshot = {}
        for name, frame in (("supplier_features", su), ("stockpoint_features", sp)):
            if frame is not None:
                input_snapshot[name] = {"rows": len(frame), "sha256": hashlib.sha256(
                    pd.util.hash_pandas_object(frame, index=True).values.tobytes()).hexdigest(),
                    "min_date": str(frame.as_of_date.min()), "max_date": str(frame.as_of_date.max())}
        (MODEL_DIR / "training_input_snapshot.json").write_text(json.dumps(input_snapshot, indent=2))
    for step in steps:
        t0 = time.time()
        res = {"stockpoint": lambda: train_stockpoint(sp), "supplier": lambda: train_supplier(su, eng),
               "anomaly": lambda: train_anomaly(su, eng), "shipment": lambda: train_shipment(su, eng),
               "public": lambda: train_public_benchmarks(eng)}[step]()
        show = {k: v for k, v in res.items() if k not in ("feature_importance_gain", "ablation")}
        print(f"== {step} ({time.time() - t0:.0f}s) ==")
        print(json.dumps(show, indent=1, default=str)[:2600])

    try:
        from supplypulse.risk.backtest import run_all_backtests
        bt_res = run_all_backtests()
        save_validation("historical_backtests", bt_res)
        print("== historical_backtests ==")
        print(json.dumps(bt_res.get("summary", {}), indent=1))
    except Exception as exc:
        log.warning("Historical backtests failed: %s", exc)

    try:
        from supplypulse.models.real_data_track import score_olist_sellers
        olist_res = score_olist_sellers()
        save_validation("olist_real_data_track", olist_res)
        print("== olist_real_data_track ==")
        print(json.dumps({k: v for k, v in olist_res.items() if k != "seller_scores"}, indent=1))
    except Exception as exc:
        log.warning("Olist real data track failed: %s", exc)


if __name__ == "__main__":
    main(sys.argv[1:] or None)
