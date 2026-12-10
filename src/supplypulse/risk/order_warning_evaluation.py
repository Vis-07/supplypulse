"""Compare shadow PO warnings with subsequently observed quantity and receipt dates."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta
from statistics import median

import pandas as pd
from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.risk.order_warning import RULE_VERSION


def _short_by(issued, deadline, required, arrivals, complete_through):
    if deadline > complete_through:
        return None
    lots = [qty for arrival, qty in arrivals if issued < arrival <= deadline]
    if sum(qty for qty in lots if pd.notna(qty)) >= required:
        return False
    return None if any(pd.isna(qty) for qty in lots) else True


def _outcome(prediction, arrivals, complete_through):
    """First missed frozen need milestone. Missing units or follow-up leave it unknown."""
    unknown = False
    for milestone in prediction["evidence"]["milestones"]:
        deadline = date.fromisoformat(milestone["date"])
        short = _short_by(prediction["as_of_date"], deadline, milestone["required"], arrivals, complete_through)
        if short:
            return deadline, unknown
        if short is None:
            unknown = True
    return None, unknown


def evaluate(predictions, receipts, runs, start, end, complete_through):
    """One disruption per PO (first shortfall), one investigation per new episode.

    The cohort includes predictions frozen in [start,end], with 14-day outcome
    follow-up. Receipts are independently reconciled through complete_through.
    Unknown quantity and incomplete follow-up are excluded from precision.
    """
    if start > end:
        raise ValueError("Evaluation end precedes start.")
    arrivals = defaultdict(list)
    for r in receipts:
        if r["actual_arrival"] is not None:
            arrivals[r["order_id"]].append((r["actual_arrival"], r["qty_received"]))
    issues, failures, uncertain = {}, {}, set()
    uncertain_first = {}
    orders = set()
    for p in predictions:
        issued = p["as_of_date"]
        if not start <= issued <= end:
            continue
        oid = p["order_id"]
        orders.add(oid)
        onset, missing = _outcome(p, arrivals[oid], complete_through)
        if onset:
            failures[oid] = min(failures.get(oid, onset), onset)
        if missing:
            uncertain.add(oid)
            for m in p["evidence"]["milestones"]:
                d = date.fromisoformat(m["date"])
                if _short_by(issued, d, m["required"], arrivals[oid], complete_through) is None:
                    uncertain_first[oid] = min(d, uncertain_first.get(oid, d))
                    break
        # A carried-in or continuing episode adds no investigation in this cohort.
        if p["warned"] and issued == p["episode_start"]:
            short = _short_by(issued, p["need_by"], p["required_units"], arrivals[oid], complete_through)
            issues[p["alert_id"]] = (oid, issued, short, p.get("buyer"))
    leads, useful, unknown_alerts = {}, 0, 0
    by_buyer = Counter()
    lead_days = []
    for oid, issued, short, buyer in issues.values():
        by_buyer[buyer] += 1
        if short and issued < failures[oid] and issued < uncertain_first.get(oid, date.max):
            useful += 1
            leads[oid] = max(leads.get(oid, 0), (failures[oid] - issued).days)
        elif short is None or (short and issued < failures[oid] and issued >= uncertain_first.get(oid, date.max)):
            unknown_alerts += 1
    for oid, advance in leads.items():
        if failures[oid] <= uncertain_first.get(oid, date.max):
            lead_days.append(advance)
    known_alerts = len(issues) - unknown_alerts
    calendar_weeks = ((end - start).days + 1) / 7
    recorded_runs = [r for r in runs if start <= r["as_of_date"] <= end]
    # Buyer exposure is observed pilot days (including days with zero cases).
    buyer_days = defaultdict(set)
    for r in recorded_runs:
        buyer_days[r.get("buyer")].add(r["as_of_date"])
    return dict(
        window_start=str(start), window_end=str(end), receipt_ledger_complete_through=str(complete_through),
        scored_days=len({r["as_of_date"] for r in recorded_runs}), calendar_days=(end - start).days + 1,
        orders_evaluated=len(orders), disruption_starts=len(failures), warned_disruptions=len(leads),
        missed_disruptions=len(failures) - len(leads), unknown_orders=len(uncertain - failures.keys()),
        warnings=len(issues), useful_warnings=useful, other_evaluable_warnings=known_alerts - useful,
        unknown_warning_outcomes=unknown_alerts, precision=useful / known_alerts if known_alerts else None,
        recall=len(leads) / len(failures) if failures else None,
        median_advance_days=median(lead_days) if lead_days else None, measured_advance_cases=len(lead_days),
        total_warnings_per_calendar_week=len(issues) / calendar_weeks,
        workload_by_buyer=[dict(buyer=b, warnings=by_buyer[b], observed_days=len(days),
                                warnings_per_buyer_week=by_buyer[b] * 7 / len(days) if b else None)
                           for b, days in sorted(buyer_days.items(), key=lambda x: x[0] or "")],
    )


def evaluate_database(warehouse, start, end, complete_through, engine=None):
    eng = engine if engine is not None else get_engine()
    args = {"wh": warehouse, "start": start, "end": end, "through": complete_through, "rule": RULE_VERSION}
    with eng.connect() as conn:
        rows = conn.execute(text("""SELECT o.*,a.as_of_date AS episode_start FROM serving.order_warning_observations o
            LEFT JOIN serving.alerts a USING(alert_id) WHERE o.warehouse_id=:wh AND o.rule_version=:rule
              AND o.as_of_date BETWEEN :start AND :end"""), args).mappings().all()
        runs = conn.execute(text("""SELECT buyer,as_of_date FROM serving.order_warning_runs
            WHERE warehouse_id=:wh AND rule_version=:rule AND as_of_date BETWEEN :start AND :end"""), args).mappings().all()
        lots = conn.execute(text("""SELECT s.order_id,s.actual_arrival,s.qty_received FROM dwh.fact_shipments s
            JOIN dwh.fact_orders o USING(order_id) WHERE o.warehouse_id=:wh
              AND s.actual_arrival BETWEEN :start AND :through"""), args).mappings().all()
    return evaluate(rows, lots, runs, start, end, complete_through)


def replay_days(start, end):
    return (start + timedelta(days=i) for i in range((end - start).days + 1))
