"""Intraday synthetic operations. PostgreSQL owns commands, Kafka carries durable IDs."""

import json
import logging
import os
import random
import time
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from supplypulse.streaming.erp import active, rescore


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool = False
    seconds: Literal[30, 60, 300] = 60
    intensity: Literal["light", "normal", "busy"] = "normal"
    reliability: int = Field(default=90, ge=0, le=100)
    disruption: int = Field(default=5, ge=0, le=100)
    warehouse: str = Field(default="", max_length=80)


def setup(c):
    # Recurring scheduler runs must not take an exclusive table lock while queue()
    # owns the control row and is about to read events. Callers serialize setup.
    ready = c.scalar(text("""
        SELECT to_regclass('serving.business_control') IS NOT NULL
          AND to_regclass('serving.schedule_runs') IS NOT NULL
          AND to_regclass('serving.business_created') IS NOT NULL
          AND EXISTS (SELECT FROM pg_attribute
                      WHERE attrelid=to_regclass('serving.business_events')
                        AND attname='changes' AND NOT attisdropped)
    """))
    if ready and c.scalar(text("SELECT EXISTS (SELECT FROM serving.business_control WHERE id=1)")):
        return
    # On upgrade, acquire the control row before modifying the events table.
    c.execute(
        text("""CREATE TABLE IF NOT EXISTS serving.business_control(
      id int primary key check(id=1), config jsonb not null, due timestamptz default now(),
      heartbeat timestamptz, changed_by text)""")
    )
    c.execute(
        text("INSERT INTO serving.business_control(id,config) VALUES(1,cast(:v as jsonb)) ON CONFLICT DO NOTHING"),
        {"v": Settings().model_dump_json()},
    )
    c.execute(text("SELECT id FROM serving.business_control WHERE id=1 FOR UPDATE"))
    c.execute(
        text("""CREATE TABLE IF NOT EXISTS serving.business_events(
      id uuid primary key, created timestamptz default now(), day date not null,
      command jsonb not null, state text default 'pending', touched timestamptz default now(),
      note text, attempts int default 0);
      ALTER TABLE serving.business_events ADD COLUMN IF NOT EXISTS changes jsonb;
      CREATE INDEX IF NOT EXISTS business_created ON serving.business_events(created DESC);
      CREATE TABLE IF NOT EXISTS serving.schedule_runs(
      job text primary key, started timestamptz, finished timestamptz, result text)""")
    )


def day(c):
    return c.scalar(text("SELECT max(date) FROM dwh.fact_inventory_daily"))


def running(c):
    return os.getenv("OPERATING_MODE") == "real" or (
        os.getenv("OPERATING_MODE") == "simulation" and c.scalar(text("SELECT running FROM serving.stream_control"))
    )


def warehouses(c):
    return list(
        c.scalars(
            text("""SELECT DISTINCT warehouse_id FROM dwh.fact_inventory_daily
      WHERE date=(SELECT max(date) FROM dwh.fact_inventory_daily) ORDER BY 1""")
        )
    )


def register_activity(routes, engine, require):
    @routes.get("/business/activity")
    def feed(warehouse_id: str = "", user=Depends(require("dashboard.read"))):
        with engine.connect() as c:
            if not c.scalar(text("SELECT to_regclass('serving.business_events')")):
                return {"events": []}
            rows = c.execute(text("""SELECT touched,CASE WHEN command->>'kind'='sale' AND command->>'rush'='true'
                    THEN 'rush' ELSE command->>'kind' END AS kind,
                command->>'component_id' AS component_id, command->>'warehouse_id' AS warehouse_id,
                changes FROM serving.business_events
                WHERE state='applied' AND changes IS NOT NULL AND day=(SELECT max(date) FROM dwh.fact_inventory_daily)
                AND (:w='' OR command->>'warehouse_id'=:w)
                ORDER BY touched DESC,id LIMIT 8"""), {"w": warehouse_id})
            return {"events": [dict(row) for row in rows.mappings()]}


def register(routes, engine, require):
    def guard(user=Depends(require("pipeline.manage"))):
        if user.role != "admin":
            raise HTTPException(403, "Administrator required")
        if not active() or os.getenv("OPERATING_MODE") not in ("real", "simulation"):
            raise HTTPException(409, "No business events in this workspace")
        return user

    @routes.get("/business")
    def report(user=Depends(guard)):
        with engine.connect() as c:
            if not c.scalar(text("SELECT to_regclass('serving.business_control')")):
                raise HTTPException(503, "Event worker has not started")
            info = (
                c.execute(
                    text("""SELECT config, heartbeat, heartbeat>now()-interval '90 seconds' connected,
              changed_by FROM serving.business_control""")
                )
                .mappings()
                .one()
            )
            events = (
                c.execute(
                    text("""SELECT id,day,created,command,state,note,attempts FROM serving.business_events
                ORDER BY created DESC LIMIT 30""")
                )
                .mappings()
                .all()
            )
            jobs = c.execute(text("SELECT * FROM serving.schedule_runs ORDER BY job")).mappings().all()
            return dict(
                info,
                activity=activity(c, Settings(**info["config"])),
                events=events,
                jobs=jobs,
                warehouses=warehouses(c),
                running=running(c),
            )

    @routes.post("/business")
    def configure(body: Settings, user=Depends(guard)):
        with engine.begin() as c:
            c.execute(text("SELECT pg_advisory_xact_lock(7823462)"))
            if body.warehouse and body.warehouse not in warehouses(c):
                raise HTTPException(422, "Select a warehouse with inventory")
            c.execute(
                text("""UPDATE serving.business_control SET config=cast(:v as jsonb),
              due=now(),changed_by=:u"""),
                dict(v=body.model_dump_json(), u=user.user),
            )
            c.execute(
                text("""UPDATE serving.business_events SET state='cancelled',note='Settings changed'
              WHERE state IN ('pending','sent')""")
            )
        if not body.enabled:
            return {"message": "Intraday events paused."}
        return {
            "message": "Settings saved. Start the simulation clock to generate events."
            if os.getenv("OPERATING_MODE") == "simulation"
            else "Settings saved. Intraday events enabled."
        }

    @routes.post("/business/retry/{key}")
    def retry(key: UUID, user=Depends(guard)):
        with engine.begin() as c:
            cfg = Settings(**c.scalar(text("SELECT config FROM serving.business_control FOR UPDATE")))
            if (
                not cfg.enabled
                or not running(c)
                or not c.execute(
                    text("""UPDATE serving.business_events
              SET state='pending',note=NULL WHERE id=:k AND state='failed' AND day=:d
              AND (:w='' OR command->>'warehouse_id'=:w)"""),
                    dict(k=str(key), d=day(c), w=cfg.warehouse),
                ).rowcount
            ):
                raise HTTPException(409, "Retry only a failed event in the running scope on the same day.")
        return {"message": "Queued for retry"}


def clock_minute():
    """Only wall-clock mode paces events. Simulated dates advance on their own clock."""
    if os.getenv("OPERATING_MODE") != "real":
        return 1440
    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    return 60 * now.hour + now.minute


def slot(identity, start, end):
    return random.Random(identity).randrange(start, end)


def released(d, component, warehouse, cap, minute):
    # One stable random release per unit. A settings change or restart cannot reset demand.
    # Binary search sorted, staggered time windows, even for high-volume parts.
    lo, hi = 0, cap
    while lo < hi:
        i = (lo + hi) // 2
        start = i * 1434 // cap
        stop = (i + 1) * 1434 // cap
        if slot(f"{d}:{component}:{warehouse}:{i}", start, max(start + 1, stop)) <= minute:
            lo = i + 1
        else:
            hi = i
    # Some parts receive a single rush of three units within the daily limit.
    # Keep the release schedule stable across restarts and intensity changes.
    if cap >= 3 and slot(f"rush:{d}:{component}:{warehouse}", 0, 100) < 20:
        first = slot(f"burst:{d}:{component}:{warehouse}", 0, cap - 2)
        if first < lo < first + 3:
            return first + 3
    return lo


def sales_room(c, d, warehouse, minute):
    rows = c.execute(
        text("""WITH sold AS (
      SELECT command->>'component_id' component_id,command->>'warehouse_id' warehouse_id,
      sum((command->>'units')::int) n FROM serving.business_events
      WHERE day=:d AND state='applied' AND command->>'kind'='sale' GROUP BY 1,2)
      SELECT component_id,warehouse_id,ceil(avg_daily_usage*0.25)::int AS cap,coalesce(n,0) sold
      FROM dwh.fact_inventory_daily LEFT JOIN sold USING(component_id,warehouse_id)
      WHERE date=:d AND (:w='' OR warehouse_id=:w) AND avg_daily_usage>0
      ORDER BY 1,2"""),
        dict(d=d, w=warehouse),
    ).all()
    ready = []
    remaining = 0
    for r in rows:
        remaining += max(0, r.cap - r.sold)
        if r.cap > r.sold:
            room = released(d, r.component_id, r.warehouse_id, r.cap, minute) - r.sold
            if room > 0:
                ready.append((r.component_id, r.warehouse_id, room))
    return ready, remaining


def activity(c, cfg):
    day_now = day(c)
    if not day_now:
        return "Waiting for inventory"
    if not cfg.enabled:
        return "Paused"
    if not running(c):
        return "Waiting for simulation clock"
    if os.getenv("OPERATING_MODE") == "real":
        from supplypulse.streaming.calendar_day import today

        if day_now != today():
            return "Waiting for calendar update"
    if c.scalar(text("SELECT EXISTS(SELECT 1 FROM serving.business_events WHERE state IN ('sent','pending'))")):
        return "Processing a queued event"
    ready, remaining = sales_room(c, day_now, cfg.warehouse, clock_minute())
    if ready:
        return f"Active · {remaining} sales units remaining today"
    if c.scalar(
        text("""SELECT EXISTS(SELECT 1 FROM serving.business_events
        WHERE state='applied' AND touched>now()-:secs*interval '1 second')"""),
        dict(secs=cfg.seconds + 10),
    ):
        return "Active · recent event applied"
    if remaining:
        return f"Waiting for eligible events · {remaining} sales units remaining today"
    return "Daily sales limit reached · monitoring orders and shipments"


# Use the same inventory position and replenishment trigger as factory.movement.
REORDER = """i.on_hand+i.on_order<=greatest(coalesce(i.reorder_point,0),
    i.safety_stock+ceil(i.avg_daily_usage*greatest(2,coalesce(nullif(s.contract_lead_time_days,0),14))))
    AND i.avg_daily_usage>0 AND s.is_primary AND NOT EXISTS(SELECT 1 FROM dwh.fact_orders o
    WHERE o.po_date=:d AND o.component_id=i.component_id AND o.warehouse_id=i.warehouse_id)"""


def shipment_choice(c, d, cfg, rng, minute, used=()):
    rows = (
        c.execute(
            text("""SELECT o.component_id,o.warehouse_id,o.order_id,o.supplier_id,
        s.shipment_id,s.promised_arrival,o.promised_date,s.status,s.source_updated_at,
        prior.command AS last_event, prior.touched
        FROM dwh.fact_orders o JOIN dwh.fact_shipments s USING(order_id)
        LEFT JOIN LATERAL (SELECT command,touched FROM serving.business_events e
          WHERE e.day=:d AND e.state='applied' AND e.command->>'shipment_id'=s.shipment_id
          ORDER BY touched DESC LIMIT 1) prior ON true
        WHERE (:w='' OR o.warehouse_id=:w) AND s.actual_arrival IS NULL AND s.ship_date<=:d
        AND s.status IN ('in_transit','delayed') AND o.status IN ('in_transit','partial','open')
        AND o.promised_date IS NOT NULL AND coalesce(o.qty_received,0)<o.qty_ordered
        AND (s.promised_arrival<=:d+5 OR prior.command->>'kind'='delay')"""),
            dict(d=d, w=cfg.warehouse),
        )
        .mappings()
        .all()
    )
    rows = list(rows)
    rng.shuffle(rows)
    for r in rows:
        if (r["component_id"], r["warehouse_id"]) in used:
            continue
        sid = r["shipment_id"]
        eta = r["promised_arrival"]
        if not eta:
            continue
        p = {k: r[k] for k in ("component_id", "warehouse_id", "order_id", "supplier_id", "shipment_id")}
        prior = r["last_event"]
        if prior:
            if minute < 1440 and datetime.now(timezone.utc) - r["touched"] < timedelta(minutes=30):
                continue
            if prior["kind"] == "receipt" and prior.get("partial") and eta <= d:
                return dict(p, kind="receipt", partial=False)
            # Only revise the simulator's own outstanding delay, never a later manual change.
            if (
                prior["kind"] == "delay"
                and prior.get("eta") == str(eta)
                and r["status"] == "delayed"
                and eta > max(d + timedelta(days=1), r["promised_date"])
                and slot(f"recovery:{d}:{sid}", 0, 100) < cfg.reliability
                and minute >= slot(f"followup:{d}:{sid}", 0, 1434)
            ):
                return dict(
                    p,
                    kind="recovery",
                    previous_eta=str(eta),
                    eta=str(eta - timedelta(days=1)),
                    revision=str(r["source_updated_at"]),
                )
            continue
        if minute < slot(f"shipment:{d}:{sid}", 0, 1434):
            continue
        # Draw once per shipment and day. Repeated polls must not force every shipment late.
        if slot(f"shock:{d}:{sid}", 0, 100) < cfg.disruption or slot(f"late:{d}:{sid}", 0, 100) >= cfg.reliability:
            revised = max(d, eta, r["promised_date"]) + timedelta(days=rng.randint(1, 3))
            days = (revised - max(d, r["promised_date"])).days
            if days <= 30:
                return dict(p, kind="delay", days=days, eta=str(revised))
        if eta <= d:
            return dict(p, kind="receipt", partial=rng.random() < 0.4)
    return None


def choose(c, d, cfg, rng, used=()):
    args = dict(d=d, w=cfg.warehouse)
    minute = clock_minute()
    shipment = shipment_choice(c, d, cfg, rng, minute, used)
    if shipment:
        return shipment
    points = (
        c.execute(
            text(
                """SELECT i.component_id,i.warehouse_id FROM dwh.fact_inventory_daily i
        JOIN dwh.supplier_components s USING(component_id)
        WHERE i.date=:d AND (:w='' OR i.warehouse_id=:w) AND """
                + REORDER
                + " ORDER BY i.on_hand,i.component_id,i.warehouse_id"
            ),
            args,
        )
        .mappings()
    )
    for point in points:
        if (point.component_id, point.warehouse_id) not in used:
            return dict(point, kind="reorder")
    orders = c.execute(
        text("""SELECT o.order_id,o.component_id,o.warehouse_id FROM dwh.fact_orders o
        WHERE o.status='open' AND o.source='factory_simulation' AND o.po_date=:d
        AND coalesce(o.qty_received,0)<o.qty_ordered
        AND (:w='' OR o.warehouse_id=:w) AND NOT EXISTS
        (SELECT 1 FROM dwh.fact_shipments s WHERE s.order_id=o.order_id)
        ORDER BY o.order_id"""),
        args,
    ).mappings()
    for order in orders:
        if (order.component_id, order.warehouse_id) in used:
            continue
        if minute >= slot(f"dispatch:{d}:{order['order_id']}", 0, 1434):
            return dict(order, kind="dispatch")
    ready, _ = sales_room(c, d, cfg.warehouse, minute)
    ready = [r for r in ready if r[:2] not in used]
    if ready:
        component, warehouse, room = rng.choice(ready)
        # A rush draws from released demand only. Never borrow from tomorrow.
        rush = cfg.intensity != "light" and room >= 3
        units = min(room, 6) if rush else rng.randint(1, min(room, {"light": 1, "normal": 2, "busy": 4}[cfg.intensity]))
        return dict(kind="sale", component_id=component, warehouse_id=warehouse, units=units, rush=rush)


def batch(c, d, cfg, rng):
    used = set()
    for _ in range({"light": 1, "normal": 3, "busy": 5}[cfg.intensity]):
        cmd = choose(c, d, cfg, rng, used)
        if not cmd:
            break
        used.add((cmd["component_id"], cmd["warehouse_id"]))
        yield cmd


def snapshot(c, d, cmd):
    row = c.execute(text("""SELECT i.on_hand, r.score FROM dwh.fact_inventory_daily i
        LEFT JOIN serving.risk_scores_stockpoint r ON r.component_id=i.component_id
            AND r.warehouse_id=i.warehouse_id AND r.as_of_date=i.date
        WHERE i.component_id=:component_id AND i.warehouse_id=:warehouse_id AND i.date=:day"""),
        dict(cmd, day=d)).first()
    return [float(v) if v is not None else None for v in row] if row else [None, None]


def execute(c, d, key, p):
    from supplypulse.api.continuous import Sales
    from supplypulse.api.deliveries import Delivery, record_delivery
    from supplypulse.risk.receipts import outstanding_receipts
    from supplypulse.streaming.erp import sale
    from supplypulse.streaming.events import Shipment, ShipmentEvent
    from supplypulse.streaming.processing import update

    point = dict(component_id=p["component_id"], warehouse_id=p["warehouse_id"])
    if p["kind"] == "sale":
        sold = c.scalar(
            text("""SELECT coalesce(sum((command->>'units')::int),0) FROM serving.business_events
            WHERE day=:d AND state='applied' AND command->>'kind'='sale' AND command->>'component_id'=:component_id
            AND command->>'warehouse_id'=:warehouse_id"""),
            dict(point, d=d),
        )
        cap = c.scalar(
            text("""SELECT ceil(avg_daily_usage*0.25) FROM dwh.fact_inventory_daily
            WHERE date=:d AND component_id=:component_id AND warehouse_id=:warehouse_id"""),
            dict(point, d=d),
        )
        if cap is None or sold + p["units"] > released(d, point["component_id"], point["warehouse_id"], int(cap), clock_minute()):
            return None
        result = sale(c, Sales(date=d, reference="event-" + key, items=[dict(point, units=p["units"])]), "factory")
        return f"{p['units']} requested, {result['shortage']} short"
    if p["kind"] in {"dispatch", "reorder"}:
        from supplypulse.streaming.factory import _dispatch, _record_plans, movement

        stamp = datetime.combine(d, datetime.now(timezone.utc).time(), tzinfo=timezone.utc)
        if p["kind"] == "dispatch":
            if not _dispatch(c, d, stamp, order_id=p["order_id"]):
                return None
            note = f"Dispatched {p['order_id']}"
        else:
            r = (
                c.execute(
                    text(
                        """SELECT i.*,s.supplier_id,s.contract_lead_time_days,b.unit_cost
               FROM dwh.fact_inventory_daily i JOIN dwh.supplier_components s USING(component_id)
               JOIN dwh.dim_component b USING(component_id)
               WHERE i.date=:d AND i.component_id=:component_id AND i.warehouse_id=:warehouse_id AND """
                        + REORDER
                        + " FOR UPDATE OF i"
                    ),
                    dict(point, d=d),
                )
                .mappings()
                .first()
            )
            if not r:
                return None
            lead = max(2, int(r.contract_lead_time_days or 14))
            qty = movement(r.on_hand, 0, 0, r.on_order, r.reorder_point, r.safety_stock, r.avg_daily_usage, lead)["ordered"]
            from supplypulse.streaming.network import capacity
            qty = capacity(c, d, r.component_id, r.supplier_id, qty)
            if not qty:
                return None
            params = dict(
                point,
                d=d,
                order="EV-" + UUID(key).hex[:20],
                supplier=r.supplier_id,
                qty=qty,
                cost=r.unit_cost,
                due=d + timedelta(days=lead),
                stamp=stamp,
            )
            c.execute(
                text("""INSERT INTO dwh.fact_orders(order_id,po_date,supplier_id,component_id,warehouse_id,
                qty_ordered,qty_received,unit_price,promised_date,status,source,state_date,source_updated_at)
                VALUES (:order,:d,:supplier,:component_id,:warehouse_id,:qty,0,:cost,:due,
                        'open','factory_simulation',:d,:stamp)"""),
                params,
            )
            c.execute(
                text("""UPDATE dwh.fact_inventory_daily SET on_order=on_order+:qty WHERE date=:d
                         AND component_id=:component_id AND warehouse_id=:warehouse_id"""),
                params,
            )
            note = f"Ordered {qty} on {params['order']}"
        _record_plans(c, stamp)
        rescore(c, d)
        return note
    lots = outstanding_receipts(c, d, **point)
    lots = lots[(lots.shipment_id == p["shipment_id"]) & (lots.order_id == p["order_id"])]
    if len(lots) != 1 or not lots.outstanding_qty.iloc[0] > 0:
        return None
    lot = lots.iloc[0]
    if p["kind"] == "recovery":
        from supplypulse.streaming.factory import _record_plans

        eta = datetime.fromisoformat(p["eta"]).date()
        if not d < eta < lot.promised_date.date() or str(lot.promised_date.date()) != p["previous_eta"]:
            return None
        # A faster ETA changes the inbound plan only. Stock changes on receipt.
        stamp = c.scalar(
            text("""UPDATE dwh.fact_shipments s SET promised_arrival=:eta,
            status=CASE WHEN :eta>o.promised_date THEN 'delayed' ELSE 'in_transit' END,
            source_updated_at=greatest((:d+(clock_timestamp() AT TIME ZONE 'UTC')::time) AT TIME ZONE 'UTC',
                s.source_updated_at+interval '1 microsecond')
            FROM dwh.fact_orders o WHERE s.order_id=o.order_id AND s.order_id=:order_id
            AND s.shipment_id=:shipment_id AND s.status='delayed' AND s.actual_arrival IS NULL
            AND o.supplier_id=:supplier_id AND o.component_id=:component_id AND o.warehouse_id=:warehouse_id
            AND s.source_updated_at=cast(:revision AS timestamptz) AND :eta>=o.promised_date
            AND s.promised_arrival=cast(:previous_eta AS date) RETURNING s.source_updated_at"""),
            dict(p, d=d, eta=eta),
        )
        if not stamp:
            return None
        if stamp.astimezone(timezone.utc).date() != d:
            raise ValueError("Snapshot time exhausted")
        _record_plans(c, stamp)
        rescore(c, d)
        return f"{p['shipment_id']} ETA improved from {p['previous_eta']} to {eta}"
    if p["kind"] == "receipt":
        if lot.promised_date.date() > d:
            return None
        qty = int(lot.outstanding_qty)
        units = max(1, qty // 2) if p["partial"] else qty
        record_delivery(
            c,
            Delivery(
                **point,
                request_id=UUID(key),
                as_of_date=d,
                order_id=p["order_id"],
                shipment_id=p["shipment_id"],
                outstanding_qty=qty,
                units=units,
            ),
            "factory",
        )
        return f"{units} received on {p['order_id']}"
    eta = datetime.fromisoformat(p["eta"]).date()
    if eta <= lot.promised_date.date():
        return None
    payload = Shipment(
        **point,
        supplier_id=p["supplier_id"],
        shipment_id=p["shipment_id"],
        expected_date=eta,
        delay_days=p["days"],
        status="delayed",
    )
    event = ShipmentEvent(
        event_id=UUID(key),
        event_timestamp=datetime.now(timezone.utc),
        snapshot=d,
        source="supplypulse.synthetic",
        schema_version=1,
        event_type="shipment.delay",
        entity_id=p["shipment_id"],
        payload=payload,
    )
    if not update(c, event, dict(payload.model_dump(), day=d)):
        return None
    rescore(c, d)
    return f"{p['shipment_id']} expected {eta}"


def consume(engine, key):
    with engine.begin() as c:
        c.execute(text("SELECT pg_advisory_xact_lock(7823462)"))
        row = c.execute(
            text("""SELECT day,command FROM serving.business_events
             WHERE id=:k AND state IN ('pending','sent') FOR UPDATE"""),
            dict(k=key),
        ).first()
        if not row:
            return
        cfg = Settings(**c.scalar(text("SELECT config FROM serving.business_control")))
        changes = None
        state, note = "cancelled", "Paused, stale date or changed order"
        if (
            cfg.enabled
            and running(c)
            and row.day == day(c)
            and (not cfg.warehouse or cfg.warehouse == row.command["warehouse_id"])
        ):
            try:
                with c.begin_nested():
                    before = snapshot(c, row.day, row.command)
                    result = execute(c, row.day, key, row.command)
                    if result:
                        changes = json.dumps({"before": before, "after": snapshot(c, row.day, row.command)})
                        state, note = "applied", result
            except Exception as exc:
                logging.exception("Intraday event %s", key)
                state, note = "failed", type(exc).__name__
        c.execute(
            text("""UPDATE serving.business_events SET state=:s,note=:n,touched=clock_timestamp(),
                    changes=cast(:changes as jsonb), attempts=attempts+1 WHERE id=:k"""),
            dict(k=key, s=state, n=note, changes=changes),
        )


def queue(c):
    row = c.execute(
        text("""UPDATE serving.business_control SET heartbeat=now()
         RETURNING config,due<=now() ready""")
    ).one()
    cfg = Settings(**row.config)
    if not cfg.enabled or not running(c):
        return
    old = c.execute(
        text("""SELECT id,state='pending' OR touched<now()-interval '60 seconds' resend
        FROM serving.business_events WHERE state IN ('pending','sent') ORDER BY created, (state='sent') DESC,id LIMIT 1""")
    ).first()
    if old:
        return str(old.id) if old.resend else None
    if not row.ready:
        return
    d = day(c)
    if os.getenv("OPERATING_MODE") == "real":
        from supplypulse.streaming.calendar_day import today

        if d != today():
            return
    first = None
    c.execute(text("UPDATE serving.business_control SET due=now()+:n*interval '1 second'"), dict(n=cfg.seconds))
    for cmd in batch(c, d, cfg, random.SystemRandom()):
        key = str(uuid4())
        first = first or key
        c.execute(
            text("""INSERT INTO serving.business_events(id,day,command)
          VALUES(:k,:d,cast(:p as jsonb))"""),
            dict(k=key, d=d, p=json.dumps(cmd)),
        )
    return first


def main():
    from confluent_kafka import Consumer, KafkaError, Producer
    from confluent_kafka.admin import AdminClient, NewTopic

    from supplypulse.db import get_engine

    if not active() or os.getenv("OPERATING_MODE") not in ("real", "simulation"):
        raise RuntimeError("Requires a synthetic factory")
    engine = get_engine()
    with engine.begin() as c:
        c.execute(text("SELECT pg_advisory_xact_lock(7823490)"))
        setup(c)
    from supplypulse.streaming.quotes import refresh

    with engine.begin() as c:
        c.execute(text("SELECT pg_advisory_xact_lock(7823462)"))
        refresh(c, day(c))
    topic = "operations-" + engine.url.database
    opts = {"bootstrap.servers": os.environ["KAFKA_BOOTSTRAP"]}
    admin = AdminClient(opts)
    try:
        admin.create_topics([NewTopic(topic, 1, 1)])[topic].result()
    except Exception as exc:
        if exc.args[0].code() != KafkaError.TOPIC_ALREADY_EXISTS:
            raise
    producer = Producer({**opts, "enable.idempotence": True, "message.timeout.ms": 10000})
    consumer = Consumer({**opts, "group.id": topic, "enable.auto.commit": False, "auto.offset.reset": "earliest"})
    consumer.subscribe([topic])
    check = 0
    try:
        while True:
            if time.monotonic() >= check:
                check = time.monotonic() + 3
                with engine.begin() as c:
                    key = queue(c)
                if key:
                    errors = []
                    producer.produce(topic, key=key, value=key, on_delivery=lambda err, msg, target=errors: target.append(err))
                    if producer.flush(12) or not errors or errors[0]:
                        raise RuntimeError("Kafka did not confirm operation")
                    with engine.begin() as c:
                        c.execute(
                            text("""UPDATE serving.business_events SET state='sent',touched=now()
                            WHERE id=:k AND state='pending'"""),
                            dict(k=key),
                        )
            msg = consumer.poll(1)
            if msg and not msg.error():
                try:
                    key = str(UUID(msg.value().decode()))
                except (ValueError, AttributeError):
                    logging.warning("Ignoring malformed operation ID")
                else:
                    consume(engine, key)
                consumer.commit(message=msg, asynchronous=False)
    finally:
        consumer.close()


if __name__ == "__main__":
    main()
