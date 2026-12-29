"""Reconcile wall-clock factory snapshots with posted intraday activity, without changing stock."""

from sqlalchemy import text


def reconcile_day(rows, ledger, events):
    balances = {}
    for row in ledger:
        key = row["component_id"], row["warehouse_id"]
        available = row["opening"] + row["received"] + row.get("transfer_net", 0)
        consumed = min(available, row["demand"])
        if (key in balances or min(available, row["demand"]) < 0
                or consumed != row["consumed"] or row["closing"] != available - consumed
                or row["shortage"] != row["demand"] - consumed):
            raise ValueError(f"Invalid daily ledger for {key}")
        balances[key] = [row["opening"], row["closing"], row["on_order"], row["demand"]]

    seen = set()
    for event in events:
        cmd = event["command"]
        key = cmd["component_id"], cmd["warehouse_id"]
        if key not in balances or event["id"] in seen:
            raise ValueError(f"Unmatched or duplicate event for {key}")
        seen.add(event["id"])
        opening, stock, inbound, demand = balances[key]
        changes = event["changes"]
        if not changes or changes["before"][0] != stock:
            raise ValueError(f"Event opening mismatch for {key}")
        kind = cmd["kind"]
        if kind == "sale":
            if event["imports"] != 1 or cmd["units"] <= 0:
                raise ValueError(f"Invalid sale or import count for {key}")
            demand += cmd["units"]
            stock = max(0, stock - cmd["units"])
        elif kind == "receipt":
            units = event["received"]
            if not units or units < 0:
                raise ValueError(f"Missing receipt for {key}")
            stock += units
            inbound = max(0, inbound - units)
        elif kind == "reorder":
            if not event["ordered"] or event["ordered"] < 0:
                raise ValueError(f"Missing reorder for {key}")
            inbound += event["ordered"]
        elif kind not in {"dispatch", "delay", "recovery"}:
            raise ValueError(f"Unexpected event type for {key}")
        if changes["after"][0] != stock:
            raise ValueError(f"Event closing mismatch for {key}")
        balances[key] = [opening, stock, inbound, demand]

    for r in rows:
        key = r["component_id"], r["warehouse_id"]
        expected = balances.pop(key, None)
        actual = [r["opening"], r["on_hand"], r["on_order"], r["demand_qty"]]
        if actual != expected:
            raise ValueError(f"Balance mismatch for {key}: expected {expected}, found {actual}")
    if balances or not rows:
        raise ValueError("Incomplete inventory coverage")
    return len(rows)


def reconcile(conn, day):
    params = {"day": day}
    entries = conn.scalars(text("""
        SELECT details FROM serving.processed_events
        WHERE event_type='factory.day' AND processing_status='processed'
        AND details->>'snapshot'=CAST(:day AS text)
    """), params).all()
    if len(entries) != 1:
        raise ValueError(f"Expected one posted factory day for {day}, found {len(entries)}")
    rows = conn.execute(text("""
        SELECT i.component_id,i.warehouse_id,i.on_hand,i.on_order,d.demand_qty,
               CASE WHEN f.activated_on=i.date THEN 0 ELSE p.on_hand END AS opening
        FROM dwh.fact_inventory_daily i
        LEFT JOIN dwh.fact_demand_daily d USING(date,component_id,warehouse_id)
        LEFT JOIN dwh.fact_inventory_daily p ON
            (p.date,p.component_id,p.warehouse_id)=(i.date-1,i.component_id,i.warehouse_id)
        LEFT JOIN dwh.factory_routes f ON f.component_id=i.component_id AND f.destination=i.warehouse_id
        WHERE i.date=:day
    """), params).mappings().all()
    events = conn.execute(text("""
        SELECT e.id,e.command,e.changes,s.qty_received AS received,o.qty_ordered AS ordered,
            (SELECT count(*) FROM serving.live_imports
             WHERE kind='sale' AND status='imported' AND filename='event-'||e.id::text) AS imports
        FROM serving.business_events e
        LEFT JOIN dwh.fact_shipments s ON s.shipment_id=CASE WHEN e.command->>'partial'='true'
            THEN 'RCV-'||replace(e.id::text,'-','') ELSE e.command->>'shipment_id' END
            AND s.actual_arrival=e.day AND s.order_id=e.command->>'order_id'
        LEFT JOIN dwh.fact_orders o ON o.order_id='EV-'||left(replace(e.id::text,'-',''),20)
            AND o.po_date=e.day AND o.component_id=e.command->>'component_id'
            AND o.warehouse_id=e.command->>'warehouse_id'
        WHERE e.day=:day AND e.state='applied' ORDER BY e.touched,e.id
    """), params).mappings().all()
    return reconcile_day(rows, entries[0]["rows"], events)
