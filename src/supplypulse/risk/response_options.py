"""Read-only comparison of mutually exclusive offers for one simulated stockpoint."""
from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal

import numpy as np
from sqlalchemy import text

KINDS = ("air_expedite", "switch_backup_supplier", "transfer_buffer_stock")


def current_offers(conn, day, component, warehouse):
    from supplypulse.streaming.quotes import enabled

    # The view subtracts holds. Synthetic standby offers also require a qualified contract.
    return conn.execute(text("""
        SELECT q.* FROM dwh.available_interventions q
        WHERE q.component_id=:part AND q.warehouse_id=:wh AND q.available_units>0
          AND q.quoted_on<=:day AND q.valid_until>=:day AND q.revised_eta>:day
          AND (left(q.quote_id,5)<>'SIMQ-' OR (:factory AND q.quoted_on=:day))
          AND (q.action_type<>'switch_backup_supplier' OR left(q.quote_id,5)='SIMQ-' OR EXISTS (
              SELECT 1 FROM dwh.supplier_components sc JOIN dwh.dim_supplier s USING(supplier_id)
              WHERE sc.component_id=q.component_id AND sc.is_primary AND s.backup_supplier_id=q.source_id))
        ORDER BY q.quote_id
    """), dict(day=day, part=component, wh=warehouse, factory=enabled())).mappings().all()


def best_quantity(avoidable, fill, unit_cost, cap, premium):
    """Each path's benefit saturates at its preventable shortage. Prefer fewer units on ties."""
    def benefit(qty):
        return float(np.minimum(avoidable, fill * qty).mean()) * unit_cost

    # The sum of capped linear benefits is concave. Compare adjacent whole-unit sizes.
    lo, hi = 1, cap
    while lo < hi:
        mid = (lo + hi) // 2
        if benefit(mid + 1) - benefit(mid) > premium + 1e-9:
            lo = mid + 1
        else:
            hi = mid
    return lo, float(np.minimum(avoidable, fill * lo).mean())


def compare_offers(paths, offers, day, unit_cost, budget, outage_days=0, incomplete=False):
    """Use the unmitigated demand and receipt draws. Values are conditional on quote fulfillment."""
    if incomplete or not math.isfinite(unit_cost) or unit_cost <= 0:
        return dict(options=[], recommended=None, reason="Confirm missing receipt details or component cost first.")
    deficit, lots = paths
    # Lost demand through day t equals the maximum cumulative deficit through t, floored at zero.
    loss = np.maximum(0, deficit.max(axis=1))
    options = [dict(action_type="accept_risk", cost_inr=0, units_avoided=0, net_inr=0,
                    quantity=0, quote_id=None, status="baseline")]
    for offer in offers:
        kind = offer["action_type"]
        if kind not in KINDS:
            continue
        row = dict(action_type=kind, source_id=offer["source_id"], quote_id=offer["quote_id"],
                   arrival=str(offer["revised_eta"]), capacity=offer["available_units"], status="unavailable")
        options.append(row)
        if not row["source_id"] or any(offer[k] is None or not math.isfinite(offer[k]) or offer[k] < 0
                                       for k in ("fixed_cost", "unit_premium")):
            row["reason"] = "Missing source or invalid price"
            continue
        start = (offer["revised_eta"] - day).days
        if not 1 <= start <= 30:
            row["reason"] = "Outside the 30-day window"
            continue
        cap = int(row["capacity"])
        fixed, premium = (Decimal(str(offer[k])) for k in ("fixed_cost", "unit_premium"))
        if budget is not None:
            remaining = Decimal(str(budget)) - fixed
            if remaining < 0 or remaining < premium:
                row["reason"] = "Exceeds budget"
                continue
            if premium:
                cap = min(cap, int(remaining // premium))
        # Units delivered on day start cannot cover shortages that already occurred.
        outside = np.maximum(0, deficit[:, :start - 1].max(axis=1, initial=0))
        fill = 1.0
        if kind == "air_expedite":
            matched = [lot for lot in lots if offer["order_id"] and lot[0] == offer["order_id"]
                       and (not offer["shipment_id"] or offer["shipment_id"] == lot[1])]
            if len(matched) != 1 or start <= outage_days:
                row["reason"] = "Ambiguous lot or delivery during outage"
                continue
            _, _, quantity, eta, fill = matched[0]
            cap = min(cap, int(quantity))
            # After the original arrival an accelerated lot is no longer additional supply.
            late = np.arange(1, 31)[None, :] >= eta[:, None]
            outside = np.maximum(outside, np.where(late, deficit, 0).max(axis=1))
        avoidable = np.maximum(0, loss - outside)
        if cap < 1 or not avoidable.any():
            row["reason"] = "No preventable shortage at this arrival"
            continue
        qty, avoided = best_quantity(avoidable, fill, unit_cost, cap, float(premium))
        cost = round(fixed + premium * qty, 2)
        value = Decimal(str(avoided * unit_cost)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        row.update(status="conditional", quantity=qty, cost_inr=float(cost), units_avoided=round(avoided, 3),
                   value_avoided_inr=float(value), net_inr=float(value - cost))
    for kind in KINDS:
        if not any(row["action_type"] == kind for row in options):
            options.append(dict(action_type=kind, status="unavailable", reason="No eligible dated quote"))
    options.append(dict(action_type="extra_buffer", status="unavailable",
                        reason="No independent supply quote. Model extra buffer manually above."))
    options.sort(key=lambda r: (-r.get("net_inr", -math.inf), r.get("cost_inr", math.inf),
                                r["action_type"] != "accept_risk", r.get("quote_id") or ""))
    return dict(options=options, recommended=options[0]["action_type"], quote_id=options[0].get("quote_id"),
                budget_inr=budget, horizon_days=30, expected_units_short=round(float(loss.mean()), 3))
