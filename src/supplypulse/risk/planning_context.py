"""Dated quantities and action deadlines for the planner inbox."""
from __future__ import annotations

from datetime import timedelta

import pandas as pd

from supplypulse.risk.interventions import Receipt, StockPlan


def stock_plan(day, on_hand, daily_usage, schedule):
    lots = tuple(Receipt(
        r.order_id, r.shipment_id if pd.notna(r.shipment_id) else None,
        int(r.outstanding_qty) if pd.notna(r.outstanding_qty) else None,
        pd.Timestamp(r.promised_date).date() if pd.notna(r.promised_date) else None,
    ) for r in schedule.itertuples(index=False))
    return StockPlan(day, float(on_hand), float(daily_usage), lots)


def receipt_batches(schedule):
    batches = set()
    for column in ("order_batch_id", "shipment_batch_id"):
        if column in schedule:
            batches.update(schedule[column].dropna().astype(str))
    for ids in schedule.get("receipt_batch_ids", ()):
        if isinstance(ids, (list, tuple, set)):
            batches.update(str(value) for value in ids if value)
    return batches


def case_context(day, schedule, units, first_day, assumptions):
    return {
        "action_by": (first_day - timedelta(days=1)).isoformat() if first_day else None,
        "units_at_risk": units, "order_ids": sorted(set(schedule.order_id)),
        "evidence_as_of": day.isoformat(), "source_batches": sorted(receipt_batches(schedule)), "assumptions": assumptions,
    }


def component_context(day, on_hand, daily_usage, schedule):
    assumption = ("14-day shortage at the observed daily usage, counting dated outstanding receipts. "
                  "The action date allows one day to arrange supply before the first shortage.")
    units = first = None
    if pd.notna(on_hand) and pd.notna(daily_usage) and min(on_hand, daily_usage) >= 0:
        shortage = stock_plan(day, on_hand, daily_usage, schedule).shortage()
        units, first = shortage.units, shortage.first_day
    return case_context(day, schedule, units, first, assumption)


def supplier_context(day, supplier_id, schedule, inventory):
    """Value the affected open supply once per stockpoint using only the issue-day snapshot."""
    horizon_end = pd.Timestamp(day + timedelta(days=14))
    affected = schedule.loc[(schedule.supplier_id == supplier_id)
                            & (schedule.promised_date.isna() | (schedule.promised_date <= horizon_end))]
    inventory = inventory[inventory.date == day].set_index(["component_id", "warehouse_id"], verify_integrity=True)
    units = value = 0.0
    batches = receipt_batches(affected)
    dates = []
    incomplete = missing_price = False
    for key, group in affected.groupby(["component_id", "warehouse_id"]):
        if key not in inventory.index or group.outstanding_qty.isna().any():
            incomplete = True
            continue
        stock = inventory.loc[key]
        if pd.notna(stock.get("batch_id")):
            batches.add(str(stock.batch_id))
        if stock[["on_hand", "avg_daily_usage"]].isna().any():
            incomplete = True
            continue
        other = schedule[(schedule.component_id == key[0]) & (schedule.warehouse_id == key[1])
                         & (schedule.supplier_id != supplier_id)]
        batches.update(receipt_batches(other))
        shortage = stock_plan(day, stock.on_hand, stock.avg_daily_usage, other).shortage()
        exposed = min(float(group.outstanding_qty.sum()), shortage.units)
        units += exposed
        if exposed:
            dates.append(shortage.first_day)
            if pd.isna(stock.unit_cost):
                missing_price = True
            else:
                value += exposed * float(stock.unit_cost)
    assumption = ("14-day material exposure if this supplier's open lots due within the window or awaiting an ETA "
                  "do not arrive. Shortage after other dated receipts is capped at this supplier's open units per "
                  "stockpoint and valued at unit cost in INR. The action date assumes one day to arrange supply.")
    ctx = case_context(day, affected, None if incomplete else round(units, 2), min(dates, default=None), assumption)
    ctx["partial_coverage"] = incomplete or missing_price
    ctx["source_batches"] = sorted(batches)
    return ctx, None if ctx["partial_coverage"] else round(value, 2)


