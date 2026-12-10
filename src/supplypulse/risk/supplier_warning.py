"""Evaluate the time a planner has to act before a supplier disruption begins."""
from __future__ import annotations

import pandas as pd

from supplypulse.risk.alerts import coalesce_alert_episodes, detect_alerts

MIN_LEAD_DAYS = 2
HORIZON_DAYS = 14
PRECISION_TARGET = 0.25
RECALL_TARGET = 0.50


def replay_supplier_policy(history, policy):
    issued = detect_alerts(history, policy, entity="supplier_id")
    return coalesce_alert_episodes(issued, entity="supplier_id", merge_gap_days=14, issuance_snapshot=True)


def affected_suppliers(event, directory):
    if event.entity_type == "supplier":
        return {event.entity_id}
    column = {"country": "country_iso3", "region": "region", "category": "category"}.get(event.entity_type)
    if column is None:
        return set()
    return set(directory.loc[directory[column] == event.entity_id, "supplier_id"])


def warning_metrics(episodes, events, directory, start, end):
    """Count each new episode once for precision and each real event once for recall.

    Evaluate warning issue dates and event onset dates in the same inclusive period.
    Recall can credit warnings before the period. Precision requires observed labels
    through end + horizon. The caller reserves this follow-up before the next split.
    """
    horizon = pd.Timedelta(days=HORIZON_DAYS)
    minimum = pd.Timedelta(days=MIN_LEAD_DAYS)
    warnings = episodes.reset_index(drop=True)
    dates = pd.to_datetime(warnings.created)
    issued = dates.between(start, end)
    useful = set()
    leads = {}
    for event in events.itertuples(index=False):
        onset = event.start_date
        if event.is_false_alarm_style or not start <= onset <= end + horizon:
            continue
        matching = dates.between(onset - horizon, onset - minimum) & warnings.supplier_id.isin(
            affected_suppliers(event, directory))
        useful.update(warnings.index[matching & issued])
        if onset <= end:
            first = dates[matching].min()
            leads[str(event.disruption_id)] = None if pd.isna(first) else int((onset - first).days)
    advance = [n for n in leads.values() if n is not None]
    total = int(issued.sum())
    return dict(start=str(start.date()), end=str(end.date()), outcome_cutoff=str((end + horizon).date()),
                episodes=total, useful=len(useful), other_episodes=total - len(useful),
                precision=len(useful) / total if total else None,
                disruptions=len(leads), warned=len(advance), missed=len(leads) - len(advance),
                recall=len(advance) / len(leads) if leads else None,
                median_advance_days=float(pd.Series(advance).median()) if advance else None,
                advance_days_by_disruption=leads)


def meets_target(metrics):
    return ((metrics["precision"] or 0) >= PRECISION_TARGET
            and (metrics["recall"] or 0) >= RECALL_TARGET)
