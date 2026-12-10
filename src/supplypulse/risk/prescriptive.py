"""Prescriptive Action Engine and Financial Risk Prioritization.

Features:
1. Money-Based Risk Prioritization:
   - Ranks alerts by Expected Loss (INR) = P(stockout) * Financial Impact
   - Impact = Lost Margin + Incremental Production Stop Cost
2. Prescriptive Action Optimization:
   - Compares 4 concrete mitigations with costs and ROI:
     * Expedite via Air Freight
     * Switch to Backup Supplier
     * Inter-warehouse Buffer Stock Transfer
     * Accept Risk / Status Quo
   - Ranks options by incremental net benefit
3. Dynamic Safety Stock and Reorder Point Optimization:
   - Calculates recommended SS and ROP based on target service level and forecast error
   - Compares before vs after stockout risk and working capital
"""
from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict, dataclass
from datetime import timedelta
from typing import Any

import numpy as np

from supplypulse.config import get_settings
from supplypulse.risk.interventions import InterventionQuote, StockPlan, costed_movement

log = logging.getLogger("supplypulse.prescriptive")

Z_SERVICE_LEVEL = {"A": 1.96, "B": 1.645, "C": 1.28}  # 97.5% for A, 95% for B, 90% for C


@dataclass
class PrescriptiveAction:
    action_type: str
    title: str
    description: str
    estimated_cost: float | None
    estimated_saving: float
    net_savings: float | None
    roi_pct: float | None
    is_recommended: bool
    p_after: float | None = None
    currency: str = "INR"
    estimation_method: str = "assumption_based_estimate"
    feasibility: str = "historical"
    quantity: int | None = None
    source_id: str | None = None
    quote_id: str | None = None
    order_id: str | None = None
    shipment_id: str | None = None
    original_eta: str | None = None
    revised_eta: str | None = None


METHOD = "dated_shortage_exposure_v3"
NO_COSTED_OPTION = "No costed intervention available"
TITLES = {"air_expedite": "Expedite via Air Freight", "switch_backup_supplier": "Activate Backup Supplier",
          "transfer_buffer_stock": "Transfer Donor Stock", "accept_risk": "Accept Risk & Monitor Daily"}


def _recommend(options: list[PrescriptiveAction]) -> PrescriptiveAction:
    comparable = [o for o in options if o.net_savings is not None]
    best = max(comparable, key=lambda o: (o.net_savings, o.action_type == "accept_risk"))
    best.is_recommended = True
    if best.estimation_method == METHOD and best.action_type == "accept_risk":
        physical = [o for o in comparable if o.action_type != "accept_risk"]
        if not physical:
            best.title = NO_COSTED_OPTION
        elif any(o.net_savings == 0 for o in physical):
            best.title = "Monitoring ties for highest estimated net benefit"
        else:
            best.title = "Monitoring has the highest estimated net benefit among priced options"
    return best


def _impact(units: float, usage: float, unit_cost: float, criticality: str) -> tuple[float, float]:
    """Missed margin plus incremental line-stop cost at equivalent unmet demand days."""
    s = get_settings()
    stop_cap = {"A": 3.0, "B": 1.0}.get(criticality, 0.0)
    stop_days = min(stop_cap, units / usage) if usage > 0 else 0.0
    return units * unit_cost * s.profit_margin_pct, stop_days * s.production_stop_penalty_per_day


def calculate_expected_loss(
    p_stockout: float, avg_daily_usage: float, on_hand: float, unit_cost: float,
    criticality: str = "B", horizon_days: int = 14, on_order: float = 0.0,
    *, plan: StockPlan | None = None,
) -> dict:
    """Price the dated shortage separately from net supply over the whole horizon.

    With only an aggregate inbound quantity, its receipt date is unknown. The
    projected shortage then describes exposure if that supply misses the window.
    """
    demand = max(0.0, avg_daily_usage) * horizon_days
    units = max(0.0, demand - max(0.0, on_hand))
    inbound = max(0.0, on_order)
    first = None
    if plan is not None:
        projection = plan.shortage()
        units, first = projection.units, projection.first_day
        demand = plan.avg_daily_usage * plan.horizon_days
        avg_daily_usage, on_hand = plan.avg_daily_usage, plan.on_hand
        end = plan.as_of + timedelta(days=plan.horizon_days)
        inbound = sum(r.quantity for r in plan.receipts if r.eta is not None and r.eta <= end and r.quantity is not None)
    margin, downtime = _impact(units, avg_daily_usage, unit_cost, criticality)
    return {
        "currency": "INR",
        "units_short": units,
        "horizon_units_short": round(max(0.0, demand - max(0.0, on_hand) - inbound), 9),
        "first_shortage_date": first.isoformat() if first else None,
        "lost_margin_inr": round(margin, 2),
        "expedite_cost_inr": round(units * get_settings().air_expedite_premium_per_unit, 2),
        "production_penalty_inr": round(downtime, 2),
        "total_impact_inr": round(margin + downtime, 2),
        "expected_loss_inr": round(p_stockout * (margin + downtime), 2),
    }


def generate_prescriptive_actions(
    expected_loss: float, units_short: float, unit_cost: float, backup_supplier_id: str | None = None,
    criticality: str = "B", p_stockout: float | None = None, on_hand: float | None = None,
    avg_daily_usage: float | None = None, horizon_days: int = 14,
    *, plan: StockPlan | None = None, quotes: tuple[InterventionQuote, ...] = (),
) -> list[PrescriptiveAction]:
    """Price changes in shortage severity at the same served probability.

    An aggregate-only caller can compare against monitoring, but has no dated
    evidence for pricing a physical intervention.
    """
    before = plan.shortage() if plan else None
    loss = expected_loss
    if plan is not None and p_stockout is not None:
        loss = round(p_stockout * sum(_impact(before.units, plan.avg_daily_usage, unit_cost, criticality)), 2)
    baseline = PrescriptiveAction(
        "accept_risk", TITLES["accept_risk"], f"Monitor stock and confirm outstanding receipts. "
        f"Modeled shortage exposure on the current schedule is ₹{loss:,.2f}.",
        0.0, 0.0, 0.0, None, False, p_stockout, estimation_method=METHOD, feasibility="baseline", quantity=0,
    )
    reason = None
    if plan is None or p_stockout is None:
        reason = "A dated stock plan and served probability are required."
    elif plan.uncertain_inbound:
        reason = "Obtain a current ETA and outstanding quantity for overdue or undated supply."
        baseline.description += " This estimate assumes unresolved receipts miss the window."
    elif before.first_day is None:
        reason = "Scheduled receipts and on-hand stock cover demand throughout the horizon."
    actions = []
    for kind, title in TITLES.items():
        if kind == "accept_risk" or (kind == "switch_backup_supplier" and not backup_supplier_id):
            continue
        candidates = []
        if reason is None:
            for quote in quotes:
                if quote.action_type != kind or (kind == "switch_backup_supplier" and quote.source_id != backup_supplier_id):
                    continue
                movement = costed_movement(plan, before, quote)
                if movement is None:
                    continue
                margin, downtime = _impact(movement.shortage_after.units, plan.avg_daily_usage, unit_cost, criticality)
                avoided = round(loss - round(p_stockout * (margin + downtime), 2), 2)
                cost = round(quote.fixed_cost + movement.quantity * quote.unit_premium, 2)
                net = round(avoided - cost, 2)
                original = movement.original
                candidates.append(PrescriptiveAction(
                    kind, title, f"Move {movement.quantity} units from {quote.source_id} by {quote.revised_eta}. "
                    f"Projected unmet demand changes from {before.units:g} to {movement.shortage_after.units:g} units. "
                    "Confirm available quantity, arrival timing and quote before execution.",
                    cost, avoided, net, round(100 * net / cost, 1) if cost else None, False, p_stockout,
                    estimation_method=METHOD, feasibility="conditional", quantity=movement.quantity, source_id=quote.source_id,
                    quote_id=quote.quote_id, order_id=original.order_id if original else None,
                    shipment_id=original.shipment_id if original else None, original_eta=original.eta.isoformat() if original else None,
                    revised_eta=quote.revised_eta.isoformat(),
                ))
        if candidates:
            actions.append(max(candidates, key=lambda o: (o.net_savings, -o.estimated_cost, o.quote_id)))
        else:
            actions.append(PrescriptiveAction(
                kind, title, reason or "No eligible quote can supply units by the first projected shortage.",
                None, 0.0, None, None, False, p_stockout, estimation_method=METHOD, feasibility="unavailable", quantity=0,
            ))
    actions.append(baseline)
    best = _recommend(actions)
    if best is baseline:
        guidance = ""
        if best.title == NO_COSTED_OPTION:
            guidance = ("Confirm receipt dates and obtain quotes for any supply needed before the shortage."
                        if before is None or before.first_day or plan.uncertain_inbound
                        else "Scheduled receipts and on-hand stock cover projected demand.")
        best.description = " ".join(part for part in (best.title + ".", guidance, best.description) if part)
    return actions


def canonical_alert(alert: dict) -> dict:
    """Normalize stored economics while preserving unavailable and historical choices."""
    alert = dict(alert)
    if alert.get("assigned_owner") == "planner_unassigned":
        alert["assigned_owner"] = None
    raw = alert.get("prescriptive_action_options") or []
    try:
        if isinstance(raw, str):
            raw = json.loads(raw)
        options = [PrescriptiveAction(**row) for row in raw]
        kinds = {o.action_type for o in options}
        if options and ("accept_risk" not in kinds or len(kinds) != len(options) or kinds - TITLES.keys()):
            raise ValueError("Invalid options or missing baseline")
        for option in options:
            option.is_recommended = False
            if option.p_after is not None and not 0 <= option.p_after <= 1:
                raise ValueError("Invalid probability")
            if option.feasibility == "unavailable" and option.action_type != "accept_risk":
                option.estimated_cost = option.net_savings = option.roi_pct = None
                option.estimated_saving = 0.0
                continue
            if option.feasibility not in {"historical", "conditional", "baseline"}:
                raise ValueError("Unknown feasibility")
            if option.action_type == "accept_risk":
                if option.feasibility == "conditional":
                    raise ValueError("Invalid baseline")
                option.estimated_cost = option.estimated_saving = 0.0
            elif option.feasibility == "baseline" or (option.feasibility == "conditional" and
                    (not option.quantity or option.quantity < 0 or not option.quote_id or not option.revised_eta
                     or not option.source_id or (option.action_type == "air_expedite" and not (option.order_id and option.original_eta)))):
                raise ValueError("Incomplete intervention")
            if option.estimated_cost is None or not all(math.isfinite(x) and x >= 0 for x in (
                    option.estimated_cost, option.estimated_saving)):
                raise ValueError("Incomplete estimate")
            option.net_savings = round(option.estimated_saving - option.estimated_cost, 2)
            option.roi_pct = round(100 * option.net_savings / option.estimated_cost, 1) if option.estimated_cost > 0 else None
        if options:
            best = _recommend(options)
            alert["recommended_action"] = best.title
        reason = ("Supplier exposure is a portfolio estimate. Compare interventions on an affected component and warehouse."
                  if alert.get("entity_type") == "supplier" else "No costed options were recorded for this snapshot.")
    except (TypeError, ValueError, KeyError):
        options = []
        reason = "Stored estimates are incomplete. Generate a new comparison before selecting a costed action."
        alert["recommended_action"] = None
    alert["prescriptive_action_options"] = [asdict(o) for o in options]
    alert["options_unavailable_reason"] = None if options else reason
    return alert


def recommend_safety_stock(
    lead_time_days: float,
    lead_time_std_days: float,
    avg_daily_demand: float,
    demand_std: float,
    current_safety_stock: float,
    criticality: str = "B",
    unit_cost: float = 25.0,
) -> dict[str, Any]:
    """Dynamic safety stock & ROP recommendation using demand and lead-time variance."""
    z = Z_SERVICE_LEVEL.get(criticality.upper(), 1.645)
    L = max(lead_time_days, 1.0)
    sigma_D = max(demand_std, 0.5)
    sigma_L = max(lead_time_std_days, 0.5)
    D = max(avg_daily_demand, 0.5)

    # Comprehensive formula: SS = z * sqrt(L * sigma_D^2 + D^2 * sigma_L^2)
    variance_term = (L * (sigma_D ** 2)) + ((D ** 2) * (sigma_L ** 2))
    recommended_ss = int(np.ceil(z * np.sqrt(variance_term)))
    recommended_rop = int(np.ceil((D * L) + recommended_ss))

    diff_units = recommended_ss - current_safety_stock
    capital_impact = diff_units * unit_cost

    return {
        "criticality": criticality,
        "target_service_level_pct": 97.5 if criticality == "A" else (95.0 if criticality == "B" else 90.0),
        "current_safety_stock": int(current_safety_stock),
        "recommended_safety_stock": recommended_ss,
        "recommended_reorder_point": recommended_rop,
        "safety_stock_adjustment_units": diff_units,
        "working_capital_impact_inr": round(float(capital_impact), 2),
        "currency": "INR",
        "risk_reduction_status": "OPTIMAL_PROTECTION" if diff_units >= 0 else "CAPITAL_RELEASE",
    }

