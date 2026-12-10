"""Alert parameter sweep on the VALIDATION period only.   python -m supplypulse.risk.tune

Picks the setting with the best F1 on validation among settings whose recall is at least the target
(or the best recall if none reaches it), then reports it on the untouched test period.
"""
from __future__ import annotations

import itertools
import json
import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.models.common import data_origin_and_span, resolve_split_bounds, save_validation
from supplypulse.risk.alerts import (
    AlertParams,
    add_signals,
    detect_alerts,
    evaluate,
    stockout_episodes,
    stockpoint_series,
)

log = logging.getLogger("supplypulse.tune")
RECALL_TARGET = 0.80


@dataclass
class CostTuningResult:
    optimal_threshold: float
    min_cost: float
    precision: float
    recall: float
    f1: float


def tune_cost_based_threshold(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    cost_missed_stockout: float = 2000.0,
    cost_false_alert: float = 50.0,
    thresholds: np.ndarray | None = None,
) -> CostTuningResult:
    """Find the probability threshold minimizing asymmetric financial cost (FN penalty vs FP penalty)."""
    y_t = np.asarray(y_true, dtype=int)
    y_p = np.asarray(y_prob, dtype=float)
    if thresholds is None:
        thresholds = np.linspace(0.05, 0.95, 37)

    best_thresh = 0.5
    min_cost = float("inf")
    best_prec, best_rec, best_f1 = 0.0, 0.0, 0.0

    for th in thresholds:
        pred = (y_p >= th).astype(int)
        tp = int(np.sum((pred == 1) & (y_t == 1)))
        fp = int(np.sum((pred == 1) & (y_t == 0)))
        fn = int(np.sum((pred == 0) & (y_t == 1)))

        cost = (fn * cost_missed_stockout) + (fp * cost_false_alert)
        prec = float(tp / max(tp + fp, 1e-9))
        rec = float(tp / max(tp + fn, 1e-9))
        val_f1 = float(2 * prec * rec / max(prec + rec, 1e-9))

        if cost < min_cost:
            min_cost = cost
            best_thresh = float(round(th, 3))
            best_prec = float(round(prec, 4))
            best_rec = float(round(rec, 4))
            best_f1 = float(round(val_f1, 4))

    return CostTuningResult(
        optimal_threshold=best_thresh,
        min_cost=float(min_cost),
        precision=best_prec,
        recall=best_rec,
        f1=best_f1,
    )


def windows(series: pd.DataFrame, eng=None):
    t0, span = data_origin_and_span(eng, series.as_of_date)
    bounds = resolve_split_bounds(span)
    def mk(k):
        return (t0 + pd.Timedelta(days=bounds[k][0]), t0 + pd.Timedelta(days=bounds[k][1]))
    return mk("val"), mk("test")


def f1(p, r):
    return 0.0 if not p or not r else 2 * p * r / (p + r)


def sweep(eng=None) -> dict:
    eng = eng or get_engine()
    d = add_signals(stockpoint_series(eng))
    ep = stockout_episodes(eng)
    nc = d.component_id.nunique()
    val, test = windows(d, eng)
    rows = []
    for raise_s, off, pers, ms in itertools.product([45, 50, 55, 60, 65, 70], [15, 20], [1, 2, 3], [1, 2, 3]):
        p = AlertParams(raise_s, raise_s - off, pers, 5, ms)
        a = detect_alerts(d, p)
        v = evaluate(a, ep, *val, nc)
        # Cost-based objective: missed stockouts are 40x more expensive than false alerts
        missed = v["episodes"] - v["episodes_detected_early"]
        expected_cost_inr = (missed * 150000.0) + (v["false"] * 2500.0) + (v["late"] * 35000.0)
        rows.append(dict(raise_score=raise_s, clear_score=raise_s - off, persistence_days=pers, cooldown_days=5,
                         min_signals=ms, **{f"val_{k}": v[k] for k in
                                            ("alerts", "precision", "recall", "median_lead_days",
                                             "false_alerts_per_week_per_100_components")},
                         val_f1=round(f1(v["precision"], v["recall"]), 4),
                         val_expected_cost=round(float(expected_cost_inr), 1)))
    g = pd.DataFrame(rows)
    # Primary selection: minimize expected INR operational cost subject to recall >= target
    ok = g[g.val_recall >= RECALL_TARGET]
    if len(ok):
        best = ok.sort_values("val_expected_cost", ascending=True).iloc[0]
    else:
        best = g.sort_values(["val_recall", "val_expected_cost"], ascending=[False, True]).iloc[0]
    p = AlertParams(int(best.raise_score), int(best.clear_score), int(best.persistence_days), 5, int(best.min_signals))
    a = detect_alerts(d, p)

    # Multi-threshold operating curve on untouched test holdout
    off_chosen = max(10, p.raise_score - p.clear_score)
    comp_curve = []
    for r_th in [40, 45, 50, 55, 60, 65, 70, 75]:
        p_th = AlertParams(r_th, r_th - off_chosen, p.persistence_days, p.cooldown_days, p.min_signals)
        ev_th = evaluate(detect_alerts(d, p_th), ep, *test, nc)
        m_th = ev_th["episodes"] - ev_th["episodes_detected_early"]
        cost_th = (m_th * 150000.0) + (ev_th.get("false", 0) * 2500.0) + (ev_th.get("late", 0) * 35000.0)
        comp_curve.append({
            "raise_score": r_th,
            "alerts": ev_th.get("alerts"),
            "precision": ev_th.get("precision"),
            "precision_ex_late": ev_th.get("precision_ex_late"),
            "recall": ev_th.get("recall"),
            "false_alerts_per_week": ev_th.get("false_alerts_per_week"),
            "median_lead_days": ev_th.get("median_lead_days"),
            "expected_cost_inr": round(float(cost_th), 1),
        })

    res = dict(recall_target=RECALL_TARGET, target_met_on_validation=bool(len(ok)),
               tuning_objective="inr_operational_cost_minimization",
               chosen=dict(raise_score=p.raise_score, clear_score=p.clear_score, persistence_days=p.persistence_days,
                           cooldown_days=p.cooldown_days, min_signals=p.min_signals,
                           expected_cost_inr=float(best.val_expected_cost)),
               operating_curve=comp_curve,
               validation=evaluate(a, ep, *val, nc), test=evaluate(a, ep, *test, nc),
               top5_by_val_f1=g.sort_values("val_f1", ascending=False).head(5).to_dict("records"),
               top5_by_cost=g.sort_values("val_expected_cost", ascending=True).head(5).to_dict("records"),
               n_settings_tried=len(g))
    save_validation("alert_tuning", res)

    # Supplier alert threshold tuning
    try:
        sup_tune = tune_supplier_alert_thresholds(eng)
        res["supplier_alert_tuning"] = sup_tune
    except Exception as exc:
        log.warning("Supplier alert tuning failed: %s", exc)

    return res


def supplier_policy(terms: AlertParams) -> dict:
    return {f"supplier_alert_{key}": getattr(terms, key) for key in
            ("raise_score", "clear_score", "persistence_days", "cooldown_days", "min_signals")}


def tune_supplier_alert_thresholds(eng=None) -> dict:
    """Select on earlier warning episodes, freeze the choice, then replay the later dates."""
    from tempfile import NamedTemporaryFile

    from supplypulse.risk.generate import supplier_alert_params, supplier_series
    from supplypulse.risk.supplier_warning import (
        HORIZON_DAYS,
        MIN_LEAD_DAYS,
        PRECISION_TARGET,
        RECALL_TARGET,
        meets_target,
        replay_supplier_policy,
        warning_metrics,
    )

    eng = eng or get_engine()
    series = supplier_series(eng)
    if series.empty:
        raise ValueError("Supplier tuning needs historical daily scores.")
    t0, span = data_origin_and_span(eng, series.as_of_date)
    bounds = resolve_split_bounds(span)
    val, test = [(t0 + pd.Timedelta(days=bounds[k][0]), t0 + pd.Timedelta(days=bounds[k][1]))
                 for k in ("val", "test")]
    horizon = pd.Timedelta(days=HORIZON_DAYS)
    if (val[1] + horizon >= test[0] or series.as_of_date.min() > val[0] - horizon
            or series.as_of_date.max() < test[1] or t0 + pd.Timedelta(days=span) < test[1] + horizon):
        raise ValueError("Need separate, fully observed supplier windows and 14 days of outcome follow-up.")

    directory = pd.read_sql("SELECT supplier_id, region, country_iso3, category FROM dwh.dim_supplier", eng)
    def labels(start, end):
        return pd.read_sql(text("SELECT disruption_id, entity_type, entity_id, start_date, is_false_alarm_style "
                                "FROM dwh.ground_truth_disruptions WHERE start_date BETWEEN :lo AND :hi"),
                           eng, params={"lo": start.date(), "hi": (end + horizon).date()}, parse_dates=["start_date"])

    active = supplier_alert_params()
    policies = [active]
    for raise_score, gap, persistence in itertools.product((40, 44, 48, 52, 56, 60, 64), (10, 14), (1, 2, 3)):
        policy = AlertParams(raise_score, raise_score - gap, persistence, 10, 2)
        if policy not in policies:
            policies.append(policy)

    previous = series[series.as_of_date <= val[1]]
    known = labels(*val)
    trials = [(p, warning_metrics(replay_supplier_policy(previous, p), known, directory, *val)) for p in policies]
    def rank(trial):
        p, m = trial
        return (meets_target(m), f1(m["precision"], m["recall"]), m["warned"],
                -m["other_episodes"], p == active)
    candidate, validation = max(trials, key=rank)

    later = series[series.as_of_date <= test[1]]
    outcomes = labels(*test)
    def test_result(policy):
        return warning_metrics(replay_supplier_policy(later, policy), outcomes, directory, *test)

    held_out = test_result(candidate)
    passed = meets_target(validation) and meets_target(held_out)
    report = dict(tuning_split="validation_only", tuning_objective="pre_disruption_warning",
                  targets=dict(precision=PRECISION_TARGET, recall=RECALL_TARGET,
                               min_lead_days=MIN_LEAD_DAYS, max_lead_days=HORIZON_DAYS),
                  n_settings_evaluated=len(trials), candidate=supplier_policy(candidate),
                  previous_policy=supplier_policy(active), previous_validation=trials[0][1],
                  previous_test=test_result(active) if active != candidate else held_out,
                  validation=validation, test=held_out, target_met_on_validation=meets_target(validation),
                  target_met_on_test=meets_target(held_out), chosen=supplier_policy(candidate if passed else active),
                  policy_changed=passed and candidate != active)

    if report["policy_changed"]:
        path = Path("data/models/tuned_alert_thresholds.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        values = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        values.pop("expected_cost_inr", None)
        values.update(report["chosen"])
        with NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as handle:
            pending = Path(handle.name)
            try:
                json.dump(values, handle, indent=2)
            except BaseException:
                handle.close()
                pending.unlink(missing_ok=True)
                raise
        try:
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)
    save_validation("supplier_alert_tuning", report)
    return report


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    r = sweep()
    print(json.dumps({k: r[k] for k in ("recall_target", "target_met_on_validation", "chosen", "validation", "test")},
                     indent=1, default=str))
    c = r["chosen"]
    print("\nPut these in .env:\nALERT_RAISE_SCORE={}\nALERT_CLEAR_SCORE={}\nALERT_PERSISTENCE_DAYS={}\nALERT_COOLDOWN_DAYS={}\nALERT_MIN_SIGNALS={}".format(c["raise_score"], c["clear_score"], c["persistence_days"], c["cooldown_days"], c["min_signals"]))
