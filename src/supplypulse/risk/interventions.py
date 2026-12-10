"""Compare scheduled demand with dated receipts and incremental, quoted interventions."""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta


@dataclass(frozen=True)
class Receipt:
    order_id: str
    shipment_id: str | None
    quantity: int | None
    eta: date | None


@dataclass(frozen=True)
class InterventionQuote:
    """The source offers these releasable units for this stockpoint, in INR."""

    quote_id: str
    action_type: str
    source_id: str
    available_units: int
    revised_eta: date
    fixed_cost: float
    unit_premium: float
    order_id: str | None = None
    shipment_id: str | None = None


@dataclass(frozen=True)
class Shortage:
    units: float
    first_day: date | None


@dataclass(frozen=True)
class StockPlan:
    as_of: date
    on_hand: float
    avg_daily_usage: float
    receipts: tuple[Receipt, ...]
    horizon_days: int = 14

    @property
    def uncertain_inbound(self) -> bool:
        return any(r.quantity is None or (r.quantity > 0 and (r.eta is None or r.eta <= self.as_of)) for r in self.receipts)

    def shortage(self, receipts: tuple[Receipt, ...] | None = None) -> Shortage:
        """Supply arrives at the start of its ETA day. Missed demand is lost that day."""
        arrivals = defaultdict(float)
        for receipt in self.receipts if receipts is None else receipts:
            if receipt.quantity is not None:
                arrivals[receipt.eta] += receipt.quantity
        balance, missed, first = self.on_hand, 0.0, None
        for day in range(1, self.horizon_days + 1):
            when = self.as_of + timedelta(days=day)
            balance += arrivals[when] - self.avg_daily_usage
            if balance < 0:
                if first is None and balance < -1e-9:
                    first = when
                missed -= balance
                balance = 0.0
        return Shortage(round(missed, 9), first)


@dataclass(frozen=True)
class Movement:
    quantity: int
    original: Receipt | None
    shortage_after: Shortage


def costed_movement(plan: StockPlan, before: Shortage, quote: InterventionQuote) -> Movement | None:
    """Size an intervention only for missed demand it can physically cover."""
    if (before.first_day is None or not plan.as_of < quote.revised_eta <= before.first_day
            or quote.available_units <= 0 or not quote.source_id
            or not all(math.isfinite(x) and x >= 0 for x in (quote.unit_premium, quote.fixed_cost))):
        return None
    capacity = min(quote.available_units, math.ceil(before.units))
    original = None
    if quote.action_type == "air_expedite":
        matches = [r for r in plan.receipts if r.order_id == quote.order_id and
                   (quote.shipment_id is None or r.shipment_id == quote.shipment_id)]
        if len(matches) != 1:
            return None
        original = matches[0]
        if original.eta is None or original.eta <= quote.revised_eta:
            return None
        capacity = min(capacity, original.quantity)

    def shift(quantity: int) -> Shortage:
        receipts = tuple(replace(r, quantity=r.quantity - quantity) if r is original else r for r in plan.receipts)
        return plan.shortage((*receipts, Receipt(quote.order_id or quote.quote_id, quote.shipment_id, quantity, quote.revised_eta)))

    after = shift(capacity)
    # Some accelerated units may merely move a deficit to a later day.
    useful = min(capacity, math.ceil(round(before.units - after.units, 9)))
    if useful <= 0:
        return None
    return Movement(useful, original, after if useful == capacity else shift(useful))
