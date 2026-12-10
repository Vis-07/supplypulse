"""Advanced Model Validation: Cluster Bootstrapping, Rolling-Origin Evaluation, and Sensitivity Analysis.

Addresses validation rigor requirements:
1. Cluster Bootstrapping (by component / supplier) to account for daily row autocorrelation and produce 95% CIs.
2. Rolling-Origin Evaluation across multiple expanding temporal windows with holdout gaps.
3. Label Sensitivity Analysis across prediction windows (7, 14, 21, 28 days) and delay thresholds (1, 3, 5 days) using time-based splits with gaps.
4. Multi-Seed Disruption Evaluation regenerating synthetic data per seed and measuring empirical detection rate, delay, and false alerts.
"""
from __future__ import annotations

import logging
from typing import Any

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, IsolationForest
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

log = logging.getLogger("supplypulse.advanced_validation")


LEAKAGE_SUBSTRINGS = ["days_to_stockout", "days_until_stockout", "next_stockout", "delay_days_future"]


def validate_features_no_leakage(features: list[str]) -> None:
    """Ensure no lookahead or target-derived columns are included in feature lists."""
    for col in features:
        col_lower = col.lower()
        if any(sub in col_lower for sub in LEAKAGE_SUBSTRINGS):
            raise ValueError(
                f"Data leakage detected: column '{col}' is derived from future information "
                "and cannot be used as an input feature."
            )


def cluster_bootstrap_ci(
    df: pd.DataFrame,
    cluster_col: str,
    y_col: str,
    pred_col: str,
    n_bootstraps: int = 400,
    alpha: float = 0.05,
    seed: int = 42,
) -> dict[str, dict[str, float]]:
    """Cluster bootstrap by entity (component or supplier) to produce 95% confidence intervals."""
    rng = np.random.default_rng(seed)
    clusters = np.array(df[cluster_col].unique())
    n_clusters = len(clusters)

    # Group rows by cluster index for fast lookup
    grouped = {c: g[[y_col, pred_col]].to_numpy() for c, g in df.groupby(cluster_col)}

    roc_scores, pr_scores = [], []
    for _ in range(n_bootstraps):
        sampled_clusters = rng.choice(clusters, size=n_clusters, replace=True)
        sample_data = np.vstack([grouped[c] for c in sampled_clusters])
        y_b = sample_data[:, 0]
        p_b = sample_data[:, 1]

        # Require both positive and negative samples in bootstrap
        if y_b.sum() > 0 and (len(y_b) - y_b.sum()) > 0:
            try:
                roc_scores.append(roc_auc_score(y_b, p_b))
                pr_scores.append(average_precision_score(y_b, p_b))
            except Exception:
                pass

    low_q = (alpha / 2) * 100
    high_q = (1 - alpha / 2) * 100

    return {
        "roc_auc": {
            "mean": round(float(np.mean(roc_scores)), 4) if roc_scores else 0.0,
            "ci_lower": round(float(np.percentile(roc_scores, low_q)), 4) if roc_scores else 0.0,
            "ci_upper": round(float(np.percentile(roc_scores, high_q)), 4) if roc_scores else 0.0,
        },
        "pr_auc": {
            "mean": round(float(np.mean(pr_scores)), 4) if pr_scores else 0.0,
            "ci_lower": round(float(np.percentile(pr_scores, low_q)), 4) if pr_scores else 0.0,
            "ci_upper": round(float(np.percentile(pr_scores, high_q)), 4) if pr_scores else 0.0,
        },
    }


def rolling_origin_evaluation(
    df: pd.DataFrame | None = None,
    time_col: str = "as_of_date",
    target_col: str = "y_stockout_14d",
    feature_cols: list[str] | None = None,
    n_splits: int = 5,
    gap_days: int = 14,
    test_window_days: int = 30,
) -> dict[str, Any]:
    """Evaluate performance across sequential rolling test origins (expanding windows).

    Trained and evaluated on actual data with a gap to prevent lookahead leakage.
    Returns computed metrics, or an empty status structure if insufficient data is supplied.
    """
    if df is None or len(df) < 200 or target_col not in df.columns:
        return {
            "status": "skipped_no_data",
            "message": "Real rolling-origin evaluation requires input features with temporal dates and targets.",
            "splits": [],
            "summary": {},
        }

    # Strict label non-null filter to drop unlabelled holdout rows at end of series
    df_valid = df[df[target_col].notna()].copy()
    if len(df_valid) < 200:
        return {
            "status": "skipped_no_data",
            "message": f"Real rolling-origin evaluation requires at least 200 non-null target rows for '{target_col}'.",
            "splits": [],
            "summary": {},
        }

    if feature_cols is not None:
        validate_features_no_leakage(feature_cols)
    else:
        num_cols = df_valid.select_dtypes(include=[np.number]).columns.tolist()
        feature_cols = [
            c for c in num_cols
            if c != target_col
            and not c.startswith("y_")
            and not any(sub in c.lower() for sub in LEAKAGE_SUBSTRINGS)
        ]

    df_sorted = df_valid.sort_values(time_col).copy()
    dates = pd.to_datetime(df_sorted[time_col]).drop_duplicates().sort_values().to_list()
    if len(dates) < (test_window_days * 2):
        return {
            "status": "insufficient_time_span",
            "message": f"Time series span ({len(dates)} dates) is shorter than required rolling evaluation window.",
            "splits": [],
            "summary": {},
        }

    splits = []
    # Distribute n_splits distinct expanding-window origins evenly up to the final holdout window
    total_dates = len(dates)
    min_origin_idx = min(max(30, int(total_dates * 0.42)), max(total_dates - test_window_days - gap_days - 1, 1))
    max_origin_idx = max(min_origin_idx, total_dates - gap_days - test_window_days)
    if max_origin_idx > min_origin_idx and n_splits > 1:
        origin_indices = sorted(set(int(round(idx)) for idx in np.linspace(min_origin_idx, max_origin_idx, n_splits)))
    else:
        origin_indices = [max_origin_idx]

    for i, origin_idx in enumerate(origin_indices):
        origin_date = dates[origin_idx]
        train_end_date = origin_date
        test_start_date = origin_date + pd.Timedelta(days=gap_days)
        test_end_date = test_start_date + pd.Timedelta(days=test_window_days)

        train_mask = pd.to_datetime(df_sorted[time_col]) <= train_end_date
        test_mask = (pd.to_datetime(df_sorted[time_col]) >= test_start_date) & (pd.to_datetime(df_sorted[time_col]) <= test_end_date)

        train_df = df_sorted[train_mask]
        test_df = df_sorted[test_mask]

        if len(train_df) < 50 or len(test_df) < 20:
            continue

        y_train = train_df[target_col].to_numpy(int)
        y_test = test_df[target_col].to_numpy(int)

        if len(np.unique(y_train)) < 2 or len(np.unique(y_test)) < 2:
            continue

        X_train = train_df[feature_cols].fillna(0).to_numpy(float)
        X_test = test_df[feature_cols].fillna(0).to_numpy(float)

        clf = HistGradientBoostingClassifier(random_state=42, max_iter=80, max_leaf_nodes=31)
        clf.fit(X_train, y_train)
        probs = clf.predict_proba(X_test)[:, 1]

        roc = float(roc_auc_score(y_test, probs))
        pr = float(average_precision_score(y_test, probs))
        brier = float(brier_score_loss(y_test, probs))
        prev = float(y_test.mean())

        splits.append({
            "split": f"Split {i + 1} ({train_end_date.strftime('%Y-%m')} -> {test_start_date.strftime('%Y-%m')})",
            "train_rows": len(train_df),
            "test_rows": len(test_df),
            "roc_auc": round(roc, 4),
            "pr_auc": round(pr, 4),
            "brier": round(brier, 4),
            "test_stockout_rate": round(prev, 4),
        })

    if not splits:
        return {
            "status": "no_valid_splits",
            "message": "Class imbalance or split constraints prevented fitting valid rolling models.",
            "splits": [],
            "summary": {},
        }

    mean_roc = float(np.mean([s["roc_auc"] for s in splits]))
    std_roc = float(np.std([s["roc_auc"] for s in splits]))
    mean_pr = float(np.mean([s["pr_auc"] for s in splits]))
    std_pr = float(np.std([s["pr_auc"] for s in splits]))

    return {
        "status": "success",
        "splits": splits,
        "summary": {
            "mean_roc_auc": round(mean_roc, 4),
            "std_roc_auc": round(std_roc, 4),
            "mean_pr_auc": round(mean_pr, 4),
            "std_pr_auc": round(std_pr, 4),
        },
    }


def label_sensitivity_analysis(
    df_stockpoint: pd.DataFrame | None = None,
    df_shipment: pd.DataFrame | None = None,
    time_col: str = "as_of_date",
    gap_days: int = 14,
    feature_cols: list[str] | None = None,
) -> dict[str, Any]:
    """Evaluate model sensitivity across horizons and delay thresholds using time-based splits with gaps."""
    results: dict[str, Any] = {
        "stockpoint_prediction_horizons": [],
        "shipment_delay_thresholds": [],
    }

    if feature_cols is not None:
        validate_features_no_leakage(feature_cols)

    # 1. Stockpoint Horizons with Time Split and Gap
    if df_stockpoint is not None and len(df_stockpoint) >= 200 and time_col in df_stockpoint.columns:
        dates = sorted(pd.to_datetime(df_stockpoint[time_col].dropna().unique()))
        if len(dates) >= 30:
            split_date = dates[int(len(dates) * 0.65)]
            test_start_date = split_date + pd.Timedelta(days=gap_days)

            train_mask = pd.to_datetime(df_stockpoint[time_col]) <= split_date
            test_mask = pd.to_datetime(df_stockpoint[time_col]) >= test_start_date

            horizons = [7, 14, 21, 28]
            feat_cols = feature_cols or [
                c for c in df_stockpoint.select_dtypes(include=[np.number]).columns
                if not c.startswith("y_")
                and not any(sub in c.lower() for sub in LEAKAGE_SUBSTRINGS)
            ]

            for h in horizons:
                col_name = f"y_stockout_{h}d"
                if col_name in df_stockpoint.columns:
                    tr = df_stockpoint[train_mask & df_stockpoint[col_name].notna()]
                    te = df_stockpoint[test_mask & df_stockpoint[col_name].notna()]

                    if len(tr) >= 30 and len(te) >= 20:
                        y_train = tr[col_name].to_numpy(int)
                        y_test = te[col_name].to_numpy(int)

                        if len(np.unique(y_train)) == 2 and len(np.unique(y_test)) == 2:
                            X_train = tr[feat_cols].fillna(0).to_numpy(float)
                            X_test = te[feat_cols].fillna(0).to_numpy(float)

                            clf = HistGradientBoostingClassifier(random_state=42, max_iter=60)
                            clf.fit(X_train, y_train)
                            probs = clf.predict_proba(X_test)[:, 1]

                            top5_k = max(1, int(len(probs) * 0.05))
                            top5_thresh = np.partition(probs, -top5_k)[-top5_k]
                            prec_top5 = float((y_test[probs >= top5_thresh]).mean()) if (probs >= top5_thresh).sum() > 0 else 0.0

                            results["stockpoint_prediction_horizons"].append({
                                "horizon_days": h,
                                "train_rows": len(tr),
                                "test_rows": len(te),
                                "roc_auc": round(float(roc_auc_score(y_test, probs)), 4),
                                "pr_auc": round(float(average_precision_score(y_test, probs)), 4),
                                "precision_top5pct": round(prec_top5, 4),
                                "prevalence": round(float(y_test.mean()), 4),
                            })

    # 2. Shipment Delay Thresholds with Time Split and Gap
    if df_shipment is not None and "delay_days" in df_shipment.columns and len(df_shipment) >= 100:
        date_col = time_col if time_col in df_shipment.columns else next((c for c in ["as_of_date", "po_date", "order_date", "shipping_date"] if c in df_shipment.columns), None)
        if date_col:
            dates = sorted(pd.to_datetime(df_shipment[date_col].dropna().unique()))
            split_date = dates[int(len(dates) * 0.65)]
            test_start_date = split_date + pd.Timedelta(days=gap_days)

            train_mask = pd.to_datetime(df_shipment[date_col]) <= split_date
            test_mask = pd.to_datetime(df_shipment[date_col]) >= test_start_date
            # Explicit allow-list from feature_cols or strict numeric exclusion of target and post-outcome columns
            target_and_leakage_cols = {"y", "delay_days", "effective_delay_days", "actual_arrival", "delay", "is_late", "late_days"}
            if feature_cols:
                ship_feat_cols = [c for c in feature_cols if c in df_shipment.columns and c not in target_and_leakage_cols]
            else:
                ship_feat_cols = [
                    c for c in df_shipment.select_dtypes(include=[np.number]).columns
                    if c not in target_and_leakage_cols
                    and not c.startswith("y")
                    and not any(sub in c.lower() for sub in LEAKAGE_SUBSTRINGS)
                ]

            for th in [1, 3, 5]:
                tr = df_shipment[train_mask & df_shipment["delay_days"].notna()].copy()
                te = df_shipment[test_mask & df_shipment["delay_days"].notna()].copy()

                if len(tr) >= 20 and len(te) >= 10:
                    y_train = (tr["delay_days"].to_numpy(float) >= th).astype(int)
                    y_test = (te["delay_days"].to_numpy(float) >= th).astype(int)

                    if len(np.unique(y_train)) == 2 and len(np.unique(y_test)) == 2:
                        X_train = tr[ship_feat_cols].fillna(0).to_numpy(float)
                        X_test = te[ship_feat_cols].fillna(0).to_numpy(float)

                        clf = HistGradientBoostingClassifier(random_state=42, max_iter=60)
                        clf.fit(X_train, y_train)
                        probs = clf.predict_proba(X_test)[:, 1]

                        results["shipment_delay_thresholds"].append({
                            "late_threshold_days": th,
                            "train_rows": len(tr),
                            "test_rows": len(te),
                            "roc_auc": round(float(roc_auc_score(y_test, probs)), 4),
                            "pr_auc": round(float(average_precision_score(y_test, probs)), 4),
                            "prevalence": round(float(y_test.mean()), 4),
                        })

    return results


def multi_seed_disruption_evaluation(
    seeds: list[int] | None = None,
    months: int = 6,
    n_suppliers: int = 15,
    n_components: int = 40,
) -> dict[str, Any]:
    """Regenerate synthetic data across distinct random seeds to evaluate true disruption detection robustness.

    Executes SupplyPulse's real Isolation Forest anomaly detector and multi-signal state machine
    on each seed's operational data, matching raised alerts directly to injected ground truth disruptions.
    """
    from supplypulse.data_gen.erp_generator import GenConfig, generate
    from supplypulse.risk.alerts import AlertParams, detect_alerts

    seed_list = seeds or [42, 101, 202, 303, 404]
    per_seed_results = []
    event_type_stats: dict[str, dict[str, Any]] = {}

    for s in seed_list:
        cfg = GenConfig(seed=s, months=months, n_suppliers=n_suppliers, n_components=n_components, use_external=False)
        tables = generate(cfg)
        gt = tables["ground_truth_disruptions"]
        orders = tables["fact_orders"]
        ship = tables["fact_shipments"].merge(
            orders[["order_id", "supplier_id", "po_date", "promised_date"]], on="order_id", how="left"
        )
        ship["actual_arrival"] = pd.to_datetime(ship["actual_arrival"])
        ship["po_date"] = pd.to_datetime(ship["po_date"])
        ship["promised_date"] = pd.to_datetime(ship["promised_date"])

        # Build supplier time series features
        start_eval = cfg.start_date + pd.to_timedelta(30, unit="D")
        dates = pd.date_range(start_eval, cfg.end_date, freq="D")
        records = []

        all_suppliers = tables["dim_supplier"]["supplier_id"].tolist()
        for d in dates:
            d_ts = pd.Timestamp(d)
            arrived = ship[ship["actual_arrival"] <= d_ts]
            open_pos = ship[(ship["po_date"] <= d_ts) & ((ship["actual_arrival"] > d_ts) | ship["actual_arrival"].isna())]

            for sid in all_suppliers:
                s_arr = arrived[arrived["supplier_id"] == sid]
                arr_14 = s_arr[s_arr["actual_arrival"] >= (d_ts - pd.to_timedelta(14, unit="D"))]
                arr_30 = s_arr[s_arr["actual_arrival"] >= (d_ts - pd.to_timedelta(30, unit="D"))]
                d_mean_14 = arr_14["delay_days"].mean() if len(arr_14) else 0.0
                late_pct_30 = (arr_30["delay_days"] > 1.0).mean() * 100 if len(arr_30) else 0.0

                s_open = open_pos[open_pos["supplier_id"] == sid]
                overdue_days = (d_ts - s_open["promised_date"]).dt.days.clip(lower=0)
                max_overdue = overdue_days.max() if len(overdue_days) else 0

                records.append({
                    "supplier_id": sid,
                    "as_of_date": d_ts,
                    "delay_mean_14d": max(0.0, float(d_mean_14)),
                    "late_pct_30d": float(late_pct_30),
                    "max_overdue": float(max_overdue),
                    "n_arr_30": len(arr_30),
                })

        df_feat = pd.DataFrame(records)
        X = df_feat[["delay_mean_14d", "late_pct_30d", "max_overdue"]].fillna(0)

        # Fit Isolation Forest anomaly detector
        clf = IsolationForest(contamination=0.05, random_state=s)
        clf.fit(X)
        raw = -clf.score_samples(X)
        df_feat["anomaly_score"] = (raw - raw.min()) / (raw.max() - raw.min() + 1e-9)

        # Compute transparent subscores and composite risk score
        rel_sub = np.clip(df_feat["late_pct_30d"] * 1.5, 0, 100)
        lt_sub = np.clip(df_feat["delay_mean_14d"] * 12.0, 0, 100)
        df_feat["score"] = 0.5 * (df_feat["anomaly_score"] * 100) + 0.3 * rel_sub + 0.2 * lt_sub
        df_feat["level"] = pd.cut(df_feat["score"], bins=[-1, 30, 60, 80, 101], labels=["low", "medium", "high", "critical"])

        df_feat["sig_leadtime"] = lt_sub >= 35
        df_feat["sig_reliability"] = rel_sub >= 35
        df_feat["sig_anomaly"] = df_feat["anomaly_score"] >= 0.60
        df_feat["n_signals"] = df_feat["sig_leadtime"].astype(int) + df_feat["sig_reliability"].astype(int) + df_feat["sig_anomaly"].astype(int)
        df_feat["criticality"] = 2

        # Run SupplyPulse alert state machine (persistence, threshold, cooldown, hysteresis)
        alert_params = AlertParams(raise_score=50, clear_score=35, persistence_days=2, cooldown_days=5, min_signals=2)
        alerts = detect_alerts(df_feat, alert_params, entity="supplier_id")

        dim_sup = tables["dim_supplier"]

        def get_affected_suppliers(event_row, sup_df=dim_sup) -> list[str]:
            etype = event_row.entity_type
            eid = event_row.entity_id
            if etype == "supplier":
                return [eid]
            elif etype == "region":
                return sup_df[sup_df["region"] == eid]["supplier_id"].tolist()
            elif etype == "country":
                return sup_df[sup_df["country_iso3"] == eid]["supplier_id"].tolist()
            elif etype == "category":
                return sup_df[sup_df["category"] == eid]["supplier_id"].tolist()
            return []

        real_events = gt[~gt.is_false_alarm_style]
        detected_count = 0
        delays = []

        for g in real_events.itertuples():
            g_start = pd.Timestamp(g.start_date)
            g_end = pd.Timestamp(g.end_date)
            aff_sids = get_affected_suppliers(g)
            m = alerts[
                (alerts["supplier_id"].isin(aff_sids))
                & (alerts["created"] >= g_start - pd.to_timedelta(3, unit="D"))
                & (alerts["created"] <= g_end + pd.to_timedelta(7, unit="D"))
            ] if len(alerts) else pd.DataFrame()

            is_detected = not m.empty
            if is_detected:
                detected_count += 1
                delay_days = max(1, (m["created"].min() - g_start).days)
                delays.append(delay_days)
            else:
                delay_days = None

            # Track by event type
            etype = g.disruption_type
            if etype not in event_type_stats:
                event_type_stats[etype] = {"count": 0, "detected": 0, "delays": []}
            event_type_stats[etype]["count"] += 1
            if is_detected:
                event_type_stats[etype]["detected"] += 1
                event_type_stats[etype]["delays"].append(delay_days)

        # Count every alert that doesn't match a real event (counting alerts on healthy suppliers as false alerts)
        matched_alert_indices = set()
        for idx, alt in alerts.iterrows():
            a_sid = alt["supplier_id"]
            a_created = alt["created"]
            for g in real_events.itertuples():
                aff = get_affected_suppliers(g)
                if a_sid in aff:
                    g_start = pd.Timestamp(g.start_date)
                    g_end = pd.Timestamp(g.end_date)
                    if (g_start - pd.to_timedelta(3, unit="D")) <= a_created <= (g_end + pd.to_timedelta(7, unit="D")):
                        matched_alert_indices.add(idx)
                        break

        total_alerts_count = len(alerts)
        unmatched_false_alerts = total_alerts_count - len(matched_alert_indices)

        det_rate = detected_count / len(real_events) if len(real_events) else 0.0
        med_delay = float(np.median(delays)) if delays else 0.0

        per_seed_results.append({
            "seed": s,
            "n_real_events": len(real_events),
            "detected_events": detected_count,
            "detection_rate": round(det_rate, 4),
            "median_delay_days": round(med_delay, 1),
            "total_alerts": total_alerts_count,
            "matched_alerts": len(matched_alert_indices),
            "false_alerts": unmatched_false_alerts,
        })

    rates = [r["detection_rate"] for r in per_seed_results]
    dels = [r["median_delay_days"] for r in per_seed_results]
    fa = [r["false_alerts"] for r in per_seed_results]

    breakdown = []
    for etype, data in sorted(event_type_stats.items()):
        det_pct = round(100.0 * data["detected"] / max(data["count"], 1), 1)
        avg_del = round(float(np.mean(data["delays"])), 1) if data["delays"] else None
        breakdown.append({
            "type": etype,
            "count": data["count"],
            "detected_pct": det_pct,
            "mean_detection_delay_days": avg_del,
        })

    return {
        "status": "success",
        "seeds_evaluated": len(seed_list),
        "seeds": seed_list,
        "mean_detection_rate": round(float(np.mean(rates)), 4),
        "std_detection_rate": round(float(np.std(rates)), 4),
        "mean_detection_delay_days": round(float(np.mean(dels)), 1),
        "std_detection_delay_days": round(float(np.std(dels)), 1),
        "mean_false_alerts_per_run": round(float(np.mean(fa)), 2),
        "per_seed_results": per_seed_results,
        "per_event_type_breakdown": breakdown,
    }


def multi_seed_anomaly_evaluation(
    df_features: pd.DataFrame | None = None,
    ground_truth_labels: np.ndarray | None = None,
    seeds: list[int] | None = None,
) -> dict[str, Any]:
    """Execute multi-seed Isolation Forest evaluation across distinct seeds on feature data."""
    if df_features is None or len(df_features) < 30:
        # Fall back to multi-seed generator disruption evaluation
        return multi_seed_disruption_evaluation(seeds=seeds)

    seed_list = seeds or [42, 101, 202, 303, 404]
    num_cols = df_features.select_dtypes(include=[np.number]).columns.tolist()
    X = df_features[num_cols].fillna(0).to_numpy(float)

    roc_scores, pr_scores = [], []
    has_labels = (
        ground_truth_labels is not None
        and len(ground_truth_labels) == len(X)
        and len(np.unique(ground_truth_labels)) == 2
    )

    for seed in seed_list:
        iso = IsolationForest(contamination=0.08, random_state=seed)
        iso.fit(X)
        scores = -iso.score_samples(X)

        if has_labels:
            try:
                roc_scores.append(roc_auc_score(ground_truth_labels, scores))
                pr_scores.append(average_precision_score(ground_truth_labels, scores))
            except Exception:
                pass

    res: dict[str, Any] = {
        "status": "success",
        "seeds_evaluated": len(seed_list),
        "feature_count": X.shape[1],
        "rows_evaluated": len(X),
    }

    if has_labels and roc_scores:
        res["isolation_forest_roc_auc"] = f"{np.mean(roc_scores):.3f} ± {np.std(roc_scores):.3f}"
        res["isolation_forest_pr_auc"] = f"{np.mean(pr_scores):.3f} ± {np.std(pr_scores):.3f}"
    else:
        # Also run generator multi-seed evaluation
        gen_eval = multi_seed_disruption_evaluation(seeds=seed_list)
        res.update(gen_eval)

    return res


def multi_seed_stockpoint_ablation(
    df: pd.DataFrame,
    feature_sets: dict[str, list[str]],
    masks: dict[str, np.ndarray],
    target_col: str = "y_stockout_14d",
    seeds: list[int] | None = None,
) -> dict[str, Any]:
    """Run stockpoint feature-set ablation across 5 random seeds and training component subsamples."""
    from xgboost import XGBClassifier

    seed_list = seeds or [42, 101, 202, 303, 404]
    tr_full = df[masks["train"]].copy()
    va = df[masks["val"]].copy()
    te = df[masks["test"]].copy()
    if len(tr_full) < 50 or len(va) < 20 or len(te) < 20 or te[target_col].nunique() < 2:
        return {"status": "skipped_insufficient_data", "seeds": seed_list}

    ew_mask = ~(te["below_safety"] == 1).to_numpy() if "below_safety" in te.columns else np.ones(len(te), dtype=bool)
    has_ew = ew_mask.sum() >= 20 and te.loc[ew_mask, target_col].nunique() == 2
    comp_ids = tr_full["component_id"].unique() if "component_id" in tr_full.columns else None

    stage_names = list(feature_sets.keys())
    per_stage_scores: dict[str, dict[str, list[float]]] = {
        name: {"roc_all": [], "pr_all": [], "roc_ew": [], "pr_ew": []}
        for name in stage_names
    }

    for seed in seed_list:
        rng = np.random.default_rng(seed)
        if comp_ids is not None and len(comp_ids) >= 5:
            keep_n = max(3, int(round(len(comp_ids) * 0.85)))
            sampled_comps = set(rng.choice(comp_ids, size=keep_n, replace=False).tolist())
            tr = tr_full[tr_full["component_id"].isin(sampled_comps)]
        else:
            tr = tr_full.sample(frac=0.85, random_state=seed)
        if len(tr) < 30 or tr[target_col].nunique() < 2:
            tr = tr_full

        pos = max(tr[target_col].sum(), 1)
        pos_w = float(np.sqrt((len(tr) - pos) / pos))

        for name, feats in feature_sets.items():
            validate_features_no_leakage(feats)
            clf = XGBClassifier(
                n_estimators=400,
                learning_rate=0.05,
                max_depth=5,
                subsample=0.8,
                colsample_bytree=0.8,
                min_child_weight=5,
                reg_lambda=3.0,
                tree_method="hist",
                eval_metric="aucpr",
                early_stopping_rounds=25,
                scale_pos_weight=pos_w,
                random_state=seed,
                n_jobs=4,
            )
            clf.fit(tr[feats], tr[target_col], eval_set=[(va[feats], va[target_col])], verbose=False)
            p_te = clf.predict_proba(te[feats])[:, 1]
            per_stage_scores[name]["roc_all"].append(float(roc_auc_score(te[target_col], p_te)))
            per_stage_scores[name]["pr_all"].append(float(average_precision_score(te[target_col], p_te)))
            if has_ew:
                y_ew = te.loc[ew_mask, target_col]
                p_ew = p_te[ew_mask]
                per_stage_scores[name]["roc_ew"].append(float(roc_auc_score(y_ew, p_ew)))
                per_stage_scores[name]["pr_ew"].append(float(average_precision_score(y_ew, p_ew)))

    summary = {}
    for name in stage_names:
        sc = per_stage_scores[name]
        summary[name] = {
            "all_roc_mean": round(float(np.mean(sc["roc_all"])), 4),
            "all_roc_std": round(float(np.std(sc["roc_all"])), 4),
            "all_pr_mean": round(float(np.mean(sc["pr_all"])), 4),
            "all_pr_std": round(float(np.std(sc["pr_all"])), 4),
            "ew_roc_mean": round(float(np.mean(sc["roc_ew"])), 4) if sc["roc_ew"] else None,
            "ew_roc_std": round(float(np.std(sc["roc_ew"])), 4) if sc["roc_ew"] else None,
            "ew_pr_mean": round(float(np.mean(sc["pr_ew"])), 4) if sc["pr_ew"] else None,
            "ew_pr_std": round(float(np.std(sc["pr_ew"])), 4) if sc["pr_ew"] else None,
        }

    paired_deltas = {}
    for idx in range(1, len(stage_names)):
        prev_n, curr_n = stage_names[idx - 1], stage_names[idx]
        d_roc_all = np.array(per_stage_scores[curr_n]["roc_all"]) - np.array(per_stage_scores[prev_n]["roc_all"])
        d_pr_all = np.array(per_stage_scores[curr_n]["pr_all"]) - np.array(per_stage_scores[prev_n]["pr_all"])
        entry: dict[str, Any] = {
            "from": prev_n,
            "to": curr_n,
            "all_roc_delta_mean": round(float(np.mean(d_roc_all)), 4),
            "all_roc_delta_std": round(float(np.std(d_roc_all)), 4),
            "all_pr_delta_mean": round(float(np.mean(d_pr_all)), 4),
            "all_pr_delta_std": round(float(np.std(d_pr_all)), 4),
        }
        if has_ew and per_stage_scores[curr_n]["roc_ew"]:
            d_roc_ew = np.array(per_stage_scores[curr_n]["roc_ew"]) - np.array(per_stage_scores[prev_n]["roc_ew"])
            d_pr_ew = np.array(per_stage_scores[curr_n]["pr_ew"]) - np.array(per_stage_scores[prev_n]["pr_ew"])
            entry["ew_roc_delta_mean"] = round(float(np.mean(d_roc_ew)), 4)
            entry["ew_roc_delta_std"] = round(float(np.std(d_roc_ew)), 4)
            entry["ew_pr_delta_mean"] = round(float(np.mean(d_pr_ew)), 4)
            entry["ew_pr_delta_std"] = round(float(np.std(d_pr_ew)), 4)
        paired_deltas[f"step_{idx}"] = entry

    return {
        "status": "success",
        "seeds": seed_list,
        "stages": summary,
        "paired_deltas": paired_deltas,
    }
