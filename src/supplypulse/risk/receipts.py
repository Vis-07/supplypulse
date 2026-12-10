"""Allocate open receipts once per PO using the revision known at the end of each UTC day."""
from collections import defaultdict
from datetime import date, timedelta
from itertools import groupby
from operator import attrgetter

import pandas as pd
from sqlalchemy import text

_COLUMNS = ("order_id", "supplier_id", "component_id", "warehouse_id", "po_date",
            "shipment_id", "promised_date", "outstanding_qty", "origin_port", "destination_port",
            "order_batch_id", "shipment_batch_id", "receipt_batch_ids")

# These queries return the same source snapshots for historical features and single-date planning.
_SCOPE = """
    WITH scoped AS (
        SELECT * FROM dwh.fact_orders WHERE po_date <= :last
           AND (CAST(:component_id AS TEXT) IS NULL OR component_id=:component_id)
           AND (CAST(:warehouse_id AS TEXT) IS NULL OR warehouse_id=:warehouse_id)
    )
"""
_ORDERS = _SCOPE + """
    SELECT o.order_id, o.supplier_id, o.component_id, o.warehouse_id, o.po_date,
           r.source_updated_at, r.qty_ordered, r.promised_date, r.qty_received, r.status, r.batch_id
    FROM scoped o JOIN (
        SELECT order_id,source_updated_at,qty_ordered,promised_date,qty_received,status,batch_id
          FROM dwh.order_plan_revision
        UNION ALL SELECT * FROM dwh.legacy_order_plan
    ) r USING (order_id)
    WHERE (r.source_updated_at AT TIME ZONE 'UTC')::date <= :last
    ORDER BY o.order_id,r.source_updated_at
"""
_LOTS = _SCOPE + """
    SELECT s.order_id, s.shipment_id, h.source_updated_at, h.ship_date,h.promised_arrival,h.actual_arrival,
           h.qty_shipped,h.qty_received,h.origin_port,h.destination_port,h.status,h.batch_id
    FROM scoped o JOIN dwh.fact_shipments s USING (order_id)
    JOIN dwh.shipment_plan_revision h USING (shipment_id)
    WHERE (h.source_updated_at AT TIME ZONE 'UTC')::date <= :last
    UNION ALL
    SELECT s.order_id,s.shipment_id,s.ship_date::timestamp AT TIME ZONE 'UTC',s.ship_date,s.promised_arrival,
           s.actual_arrival,s.qty_shipped,s.qty_received,s.origin_port,s.destination_port,s.status,s.batch_id
    FROM scoped o JOIN dwh.fact_shipments s USING (order_id)
    WHERE s.source_updated_at IS NULL AND s.ship_date <= :last
    ORDER BY order_id,source_updated_at,shipment_id
"""


def _allocations(order, lots, as_of):
    if str(order.status).strip().lower() in {"closed", "cancelled", "canceled", "delivered"}:
        return
    arrived, pending = [], []
    for lot in lots:
        if pd.isna(lot.ship_date) or lot.ship_date > as_of or str(lot.status).lower() in {"cancelled", "canceled"}:
            continue
        if pd.notna(lot.actual_arrival) and lot.actual_arrival <= as_of:
            arrived.append(lot)
        else:
            pending.append(lot)
    through = [lot for lot in arrived if pd.notna(order.qty_received) and lot.actual_arrival <= order.balance_date]
    later = [lot for lot in arrived if lot not in through]
    balance = int(order.qty_received) if pd.notna(order.qty_received) else 0
    received = max(balance, sum(lot.qty_received for lot in through if pd.notna(lot.qty_received)))
    remaining = max(0, order.qty_ordered - received - sum(lot.qty_received for lot in later if pd.notna(lot.qty_received)))
    uncertain = any(pd.isna(lot.qty_received) for lot in later)
    if not remaining:
        return
    if uncertain:
        # A receipt exists but its quantity was never reported. No schedule can use it.
        yield None, None, None, None, None, None
        return
    known = [lot for lot in pending if pd.notna(lot.qty_shipped)]
    if len(pending) > 1 and sum(lot.qty_shipped for lot in known) > remaining:
        yield None, None, remaining, None, None, None
        return
    for lot in sorted(known, key=lambda x: (x.promised_arrival or date.max, x.shipment_id)):
        quantity = min(remaining, lot.qty_shipped)
        if quantity:
            yield lot.shipment_id, lot.promised_arrival, quantity, lot.origin_port, lot.destination_port, lot.batch_id
            remaining -= quantity
    if not remaining:
        return
    unsized = [lot for lot in pending if pd.isna(lot.qty_shipped)]
    if not arrived and not pending:
        yield None, order.promised_date, remaining, None, None, None
    elif len(unsized) == 1:
        lot = unsized[0]
        yield lot.shipment_id, lot.promised_arrival, remaining, lot.origin_port, lot.destination_port, lot.batch_id
    else:
        yield None, None, remaining, None, None, None


def _plan_rows(orders, shipments, first, last):
    """Recalculate only on a revision, dispatch, or receipt. Expand stable intervals into days."""
    lots_by_order = defaultdict(list)
    for lot in shipments.itertuples(index=False):
        lots_by_order[lot.order_id].append(lot)
    for oid, versions in groupby(orders.itertuples(index=False), attrgetter("order_id")):
        order_changes, lot_changes = {}, defaultdict(list)
        changes = {last + timedelta(days=1)}
        for version in versions:
            day = max(version.po_date, version.known_date)
            order_changes[day] = version
            changes.add(day)
        for lot in lots_by_order[oid]:
            day = lot.known_date
            if pd.notna(lot.ship_date) and day < lot.ship_date <= last:
                changes.add(lot.ship_date)
            lot_changes[day].append(lot)
            changes.add(day)
            if pd.notna(lot.actual_arrival) and day < lot.actual_arrival <= last:
                changes.add(lot.actual_arrival)
        current_order, current_lots = None, {}
        boundaries = sorted(d for d in changes if d <= last + timedelta(days=1))
        for begin, end in zip(boundaries, boundaries[1:]):
            current_order = order_changes.get(begin, current_order)
            for lot in lot_changes.get(begin, ()):
                current_lots[lot.shipment_id] = lot
            if current_order is None or end <= first:
                continue
            batches = tuple(sorted({batch for batch in
                                    [current_order.batch_id, *(lot.batch_id for lot in current_lots.values())]
                                    if pd.notna(batch)}))
            for sid, due, qty, orig, dest, batch in _allocations(current_order, current_lots.values(), begin):
                yield (max(first, begin), end, oid, current_order.supplier_id, current_order.component_id,
                       current_order.warehouse_id, current_order.po_date, sid, due, qty, orig, dest,
                       current_order.batch_id, batch, batches)


def receipt_plan_history(engine_or_connection, first_day, last_day, *, component_id=None, warehouse_id=None):
    """One row per outstanding allocation and day, including undated or unsized supply."""
    first, last = pd.Timestamp(first_day).date(), pd.Timestamp(last_day).date()
    params = {"last": last, "component_id": component_id, "warehouse_id": warehouse_id}
    orders = pd.read_sql(text(_ORDERS), engine_or_connection, params=params)
    shipments = pd.read_sql(text(_LOTS), engine_or_connection, params=params)
    for frame in (orders, shipments):
        frame["known_date"] = pd.to_datetime(frame.source_updated_at, utc=True).dt.date
    orders["balance_date"] = orders.known_date
    intervals = pd.DataFrame(_plan_rows(orders, shipments, first, last), columns=("begin", "end", *_COLUMNS))
    # Vectorized expansion costs one row per open allocation-day rather than replaying the DB once per date.
    begin = pd.to_datetime(intervals.pop("begin"))
    count = (pd.to_datetime(intervals.pop("end")) - begin).dt.days
    result = intervals.loc[intervals.index.repeat(count)].copy()
    result["date"] = begin.loc[result.index] + pd.to_timedelta(result.groupby(level=0).cumcount(), unit="D")
    for field in ("po_date", "promised_date"):
        result[field] = pd.to_datetime(result[field])
    return result.reset_index(drop=True)


def outstanding_receipts(engine_or_connection, as_of, *, component_id=None, warehouse_id=None):
    """Return the shared supply plan at the close of one operating day."""
    plan = receipt_plan_history(engine_or_connection, as_of, as_of, component_id=component_id, warehouse_id=warehouse_id)
    return plan.drop(columns="date")


def estimated_eta_days(promised_date, as_of, supplier_delay_days):
    """Scenario baseline arrival estimate in days. An undated promise stays undated."""
    to_promise = (promised_date - as_of).dt.days
    delay = supplier_delay_days.fillna(0).clip(lower=0)
    overdue_wait = 2 - 0.6 * to_promise + 0.3 * delay
    return (to_promise + delay).where(to_promise >= 0, overdue_wait).clip(lower=1)
