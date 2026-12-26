"""Create alerts + evidence in the database and measure alert quality.   python -m supplypulse.risk.generate"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict, replace

import pandas as pd
from sqlalchemy import text

from supplypulse.config import get_settings
from supplypulse.db import get_connection, get_engine
from supplypulse.ingestion.common import copy_df
from supplypulse.models.common import data_origin_and_span, resolve_split_bounds, save_validation
from supplypulse.risk.alerts import (
    AlertParams,
    add_signals,
    coalesce_alert_episodes,
    detect_alerts,
    evaluate,
    stockout_episodes,
    stockpoint_series,
)
from supplypulse.risk.evidence import EvidenceBuilder
from supplypulse.risk.interventions import InterventionQuote, Receipt
from supplypulse.risk.planning_context import component_context, stock_plan, supplier_context
from supplypulse.risk.prescriptive import calculate_expected_loss, generate_prescriptive_actions
from supplypulse.risk.receipts import outstanding_receipts, receipt_plan_history
from supplypulse.risk.supplier_warning import affected_suppliers

log = logging.getLogger("supplypulse.generate")


def supplier_series(eng) -> pd.DataFrame:
    d = pd.read_sql(
        "SELECT supplier_id, as_of_date, score, level, reliability_sub, leadtime_sub, event_sub, weather_sub, "
        "port_sub, ml_disruption_prob, anomaly_score, model_version, scoring_run_id FROM serving.risk_scores_supplier",
        eng, parse_dates=["as_of_date"])
    # Require confirmed multi-signal evidence + ML/anomaly corroboration for supplier alerts:
    has_external = (d.event_sub >= 45) | (d.weather_sub >= 66) | (d.port_sub >= 48)
    has_ml = d.ml_disruption_prob >= 0.38
    has_rel_decay = d.reliability_sub >= 48
    ml_or_anom_confirm = (d.ml_disruption_prob >= 0.32) | (d.anomaly_score >= 0.96)

    sig = {
        # Lead time spike confirmed by reliability deterioration or external/ML signals
        "leadtime": (d.leadtime_sub >= 52) & (has_rel_decay | has_external | has_ml),
        "reliability": (d.reliability_sub >= 50) & ml_or_anom_confirm,
        "external": has_external & ml_or_anom_confirm,
        "ml": has_ml,
        "anomaly": (d.anomaly_score >= 0.98) & (d.score >= 48),
    }
    for k, v in sig.items():
        d[f"sig_{k}"] = v
    cols = [c for c in d.columns if c.startswith("sig_")]
    d["n_signals"] = d[cols].sum(axis=1)
    d["signals"] = d[cols].apply(lambda r: ",".join(c[4:] for c in cols if r[c]), axis=1)
    d["criticality"] = 2
    return d.sort_values(["supplier_id", "as_of_date"]).reset_index(drop=True)


def evaluate_supplier_alerts(alerts: pd.DataFrame, eng, t0: pd.Timestamp, eval_period: str | None = None) -> dict:
    """Evaluate supplier alert performance against ground truth disruptions.

    Distinguishes:
    - Early Warning Detection: Alert created strictly BEFORE disruption start (up to 30 days prior).
    - Event Monitoring Detection: Alert created during or shortly after disruption (-3d to +7d).
    - Actionable Precision: Alerts with High/Critical severity matching an active disruption.
    - False Alerts per Supplier per Week over the evaluated timeline.
    """
    gt = pd.read_sql("SELECT disruption_id, disruption_type, entity_type, entity_id, start_date, end_date, is_false_alarm_style "
                     "FROM dwh.ground_truth_disruptions", eng,
                     parse_dates=["start_date", "end_date"])
    dim_sup = pd.read_sql("SELECT supplier_id, country_iso3, region, category FROM dwh.dim_supplier", eng)
    n_suppliers = max(dim_sup.supplier_id.nunique(), 1)

    _, span = data_origin_and_span(eng, alerts["created"] if len(alerts) and "created" in alerts.columns else None)
    bounds = resolve_split_bounds(span)
    ev_list = []
    for g in gt.itertuples():
        day0 = (g.start_date - t0).days
        period = "train" if day0 < bounds["val"][0] else ("val" if day0 < bounds["test"][0] else "test")
        ev_list.append((g, period))

    # Filter evaluation to specific period if requested (e.g. "val" or "test")
    val_start = None
    val_end = None
    lookback_start = None
    if eval_period in ("val", "test", "train"):
        ev_list = [(g, p) for g, p in ev_list if p == eval_period]
        if len(alerts) and "created" in alerts.columns:
            val_start = t0 + pd.Timedelta(days=bounds[eval_period][0])
            val_end = t0 + pd.Timedelta(days=bounds[eval_period][1])
            # Include 14-day early warning lookback so pre-boundary early warnings are evaluated
            lookback_start = val_start - pd.Timedelta(days=14)
            alerts = alerts[(alerts.created >= lookback_start) & (alerts.created <= val_end)]

    rows = []
    for g, period in ev_list:
        aff_sids = affected_suppliers(g, dim_sup)
        # All alerts matching this supplier in disruption window
        a_window = alerts[(alerts.supplier_id.isin(aff_sids)) &
                          (alerts.created >= g.start_date - pd.Timedelta(days=3)) &
                          (alerts.created <= g.end_date + pd.Timedelta(days=7))] if len(alerts) else pd.DataFrame()
        # Early warning alerts created strictly before start date (standardized 14-day lookback)
        a_early = alerts[(alerts.supplier_id.isin(aff_sids)) &
                         (alerts.created < g.start_date) &
                         (alerts.created >= g.start_date - pd.Timedelta(days=14))] if len(alerts) else pd.DataFrame()

        first_early = a_early.created.min() if len(a_early) else pd.NaT
        first_window = a_window.created.min() if len(a_window) else pd.NaT

        rows.append(dict(
            id=g.disruption_id,
            type=g.disruption_type,
            entity_type=g.entity_type,
            entity_id=g.entity_id,
            start=str(g.start_date.date()),
            false_alarm_style=bool(g.is_false_alarm_style),
            period=period,
            alerted=bool(len(a_window)),
            early_alerted=bool(len(a_early)),
            days_advance_notice=None if pd.isna(first_early) else int((g.start_date - first_early).days),
            days_to_first_alert=None if pd.isna(first_window) else int((first_window - g.start_date).days),
        ))

    ev = pd.DataFrame(rows) if rows else pd.DataFrame(columns=["id", "false_alarm_style", "alerted", "early_alerted", "period"])
    real = ev[~ev.false_alarm_style] if len(ev) else ev
    out = dict(events=rows, eval_period=eval_period or "all")

    if eval_period in ("val", "test", "train"):
        out["detection_rate"] = round(float(real.alerted.mean()), 3) if len(real) else 0.0
        out["early_warning_detection_rate"] = round(float(real.early_alerted.mean()), 3) if len(real) else 0.0
        out["n_real_events"] = int(len(real))
        out["detection_rate_validation_and_test"] = out["detection_rate"]
    else:
        for name, sub in (("all_periods", real), ("validation_and_test", real[real.period != "train"])):
            out[f"detection_rate_{name}"] = round(float(sub.alerted.mean()), 3) if len(sub) else None
            out[f"early_warning_detection_rate_{name}"] = round(float(sub.early_alerted.mean()), 3) if len(sub) else None
            out[f"n_real_events_{name}"] = int(len(sub))

    fa = ev[ev.false_alarm_style] if len(ev) else ev
    out["false_alarm_events_that_triggered_alert"] = f"{int(fa.alerted.sum())} of {len(fa)}" if len(fa) else "0 of 0"
    det = real[real.alerted].days_to_first_alert.dropna() if len(real) and "days_to_first_alert" in real.columns else pd.Series()
    out["median_days_from_event_start_to_alert"] = float(det.median()) if len(det) else None
    adv = real[real.early_alerted].days_advance_notice.dropna() if len(real) and "days_advance_notice" in real.columns else pd.Series()
    out["median_days_advance_warning"] = float(adv.median()) if len(adv) else None

    # Calculate overall alert precision strictly restricted to the evaluated period's ground truth
    period_gt_real = [g for g, _ in ev_list if not g.is_false_alarm_style] if eval_period in ("val", "test", "train") else [g for g in gt[~gt.is_false_alarm_style].itertuples()]

    matched_alert_indices = set()
    actionable_matched_indices = set()
    for idx, alt in alerts.iterrows():
        a_sid = alt["supplier_id"]
        a_created = alt["created"]
        is_actionable = alt.get("new_level") in ("high", "critical")
        for g in period_gt_real:
            aff = affected_suppliers(g, dim_sup)
            if a_sid in aff:
                if (g.start_date - pd.Timedelta(days=14)) <= a_created <= (g.end_date + pd.Timedelta(days=7)):
                    matched_alert_indices.add(idx)
                    if is_actionable:
                        actionable_matched_indices.add(idx)
                    break

    # Alerts evaluated for precision: in-period alerts, plus early warnings that matched period events
    eval_alert_indices = []
    for idx, alt in alerts.iterrows():
        a_created = alt["created"]
        is_in_period = (val_start <= a_created <= val_end) if (val_start and val_end) else True
        is_matched_early = (idx in matched_alert_indices)
        if is_in_period or is_matched_early:
            eval_alert_indices.append(idx)

    total_alerts = len(eval_alert_indices)
    matched_count = len(matched_alert_indices.intersection(eval_alert_indices))
    false_count = total_alerts - matched_count
    weeks = 1.0
    if total_alerts and alerts.loc[eval_alert_indices, "created"].notna().any():
        sub_created = alerts.loc[eval_alert_indices, "created"]
        span_days = max(1.0, (sub_created.max() - sub_created.min()).days)
        weeks = max(span_days / 7.0, 1.0)

    # Classify actionable disruption alerts vs informational warnings
    actionable_count = int((alerts.loc[eval_alert_indices, "new_level"].isin(["high", "critical"])).sum()) if total_alerts and "new_level" in alerts.columns else 0
    actionable_matched_count = len(actionable_matched_indices.intersection(eval_alert_indices))
    warning_count = total_alerts - actionable_count

    # Active-disruption-window precision (strictly alerts issued inside any real disruption period)
    win_indices = []
    for idx in eval_alert_indices:
        a_created = alerts.loc[idx, "created"]
        if any(g.start_date <= a_created <= g.end_date for g in period_gt_real):
            win_indices.append(idx)
    win_total = len(win_indices)
    win_matched = len(matched_alert_indices.intersection(win_indices))
    win_act_indices = [
        idx for idx in win_indices
        if ("new_level" in alerts.columns and alerts.loc[idx, "new_level"] in ("high", "critical"))
    ]
    win_act_total = len(win_act_indices)
    win_act_matched = len(actionable_matched_indices.intersection(win_act_indices))

    out["total_supplier_alerts"] = total_alerts
    out["alerts_matching_disruption"] = matched_count
    out["actionable_disruption_alerts"] = actionable_count
    out["actionable_alerts_matching_disruption"] = actionable_matched_count
    out["informational_warnings"] = warning_count
    out["supplier_alert_precision"] = round(matched_count / max(total_alerts, 1), 3)
    out["actionable_supplier_alert_precision"] = round(actionable_matched_count / max(actionable_count, 1), 3)
    out["disruption_window_alerts"] = win_total
    out["disruption_window_matched_alerts"] = win_matched
    out["disruption_window_precision"] = round(win_matched / max(win_total, 1), 3) if win_total else None
    out["disruption_window_actionable_alerts"] = win_act_total
    out["disruption_window_actionable_matched_alerts"] = win_act_matched
    out["disruption_window_actionable_precision"] = round(win_act_matched / max(win_act_total, 1), 3) if win_act_total else None
    out["false_alerts_per_supplier_per_week"] = round(false_count / (n_suppliers * weeks), 4)

    return out


def _backup(sup: pd.DataFrame, sid: str) -> str | None:
    backup = sup.backup_supplier_id.get(sid)
    return None if pd.isna(backup) else backup


def _component_economics(eng, s, unit_cost, criticality, backup, schedule=None):
    inputs = (unit_cost, s.on_hand, s.avg_daily_usage, s.p_stockout_14d)
    if (any(pd.isna(x) or not math.isfinite(x) or x < 0 for x in inputs)
            or s.p_stockout_14d > 1 or criticality not in ("A", "B", "C")):
        return "Confirm missing stockpoint or costing inputs before comparing interventions.", None, []
    as_of = pd.Timestamp(s.created).date()
    params = {"component_id": s.component_id, "warehouse_id": s.warehouse_id}
    if schedule is None:
        schedule = outstanding_receipts(eng, as_of, **params)
    plan = stock_plan(as_of, s.on_hand, s.avg_daily_usage, schedule)
    moving = pd.read_sql(text("""SELECT alert_id,units,eta FROM dwh.factory_allocations
        WHERE component_id=:component_id AND destination=:warehouse_id AND kind='transfer_buffer_stock'
        AND dispatched_on<=:as_of AND (received_on IS NULL OR received_on>:as_of)"""),
        eng, params={**params, "as_of": as_of})
    if not moving.empty:
        plan = replace(plan, receipts=plan.receipts + tuple(
            Receipt(f"TRANSFER-{r.alert_id}", None, r.units, r.eta) for r in moving.itertuples()))
    offers = pd.read_sql(text("""
        SELECT quote_id, action_type, source_id, order_id, shipment_id, available_units,
               revised_eta, fixed_cost, unit_premium
          FROM dwh.available_interventions
         WHERE component_id=:component_id AND warehouse_id=:warehouse_id
           AND quoted_on <= :as_of AND valid_until >= :as_of AND revised_eta > :as_of AND available_units>0
    """), eng, params={**params, "as_of": as_of})
    if offers.quote_id.str.startswith("SIMQ-").any():
        from supplypulse.streaming.quotes import enabled
        if not enabled():
            offers = offers[~offers.quote_id.str.startswith("SIMQ-")]
        else:
            backup = next((r.source_id for r in offers.itertuples()
                           if r.quote_id.startswith("SIMQ-") and r.action_type=="switch_backup_supplier"), None)
    quotes = tuple(InterventionQuote(**r) for r in offers.to_dict("records"))
    loss = calculate_expected_loss(s.p_stockout_14d, plan.avg_daily_usage, plan.on_hand, unit_cost, criticality, plan=plan)
    actions = generate_prescriptive_actions(loss["expected_loss_inr"], loss["units_short"], unit_cost, backup, criticality,
                                           s.p_stockout_14d, plan=plan, quotes=quotes)
    best = next(action for action in actions if action.is_recommended)
    return best.description, loss["expected_loss_inr"], [asdict(action) for action in actions]


def supplier_alert_params() -> AlertParams:
    from pathlib import Path

    st = get_settings()
    path = Path("data/models/tuned_alert_thresholds.json")
    tuned = {}
    if path.is_file():
        try:
            values = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(values, dict):
                tuned = values
        except (OSError, ValueError) as exc:
            log.warning("Cannot read supplier thresholds: %s", exc)
    fields = ("raise_score", "clear_score", "persistence_days", "cooldown_days", "min_signals")
    return AlertParams(**{field: tuned.get(f"supplier_alert_{field}", getattr(st, f"supplier_alert_{field}"))
                          for field in fields})


def resolve_recovered(cur, component_policy=None, supplier_policy=None):
    """Reconcile existing open alerts even when their opening date fell out of replay history."""
    policies = (("component", component_policy or AlertParams.from_settings()),
                ("supplier", supplier_policy or supplier_alert_params()))
    closed = 0
    for kind, policy in policies:
        # A daily score is unique per supplier or component/warehouse. Require
        # every day after issuance in the trailing window to be below threshold.
        source = ("serving.risk_scores_stockpoint r WHERE r.component_id=a.entity_id AND r.warehouse_id=a.warehouse_id"
                  if kind == "component" else "serving.risk_scores_supplier r WHERE r.supplier_id=a.entity_id")
        cur.execute(f"""
            WITH snapshot AS (SELECT max(date) AS day FROM dwh.fact_inventory_daily),
            recovered AS (
                UPDATE serving.alerts a SET status='resolved', resolved_at=snapshot.day, snoozed_until=NULL
                FROM snapshot
                WHERE a.status IN ('open','acknowledged','snoozed') AND NOT a.is_shadow AND a.entity_type=%(kind)s
                  AND a.as_of_date <= snapshot.day - %(days)s
                  AND (SELECT count(DISTINCT r.as_of_date) FROM {source}
                       AND r.as_of_date > snapshot.day - %(days)s AND r.as_of_date <= snapshot.day
                       AND r.score >= 0 AND r.score < %(threshold)s) = %(days)s
                RETURNING a.alert_id, a.resolved_at
            )
            INSERT INTO serving.audit_log(user_name, action, alert_id, details)
            SELECT 'system','auto_resolve',alert_id,
                   jsonb_build_object('clear_score',%(threshold)s,'clear_days',%(days)s,'as_of',resolved_at)
            FROM recovered
        """, {"kind": kind, "days": policy.clear_days, "threshold": policy.clear_score})
        closed += cur.rowcount
    return closed


def generate(params: AlertParams | None = None) -> dict:
    eng = get_engine()
    p = params or AlertParams.from_settings()
    d = add_signals(stockpoint_series(eng))
    comp_alerts = detect_alerts(d, p)
    sd = supplier_series(eng)
    sp_params = supplier_alert_params()
    raw_sup_alerts = detect_alerts(sd, sp_params, entity="supplier_id")
    sup_alerts = coalesce_alert_episodes(raw_sup_alerts, entity="supplier_id", merge_gap_days=14, issuance_snapshot=True)
    sup = pd.read_sql("SELECT supplier_id, backup_supplier_id FROM dwh.dim_supplier", eng).set_index("supplier_id")
    t0, span = data_origin_and_span(eng, d.as_of_date)
    bounds = resolve_split_bounds(span)

    # ---- quality vs reality ----
    ep = stockout_episodes(eng)
    nc = d.component_id.nunique()
    win = {k: (t0 + pd.Timedelta(days=a), t0 + pd.Timedelta(days=b)) for k, (a, b) in bounds.items()}
    sup_eval = evaluate_supplier_alerts(sup_alerts, eng, t0)
    sup_eval["raw_alerts_before_coalescing"] = int(len(raw_sup_alerts))
    sup_eval["coalesced_episodes"] = int(len(sup_alerts))
    quality = {"params": p.__dict__,
               "supplier_params": sp_params.__dict__,
               "component_alerts_validation": evaluate(comp_alerts, ep, *win["val"], nc),
               "component_alerts_test": evaluate(comp_alerts, ep, *win["test"], nc),
               "supplier_alerts": sup_eval,
               "alerts_created": dict(component=len(comp_alerts), supplier=len(sup_alerts), supplier_raw=len(raw_sup_alerts))}
    save_validation("alert_quality", quality)

    quality.update(issue_detected_alerts(eng, comp_alerts, sup_alerts, sup))
    with eng.begin() as conn:
        with conn.connection.cursor() as cur:
            quality["recovered"] = resolve_recovered(cur, p, sp_params)
    return quality


def issue_detected_alerts(eng, comp_alerts, sup_alerts, sup, *, connection=None):
    """Build evidence and persist detected alerts, optionally in a caller's transaction."""
    from supplypulse.models.score import Models

    eb = EvidenceBuilder(eng, Models())
    eb.precompute_shap(comp_alerts)
    rows, ev_rows = [], []
    allal = []
    comp_meta = pd.read_sql("SELECT component_id, criticality, unit_cost FROM dwh.dim_component", eng).set_index("component_id")
    # Resolve revisions once per replay. All alerts issued on a date see the same lots and inventory.
    days = sorted({pd.Timestamp(v).date() for v in [*comp_alerts.created, *sup_alerts.created]})
    if days:
        plan = receipt_plan_history(eng, days[0], days[-1])
        plans_by_day = plan.groupby("date").indices
        inventories = pd.read_sql(text("""
            SELECT i.date,i.component_id,i.warehouse_id,i.on_hand,i.avg_daily_usage,i.batch_id,c.unit_cost
              FROM dwh.fact_inventory_daily i JOIN dwh.dim_component c USING (component_id)
             WHERE i.date=ANY(CAST(:days AS date[]))"""), eng, params={"days": days})
        inventories_by_day = inventories.groupby("date").indices
        inventory_batches = inventories.set_index(["date", "component_id", "warehouse_id"]).batch_id

    for a in comp_alerts.itertuples(index=False):
        s = pd.Series(a._asdict())
        cid = s.component_id
        crit = comp_meta.loc[cid, "criticality"] if cid in comp_meta.index else None
        ucost = comp_meta.loc[cid, "unit_cost"] if cid in comp_meta.index else None
        backup = _backup(sup, s.primary_supplier_id)
        day = pd.Timestamp(s.created).date()
        daily = plan.iloc[plans_by_day.get(pd.Timestamp(day), [])]
        schedule = daily[(daily.component_id == cid) & (daily.warehouse_id == s.warehouse_id)]
        context = component_context(day, s.on_hand, s.avg_daily_usage, schedule)
        inventory_batch = inventory_batches.get((day, cid, s.warehouse_id))
        if pd.notna(inventory_batch):
            context["source_batches"] = sorted({*context["source_batches"], str(inventory_batch)})
        if "emergency_cover" in str(s.signals).split(","):
            context["emergency_cover"] = True
        context["gap_days_before_streak"] = int(s.get("gap_days_before_streak", 0))
        action, loss, options = _component_economics(eng, s, ucost, crit, backup, schedule)
        allal.append(("component", s.component_id, s, action, loss, options, context, eb.component_evidence(s, schedule)))

    for a in sup_alerts.itertuples(index=False):
        s = pd.Series(a._asdict())
        backup = _backup(sup, s.supplier_id)
        day = pd.Timestamp(s.created).date()
        daily = plan.iloc[plans_by_day.get(pd.Timestamp(day), [])]
        inventory = inventories.iloc[inventories_by_day.get(day, [])]
        context, est_loss = supplier_context(day, s.supplier_id, daily, inventory)
        txt = ("Review the supplier's open orders and confirm delivery dates; qualify backup supplier "
               f"{backup or 'n/a'} if delays continue.")
        allal.append(("supplier", s.supplier_id, s, txt, est_loss, [], context, eb.supplier_evidence(s)))

    allal.sort(key=lambda x: (pd.Timestamp(x[2].created), x[0], x[1]))

    # Local IDs join evidence to rows until the database assigns each durable natural key.
    for aid, (etype, eid, s, action, loss_val, opt_json, context, items) in enumerate(allal, 1):
        context["model_version"] = s.model_version if pd.notna(s.model_version) else None
        context["scoring_run_id"] = str(s.scoring_run_id) if pd.notna(s.scoring_run_id) else None
        resolved = pd.notna(s.resolved)
        alert_status = "resolved" if resolved else "open"
        alert_resolved_at = pd.Timestamp(s.resolved) if resolved else None
        row_dict = dict(
            alert_id=aid, entity_type=etype, entity_id=eid, created_at=pd.Timestamp(s.created), prev_level=s.prev_level,
            new_level=s.new_level, score=round(float(s.score), 1), priority=round(float(s.priority), 1),
            planning_context=json.dumps(context),
            expected_loss=round(float(loss_val), 2) if loss_val is not None else None,
            tti_days=None if etype == "supplier" else round(float(s.cover_days), 1),
            status=alert_status,
            assigned_owner=None if alert_status == "open" else "operator",
            recommended_action=action,
            prescriptive_action_options=json.dumps(opt_json) if opt_json else None,
            backup_supplier_id=_backup(sup, s.primary_supplier_id if etype == "component" else s.supplier_id),
            resolved_at=alert_resolved_at,
            warehouse_id=s.get("warehouse_id") if etype == "component" else None,
            driver_supplier_id=s.primary_supplier_id if etype == "component" else s.supplier_id,
            confirmed_signals=s.signals, as_of_date=pd.Timestamp(s.created))
        rows.append(row_dict)


        for it in items:
            ev_rows.append(dict(alert_id=aid, event_time=pd.Timestamp(it["event_time"]), signal_type=it["signal_type"],
                                description=it["description"], value=it["value"], baseline=it["baseline"],
                                change_pct=it["change_pct"], source=it["source"], contribution=it["contribution"],
                                raw_shap=it.get("raw_shap"), explanation_scale=it.get("explanation_scale")))
    ev = pd.DataFrame(ev_rows)

    persist_alert_batch(rows, ev, connection=connection)
    return {"open_alerts_now": sum(row["status"] == "open" for row in rows), "evidence_rows": len(ev)}



def persist_alert_batch(rows, ev, connection=None):
    """Commit alerts, evidence and notification jobs atomically."""
    from supplypulse.risk.outbox import enqueue
    conn = connection if connection is not None else get_connection()
    try:
        with conn.cursor() as cur:
            id_map = {}
            # DB sequence and natural-key uniqueness serialize concurrent reruns.
            for r in rows:
                r.setdefault("planning_context", None)
                cur.execute("""
                    INSERT INTO serving.alerts (
                        entity_type, entity_id, warehouse_id, driver_supplier_id,
                        as_of_date, created_at, prev_level, new_level, score, priority,
                        expected_loss, tti_days, status, assigned_owner, confirmed_signals,
                        recommended_action, prescriptive_action_options, backup_supplier_id, resolved_at, planning_context
                    ) VALUES (
                        %(entity_type)s, %(entity_id)s, %(warehouse_id)s, %(driver_supplier_id)s,
                        %(as_of_date)s, %(created_at)s, %(prev_level)s, %(new_level)s, %(score)s, %(priority)s,
                        %(expected_loss)s, %(tti_days)s, %(status)s, %(assigned_owner)s, %(confirmed_signals)s,
                        %(recommended_action)s, %(prescriptive_action_options)s, %(backup_supplier_id)s, %(resolved_at)s, %(planning_context)s
                    )
                    ON CONFLICT (entity_type, entity_id, (coalesce(warehouse_id, '')), as_of_date) DO NOTHING
                    RETURNING alert_id
                """, r)
                inserted = cur.fetchone()
                if inserted:
                    durable_id = inserted[0]
                    id_map[r["alert_id"]] = durable_id
                    r["alert_id"] = durable_id
                    if r["status"] == "open" and r["new_level"] in ("high", "critical"):
                        enqueue(cur, r)
                else:
                    # Preserve issuance values, evidence and planner decisions. A later
                    # observed clear can close the same episode. Concurrent replays
                    # first wait for the unique-key insert, then see its committed ID.
                    cur.execute("""
                        UPDATE serving.alerts SET
                            status = CASE WHEN status='open' AND %(resolved_at)s::timestamp IS NOT NULL
                                          THEN 'resolved' ELSE status END,
                            resolved_at = CASE WHEN status='open' THEN COALESCE(resolved_at, %(resolved_at)s)
                                               ELSE resolved_at END
                        WHERE entity_type=%(entity_type)s AND entity_id=%(entity_id)s
                          AND coalesce(warehouse_id, '')=coalesce(%(warehouse_id)s, '') AND as_of_date=%(as_of_date)s
                        RETURNING alert_id, status
                    """, r)
                    r["alert_id"], r["status"] = cur.fetchone()

            e2 = ev.loc[ev.alert_id.isin(id_map)].copy() if not ev.empty else ev
            if not e2.empty:
                e2["alert_id"] = e2.alert_id.map(id_map)
                e2["event_time"] = e2.event_time.dt.strftime("%Y-%m-%d %H:%M:%S.%f")
                copy_df(cur, e2, "serving.alert_evidence",
                        ["alert_id", "event_time", "signal_type", "description", "value", "baseline", "change_pct",
                         "source", "contribution", "raw_shap", "explanation_scale"])

        if connection is None:
            conn.commit()
    finally:
        if connection is None:
            conn.close()

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    r = generate()
    sa = r["supplier_alerts"]
    print(json.dumps({k: v for k, v in r.items() if k != "supplier_alerts"}, indent=1, default=str))
    print({k: v for k, v in sa.items() if k != "events"})
    print(pd.DataFrame(sa["events"]).to_string())
