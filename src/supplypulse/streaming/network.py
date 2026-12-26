"""Resource reservations and physical movements for the synthetic factory."""
import math
from collections import Counter
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import text

from supplypulse.streaming.quotes import enabled


def reserve(cur, aid, option):
    quote = option.get("quote_id") or ""
    if not quote.startswith("SIMQ-") or option["action_type"] not in ("switch_backup_supplier", "transfer_buffer_stock"):
        return
    if not enabled():
        raise HTTPException(409, "Practice allocations are disabled")
    cur.execute("SELECT pg_advisory_xact_lock(7823462)")
    cur.execute("""INSERT INTO dwh.factory_allocations
        (alert_id,quote_id,kind,component_id,source_id,destination,units,reserved_on,eta,state)
        SELECT a.alert_id,q.quote_id,q.action_type,q.component_id,q.source_id,q.warehouse_id,%s,
               q.quoted_on,q.revised_eta,'held'
        FROM dwh.available_interventions q JOIN serving.alerts a
          ON a.entity_id=q.component_id AND a.warehouse_id=q.warehouse_id
        WHERE a.alert_id=%s AND q.quote_id=%s AND q.action_type=%s AND q.source_id=%s
          AND q.quoted_on=(SELECT max(date) FROM dwh.fact_inventory_daily)
          AND %s BETWEEN 1 AND q.available_units AND q.revised_eta=%s
        ON CONFLICT DO NOTHING""", (option["quantity"], aid, quote, option["action_type"], option["source_id"],
                                     option["quantity"], option["revised_eta"]))
    if not cur.rowcount:
        raise HTTPException(409, "The quote expired or capacity was reserved. Refresh the case.")


def transition(cur, aid, state):
    cur.execute("SELECT state,reserved_on=(SELECT max(date) FROM dwh.fact_inventory_daily) "
                "FROM dwh.factory_allocations WHERE alert_id=%s FOR UPDATE", (aid,))
    row = cur.fetchone()
    if not row:
        return
    current, today = row
    if state == "verified_complete" and current == "received":
        return
    if state == "cancelled" and current in ("held", "queued", "blocked", "expired"):
        new = "cancelled"
    elif current == "held" and today and enabled() and state in ("assigned", "executing"):
        new = "queued" if state == "executing" else "held"
    else:
        raise HTTPException(409, f"Allocation is {current}. Only received goods can be verified. Cancel expired holds.")
    cur.execute("UPDATE dwh.factory_allocations SET state=%s WHERE alert_id=%s", (new, aid))


def capacity(conn, day, part, supplier, requested):
    if not requested:
        return 0
    room = conn.scalar(text("""
        SELECT CASE WHEN qualified AND :d BETWEEN valid_from AND valid_until
            THEN daily_units - (SELECT coalesce(sum(qty_ordered),0) FROM dwh.fact_orders
             WHERE supplier_id=:s AND component_id=:p AND po_date=:d AND status NOT IN ('cancelled','canceled'))
            ELSE 0 END FROM dwh.factory_contracts
        WHERE component_id=:p AND supplier_id=:s AND NOT standby
    """), dict(d=day, p=part, s=supplier))
    return requested if room is None else max(0, min(requested, int(room)))


def dispatch(conn, day, stamp):
    """Queued approvals depart on the next factory tick, before regular replenishment."""
    from supplypulse.streaming.factory import _dispatch

    prior = day - timedelta(days=1)
    conn.execute(text("UPDATE dwh.factory_allocations SET state='expired' "
                      "WHERE (state='held' AND reserved_on<:d) OR (state='queued' AND reserved_on<:prior)"),
                 dict(d=day, prior=prior))
    delta = Counter()
    used = Counter()
    can_dispatch = enabled()
    for r in conn.execute(text("""
        SELECT a.*,i.on_hand,i.safety_stock,i.avg_daily_usage,k.daily_units,k.lead_days,b.unit_cost
        FROM dwh.factory_allocations a JOIN dwh.dim_component b USING(component_id)
        LEFT JOIN dwh.fact_inventory_daily i ON (i.date,i.component_id,i.warehouse_id)
            =(a.reserved_on,a.component_id,a.source_id)
        LEFT JOIN dwh.factory_contracts k ON k.component_id=a.component_id AND k.supplier_id=a.source_id
            AND k.qualified AND k.standby AND a.reserved_on>=k.valid_from AND a.eta<=k.valid_until
        WHERE a.state='queued' AND a.reserved_on=:prior ORDER BY a.alert_id FOR UPDATE OF a
    """), dict(prior=prior)).mappings().all():
        key = r.component_id, r.source_id
        po = None
        status = "blocked"
        if can_dispatch and r.kind == "transfer_buffer_stock":
            if r.on_hand is not None and r.on_hand + delta[key] - r.units >= r.safety_stock + 3*r.avg_daily_usage:
                delta[key] -= r.units
                status = "in_transit"
        elif (can_dispatch and r.kind == "switch_backup_supplier" and r.daily_units and used[key]+r.units <= r.daily_units
              and r.eta == prior+timedelta(days=r.lead_days)):
            po = f"RES-{r.alert_id}"
            conn.execute(text("""INSERT INTO dwh.fact_orders(order_id,po_date,supplier_id,component_id,warehouse_id,
                qty_ordered,qty_received,unit_price,promised_date,status,source,state_date,source_updated_at)
                VALUES (:po,:day,:source_id,:component_id,:destination,:units,0,:cost,:eta,'open',
                        'factory_simulation',:day,:stamp)"""),
                         dict(r, po=po, day=day, stamp=stamp, cost=round(float(r.unit_cost)*1.12, 2)))
            if not _dispatch(conn, day, stamp+timedelta(microseconds=1), order_id=po):
                raise ValueError("Standby dispatch failed")
            used[key] += r.units
            status = "ordered"
        conn.execute(text("""UPDATE dwh.factory_allocations SET state=:state,order_id=:po,
            dispatched_on=CASE WHEN :state='blocked' THEN NULL ELSE :day END WHERE alert_id=:id"""),
                     dict(state=status, po=po, day=day, id=r.alert_id))
    for r in conn.execute(text("""UPDATE dwh.factory_allocations SET state='received',received_on=:day
        WHERE state='in_transit' AND eta<=:day RETURNING component_id,destination,units"""), dict(day=day)):
        delta[r.component_id, r.destination] += r.units
    conn.execute(text("""UPDATE dwh.factory_allocations a SET state='received',received_on=o.state_date
        FROM dwh.fact_orders o WHERE o.order_id=a.order_id AND a.state='ordered' AND o.qty_received=o.qty_ordered"""))
    return delta


def open_routes(conn, day, points, delta):
    """Start regional stockpoints only from donor surplus. Split existing usage, never copy it."""
    by_key = {(p["component_id"], p["warehouse_id"]): p for p in points}
    for route in conn.execute(text("SELECT * FROM dwh.factory_routes WHERE activated_on IS NULL "
                                   "ORDER BY component_id FOR UPDATE")).all():
        key = route.component_id, route.donor
        p = by_key.get(key)
        if not p or (route.component_id, route.destination) in by_key:
            continue
        usage = round(p["avg_daily_usage"] * 0.25, 2)
        units = math.ceil(usage * 7)
        if usage <= 0 or p["on_hand"]+delta[key]-units < p["safety_stock"]+3*p["avg_daily_usage"]:
            continue
        other = dict(p, warehouse_id=route.destination, on_hand=0, on_order=0, avg_daily_usage=usage)
        p["avg_daily_usage"] = round(p["avg_daily_usage"]-usage, 2)
        for field in ("safety_stock", "reorder_point"):
            other[field] = math.ceil((p[field] or 0)*0.25)
            p[field] = (p[field] or 0)-other[field]
        points.append(other)
        delta[key] -= units
        delta[route.component_id, route.destination] += units
        conn.execute(text("UPDATE dwh.factory_routes SET activated_on=:d,opening_units=:n WHERE component_id=:p"),
                     dict(d=day, n=units, p=route.component_id))
