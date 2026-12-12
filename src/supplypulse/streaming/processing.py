"""Apply one validated observation and its derived scores atomically."""

import json
import time
from functools import lru_cache

import pandas as pd
from sqlalchemy import text

from supplypulse.features.build_features import demand_statistics
from supplypulse.models.score import Models
from supplypulse.risk.delivery_refresh import refresh_scope
from supplypulse.streaming.events import Demand, Inventory, Shipment, Supplier

POINT = "component_id=:component_id AND warehouse_id=:warehouse_id"
SCORE = text(f"SELECT score FROM serving.risk_scores_stockpoint WHERE {POINT} AND as_of_date=:day")
models = lru_cache(maxsize=1)(Models)


def update(conn, event, k):
    p = event.payload
    if isinstance(p, Inventory):
        if p.status != ("below_safety" if p.on_hand < p.safety_stock else "sufficient"):
            raise ValueError("Inconsistent count")
        if (
            conn.execute(text(f"SELECT safety_stock FROM dwh.fact_inventory_daily WHERE {POINT} AND date=:day"), k).scalar_one()
            != p.safety_stock
        ):
            raise ValueError("Safety stock changed")
        result = conn.execute(
            text(f"""UPDATE dwh.fact_inventory_daily SET on_hand=:on_hand
            WHERE {POINT} AND date=:day AND safety_stock=:safety_stock AND on_hand<>:on_hand"""),
            k,
        )
        return result.rowcount > 0
    if isinstance(p, Demand):
        if conn.scalar(text(f"SELECT demand_qty FROM dwh.fact_demand_daily WHERE {POINT} AND date=:day"), k) == p.quantity:
            return False
        conn.execute(
            text("""INSERT INTO dwh.fact_demand_daily(date,warehouse_id,component_id,demand_qty,promo_flag)
            VALUES (:day,:warehouse_id,:component_id,:quantity,false)
            ON CONFLICT (date,warehouse_id,component_id) DO UPDATE SET demand_qty=excluded.demand_qty"""),
            k,
        )
        dem = (
            pd.read_sql(
                text(f"""SELECT component_id,demand_qty FROM dwh.fact_demand_daily
            WHERE {POINT} AND date<=:day ORDER BY date DESC LIMIT 28"""),
                conn,
                params=k,
            )
            .iloc[::-1]
            .copy()
        )
        demand_statistics(dem, ["component_id"])
        fields = ["dem_mean_28d", "dem_std_28d", "dem_growth"]
        if dem[fields].iloc[-1].isna().any():
            raise ValueError("Insufficient demand history")
        conn.execute(
            text(f"""UPDATE features.stockpoint_daily SET dem_mean_28d=:dem_mean_28d,
            dem_std_28d=:dem_std_28d,dem_growth=:dem_growth WHERE {POINT} AND as_of_date=:day"""),
            {**k, **dem[fields].iloc[-1].to_dict()},
        )
    elif isinstance(p, Supplier):
        # A replacement reading of one ongoing incident, not a new incident every tick.
        last = conn.execute(
            text("""SELECT (details->'payload'->>'severity')::int FROM serving.processed_events
            WHERE topic='supplier-events' AND entity_id=:supplier_id AND processing_status='processed'
            AND details->>'snapshot'=cast(:day AS text) ORDER BY event_timestamp DESC LIMIT 1"""),
            k,
        ).scalar()
        if last == p.severity:
            return False
        result = conn.execute(
            text("""UPDATE features.supplier_daily
            SET event_sev_14d=coalesce(event_sev_14d,0)+:delta,event_cnt_14d=coalesce(event_cnt_14d,0)+:added
            WHERE as_of_date=:day AND supplier_id=:supplier_id"""),
            {**k, "delta": p.severity - (last or 0), "added": int(last is None)},
        )
        if not result.rowcount:
            raise ValueError("Missing supplier")
    elif isinstance(p, Shipment):
        row = (
            conn.execute(
                text("""SELECT s.*,o.promised_date FROM dwh.fact_shipments s JOIN dwh.fact_orders o USING(order_id)
            WHERE s.shipment_id=:shipment_id AND o.component_id=:component_id AND o.supplier_id=:supplier_id
              AND o.warehouse_id=:warehouse_id AND s.ship_date<=:day AND s.actual_arrival IS NULL
              AND s.status IN ('in_transit','delayed') FOR UPDATE"""),
                k,
            )
            .mappings()
            .one()
        )
        if (p.expected_date - max(row["promised_date"], event.snapshot)).days != p.delay_days:
            raise ValueError("Invalid revised date")
        if row["promised_arrival"] == p.expected_date and row["status"] == p.status:
            return False
        cols = """shipment_id,source_updated_at,ship_date,promised_arrival,actual_arrival,qty_shipped,qty_received,
                  status,origin_port,destination_port,batch_id"""
        # The preserve_legacy_plan trigger keeps the previous plan.
        stamp = conn.execute(
            text("""UPDATE dwh.fact_shipments SET promised_arrival=:expected_date,status=:status,
            source_updated_at=greatest((:day+(clock_timestamp() AT TIME ZONE 'UTC')::time) AT TIME ZONE 'UTC',
                source_updated_at+interval '1 microsecond')
            WHERE shipment_id=:shipment_id RETURNING source_updated_at AT TIME ZONE 'UTC'"""),
            k,
        ).scalar_one()
        if stamp.date() != event.snapshot:
            raise ValueError("Snapshot time exhausted")
        conn.execute(
            text(f"""INSERT INTO dwh.shipment_plan_revision({cols})
            SELECT {cols} FROM dwh.fact_shipments WHERE shipment_id=:shipment_id"""),
            k,
        )
    return True


def process(engine, e, meta):
    start = time.perf_counter()
    k = {**e.payload.model_dump(), "day": e.snapshot}
    params = dict(meta, uid=str(e.event_id), kind=e.event_type, entity=e.entity_id, stamp=e.event_timestamp)
    with engine.begin() as conn:
        conn.execute(text("SET LOCAL statement_timeout='15s'"))
        conn.execute(text("SELECT pg_advisory_xact_lock(7823462)"))
        inserted = conn.execute(
            text("""INSERT INTO serving.processed_events
            (event_id,topic,partition_id,offset_id,event_type,entity_id,event_timestamp,processing_status)
            VALUES (:uid,:topic,:part,:pos,:kind,:entity,:stamp,'pending') ON CONFLICT DO NOTHING"""),
            params,
        )
        if not inserted.rowcount:
            return "duplicate"
        if not conn.execute(
            text(f"""SELECT 1 FROM dwh.fact_inventory_daily WHERE {POINT}
            AND date=:day AND date=(SELECT max(date) FROM dwh.fact_inventory_daily)
            AND EXISTS (SELECT 1 FROM dwh.supplier_components WHERE supplier_id=:supplier_id AND component_id=:component_id
                AND is_primary)"""),
            k,
        ).scalar():
            raise ValueError("Unknown stockpoint, supplier or date")
        stale = conn.execute(
            text("""SELECT 1 FROM serving.processed_events WHERE entity_id=:entity AND topic=:topic
            AND processing_status IN ('processed','unchanged') AND event_timestamp>=:stamp LIMIT 1"""),
            params,
        ).scalar()
        # When a planner receives goods during a backlog, an older count must not erase the receipt.
        if isinstance(e.payload, Inventory):
            stale = stale or conn.scalar(
                text("""SELECT EXISTS(SELECT 1 FROM serving.audit_log
                WHERE action='record_delivery' AND event_time > :stamp
                AND details->'request'->>'component_id'=:component_id
                AND details->'request'->>'warehouse_id'=:warehouse_id)"""),
                dict(k, stamp=e.event_timestamp),
            )
        before = conn.execute(SCORE, k).scalar_one()
        status = "stale" if stale else "unchanged"
        alerts = []
        if not stale and update(conn, e, k):
            high = conn.execute(text("SELECT coalesce(max(alert_id),0) FROM serving.alerts")).scalar_one()
            refresh_scope(conn, k, model=models(), delivery=False)
            alerts = list(
                conn.execute(
                    text("SELECT alert_id FROM serving.alerts WHERE alert_id>:high AND xmin=pg_current_xact_id()::text::xid"),
                    {"high": high},
                ).scalars()
            )
            status = "processed"
        details = dict(
            snapshot=str(e.snapshot),
            payload=e.payload.model_dump(mode="json"),
            before=before,
            after=conn.execute(SCORE, k).scalar_one(),
            alerts=alerts,
        )
        conn.execute(
            text("""UPDATE serving.processed_events SET processing_status=:status, latency_ms=:ms,
            alerts_generated=:alerts,details=cast(:details AS jsonb),processed_at=clock_timestamp() WHERE event_id=:uid"""),
            dict(params, status=status, ms=1000 * (time.perf_counter() - start), alerts=len(alerts), details=json.dumps(details)),
        )
    return status
