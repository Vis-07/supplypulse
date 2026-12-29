"""Advance the entire synthetic portfolio by a single business date in one transaction."""

import hashlib
import json
import math
import os
import random
from collections import Counter
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
from sqlalchemy import text

from supplypulse.features.build_features import build_stockpoint_features, build_supplier_features, load_inputs
from supplypulse.ingestion.common import copy_df
from supplypulse.models.forecast import _seasonal_fallback
from supplypulse.models.score import score_frames, score_open_shipments
from supplypulse.risk.delivery_refresh import _alerts
from supplypulse.risk.receipts import outstanding_receipts
from supplypulse.streaming.control import factory_mode


def movement(opening, received, demand, outstanding, reorder, safety, usage, lead):
    """Unfilled requests are lost demand. Replenish only the uncovered inventory position."""
    available = opening + received
    consumed = min(available, demand)
    closing = available - consumed
    position = closing + outstanding
    trigger = max(reorder or 0, safety + math.ceil(usage * lead))
    ordered = trigger + math.ceil(usage * 7) - position if position <= trigger else 0
    return dict(
        opening=opening,
        received=received,
        demand=demand,
        consumed=consumed,
        shortage=demand - consumed,
        closing=closing,
        ordered=ordered,
        on_order=outstanding + ordered,
    )


def _record_plans(conn, stamp):
    conn.execute(
        text("""INSERT INTO dwh.order_plan_revision
        (order_id,source_updated_at,qty_ordered,promised_date,qty_received,status,batch_id)
        SELECT order_id,source_updated_at,qty_ordered,promised_date,qty_received,status,batch_id
        FROM dwh.fact_orders WHERE source_updated_at=:stamp ON CONFLICT DO NOTHING"""),
        dict(stamp=stamp),
    )
    conn.execute(
        text("""INSERT INTO dwh.order_state_daily(order_id,state_date,qty_received,status)
        SELECT order_id,state_date,qty_received,status FROM dwh.fact_orders WHERE source_updated_at=:stamp
        ON CONFLICT (order_id,state_date) DO UPDATE SET qty_received=excluded.qty_received,status=excluded.status"""),
        dict(stamp=stamp),
    )
    conn.execute(
        text("""INSERT INTO dwh.shipment_plan_revision
        (shipment_id,source_updated_at,ship_date,promised_arrival,actual_arrival,qty_shipped,qty_received,
         status,origin_port,destination_port,batch_id)
        SELECT shipment_id,source_updated_at,ship_date,promised_arrival,actual_arrival,qty_shipped,qty_received,
               status,origin_port,destination_port,batch_id FROM dwh.fact_shipments
        WHERE source_updated_at=:stamp ON CONFLICT DO NOTHING"""),
        dict(stamp=stamp),
    )


def _archive_originals(conn, ids, stamp):
    # The legacy views stop exposing the initial history as soon as a row is updated.
    if not ids:
        return
    conn.execute(
        text("""INSERT INTO dwh.order_plan_revision
        (order_id,source_updated_at,qty_ordered,promised_date,qty_received,status,batch_id)
        SELECT * FROM dwh.legacy_order_plan WHERE order_id=ANY(:ids)
        AND source_updated_at<:stamp ON CONFLICT DO NOTHING"""),
        dict(ids=ids, stamp=stamp),
    )
    conn.execute(
        text("""INSERT INTO dwh.shipment_plan_revision
        (shipment_id,source_updated_at,ship_date,promised_arrival,actual_arrival,qty_shipped,qty_received,
         status,origin_port,destination_port,batch_id)
        SELECT shipment_id,ship_date::timestamp AT TIME ZONE 'UTC',ship_date,promised_arrival,actual_arrival,
               qty_shipped,qty_received,status,origin_port,destination_port,batch_id FROM dwh.fact_shipments
        WHERE order_id=ANY(:ids) AND source_updated_at IS NULL AND actual_arrival IS NULL
        AND ship_date IS NOT NULL ON CONFLICT DO NOTHING"""),
        dict(ids=ids),
    )


def _arrivals(conn, day, stamp, seed):
    # Allocate remaining balances with the same point-in-time rules as the planner.
    lots = outstanding_receipts(conn, day)
    received = Counter()
    receipts = []
    due = []
    for lot in lots.itertuples():
        if pd.isna(lot.promised_date) or pd.isna(lot.outstanding_qty) or pd.isna(lot.shipment_id):
            continue
        rng = random.Random(f"{seed}:arrival:{lot.shipment_id}")
        lag = rng.choice([0, 0, 0, 0, 1, 2, 4])
        if lot.promised_date.date() + timedelta(days=lag) <= day:
            due.append(lot)
    _archive_originals(conn, [lot.order_id for lot in due], stamp)
    for lot in due:
        units = int(lot.outstanding_qty)
        values = dict(day=day, stamp=stamp, units=units, shipment=lot.shipment_id, order=lot.order_id)
        shipment = conn.execute(
            text("""UPDATE dwh.fact_shipments SET actual_arrival=:day,
            qty_shipped=coalesce(qty_shipped,:units), qty_received=:units, status='delivered',
            delay_days=:day-promised_arrival, source_updated_at=:stamp
            WHERE shipment_id=:shipment AND actual_arrival IS NULL AND ship_date<=:day
            AND (source_updated_at IS NULL OR source_updated_at<:stamp)"""),
            values,
        )
        order = conn.execute(
            text("""UPDATE dwh.fact_orders SET qty_received=coalesce(qty_received,0)+:units,
            status=CASE WHEN coalesce(qty_received,0)+:units=qty_ordered THEN 'delivered' ELSE 'partial' END,
            state_date=:day,source_updated_at=:stamp WHERE order_id=:order
            AND coalesce(qty_received,0)+:units<=qty_ordered AND (source_updated_at IS NULL OR source_updated_at<=:stamp)
            AND status IN ('in_transit','partial','open')"""),
            values,
        )
        if shipment.rowcount != 1 or order.rowcount != 1:
            raise ValueError(f"Unreconciled shipment {lot.shipment_id}")
        received[lot.component_id, lot.warehouse_id] += units
        receipts.append(dict(order=lot.order_id, shipment=lot.shipment_id, units=units))
    return received, receipts


def _dispatch(conn, day, stamp, order_id=None):
    # Reuse the last known lane and carrier for this supplier when available.
    params = dict(day=day, stamp=stamp, target=order_id)
    ships = (
        conn.execute(
            text("""INSERT INTO dwh.fact_shipments
        (shipment_id,order_id,ship_date,promised_arrival,status,qty_shipped,source,source_updated_at,
         carrier_id,mode,origin_port,destination_port,route_chokepoints)
        SELECT 'SH-'||o.order_id,o.order_id,:day,
          CASE WHEN o.promised_date>:day THEN o.promised_date ELSE :day+7 END,
          'in_transit',o.qty_ordered-coalesce(o.qty_received,0),
          'factory_simulation',:stamp,coalesce(l.carrier_id,(SELECT min(carrier_id) FROM dwh.dim_carrier)),
          coalesce(l.mode,'road'),l.origin_port,l.destination_port,l.route_chokepoints
        FROM dwh.fact_orders o LEFT JOIN LATERAL (
          SELECT s.* FROM dwh.fact_shipments s JOIN dwh.fact_orders prev USING(order_id)
          WHERE prev.supplier_id=o.supplier_id AND prev.warehouse_id=o.warehouse_id AND s.ship_date<:day
          ORDER BY s.ship_date DESC,s.shipment_id LIMIT 1) l ON true
        WHERE ((o.source='factory_simulation' AND o.status='open') OR o.status='partial')
        AND ((cast(:target AS text) IS NULL AND o.po_date<:day)
             OR (o.order_id=:target AND o.po_date<=:day))
        AND coalesce(o.qty_received,0)<o.qty_ordered
        AND (o.source_updated_at IS NULL OR o.source_updated_at<:stamp)
        AND NOT EXISTS (SELECT 1 FROM dwh.fact_shipments s WHERE s.order_id=o.order_id
            AND (s.actual_arrival IS NULL OR s.shipment_id='SH-'||o.order_id))
        RETURNING order_id"""),
            params,
        )
        .scalars()
        .all()
    )
    if ships:
        # Split large standard factory consignments across two dated lots.
        conn.execute(text("""WITH first_lot AS (
            UPDATE dwh.fact_shipments s SET qty_shipped=(s.qty_shipped*3)/4
            FROM dwh.fact_orders o WHERE o.order_id=s.order_id AND o.order_id=ANY(:ids)
              AND s.shipment_id='SH-'||o.order_id AND o.source='factory_simulation'
              AND o.order_id LIKE 'SIM-%' AND o.qty_received=0 AND s.qty_shipped>=250
            RETURNING s.*,o.qty_ordered AS total
        ) INSERT INTO dwh.fact_shipments(shipment_id,order_id,ship_date,promised_arrival,status,
            qty_shipped,source,source_updated_at,carrier_id,mode,origin_port,destination_port,route_chokepoints)
            SELECT shipment_id||'-B',order_id,ship_date,promised_arrival+2,status,total-qty_shipped,
                source,source_updated_at,carrier_id,mode,origin_port,destination_port,route_chokepoints FROM first_lot
        """), dict(ids=ships))
        _archive_originals(conn, ships, stamp)
        conn.execute(
            text("""UPDATE dwh.fact_orders SET status='in_transit',state_date=:day,source_updated_at=:stamp
            WHERE order_id=ANY(:ids)"""),
            dict(params, ids=ships),
        )
    return ships


def _balances(conn, day, stamp, seed, received, transfers=None):
    from supplypulse.streaming.network import capacity, open_routes

    plan = outstanding_receipts(conn, day)
    if plan.outstanding_qty.isna().any():
        raise ValueError("Reconcile unsized lots before advancing the simulation")
    inbound = plan.groupby(["component_id", "warehouse_id"]).outstanding_qty.sum().to_dict()
    points = (
        conn.execute(
            text("""SELECT i.*,s.supplier_id,s.contract_lead_time_days,c.unit_cost
        FROM dwh.fact_inventory_daily i JOIN dwh.dim_component c USING(component_id)
        LEFT JOIN dwh.supplier_components s ON s.component_id=i.component_id AND s.is_primary
        WHERE i.date=:prior ORDER BY i.component_id,i.warehouse_id"""),
            dict(prior=day - timedelta(days=1)),
        )
        .mappings()
        .all()
    )
    if transfers is None:
        transfers = Counter()
    points = [dict(x) for x in points]
    open_routes(conn, day, points, transfers)
    transit = {(r.component_id, r.destination): r.qty for r in conn.execute(text(
        "SELECT component_id,destination,sum(units) qty FROM dwh.factory_allocations "
        "WHERE state='in_transit' GROUP BY 1,2"))}
    rows = []
    for point in points:
        point = SimpleNamespace(**point)
        part, wh = point.component_id, point.warehouse_id
        if not point.supplier_id or point.avg_daily_usage <= 0:
            raise ValueError(f"Missing primary supplier or usage for {part} at {wh}")
        rng = random.Random(f"{seed}:{day}:{part}:{wh}")
        demand = round(point.avg_daily_usage * rng.uniform(0.65, 1.35) * (1.8 if rng.random() < 0.06 else 1))
        lead = max(2, int(point.contract_lead_time_days or 14))
        change = movement(
            point.on_hand + transfers[part, wh],
            received[part, wh],
            demand,
            int(inbound.get((part, wh), 0)) + transit.get((part, wh), 0),
            point.reorder_point,
            point.safety_stock,
            point.avg_daily_usage,
            lead,
        )
        change["opening"] = point.on_hand
        change["transfer_net"] = transfers[part, wh]
        ordered = capacity(conn, day, part, point.supplier_id, change["ordered"])
        change["deferred"] = change["ordered"] - ordered
        change["on_order"] -= change["deferred"]
        change["ordered"] = ordered
        order_id = f"SIM-{day:%Y%m%d}-{part}-{wh}" if ordered else None
        rows.append(dict(component_id=part, warehouse_id=wh, order_id=order_id, supplier_id=point.supplier_id, **change))
        params = dict(
            rows[-1],
            day=day,
            stamp=stamp,
            safety=point.safety_stock,
            reorder=point.reorder_point,
            usage=point.avg_daily_usage,
            cost=point.unit_cost,
            promise=day + timedelta(days=lead),
        )
        if order_id:
            conn.execute(
                text("""INSERT INTO dwh.fact_orders(order_id,po_date,supplier_id,component_id,warehouse_id,
                qty_ordered,qty_received,unit_price,promised_date,status,source,state_date,source_updated_at)
                VALUES (:order_id,:day,:supplier_id,:component_id,:warehouse_id,:ordered,0,:cost,:promise,
                        'open','factory_simulation',:day,:stamp)"""),
                params,
            )
        conn.execute(
            text("""INSERT INTO dwh.fact_inventory_daily(date,warehouse_id,component_id,on_hand,on_order,
            safety_stock,reorder_point,avg_daily_usage,source)
            VALUES (:day,:warehouse_id,:component_id,:closing,:on_order,:safety,:reorder,:usage,'factory_simulation')"""),
            params,
        )
        conn.execute(
            text("""INSERT INTO dwh.fact_demand_daily(date,warehouse_id,component_id,demand_qty,promo_flag,source)
            VALUES (:day,:warehouse_id,:component_id,:demand,false,'factory_simulation')"""),
            params,
        )
    if (not rows or sum(r["received"] for r in rows) != sum(received.values())
            or sum(r["transfer_net"] for r in rows) != sum(transfers.values())):
        raise ValueError("Incomplete warehouse coverage")
    return rows


def _rescore_day(conn, day, model, run_id):
    # Use only information available by the close of this day. Reuse the trained models.
    from supplypulse.streaming.champion import Challenger, selected
    from supplypulse.streaming.delay_models import selected_delays

    model = selected(conn, day, selected_delays(conn, day, model))
    if isinstance(model, Challenger):
        conn.execute(
            text("""INSERT INTO serving.model_score_provenance(model_version,metadata)
            VALUES (:v,cast(:m AS jsonb)) ON CONFLICT DO NOTHING"""),
            dict(v=model.version, m=json.dumps(model.provenance["stockpoint"])),
        )
    data = load_inputs(conn)
    end = pd.Timestamp(day)
    dates = pd.date_range(end=end, periods=166)
    data["inv"] = data["inv"][data["inv"].date == end].copy()
    data["dem"] = data["dem"][data["dem"].date.between(dates[-28], end)].copy()
    plan = outstanding_receipts(conn, day)
    plan["date"] = end
    plan["overdue"] = (end - plan.promised_date).dt.days.clip(lower=0)
    daily = build_supplier_features(data, dates, plan)
    su = daily[daily.as_of_date == end].reset_index(drop=True)
    sp = build_stockpoint_features(data, dates, su, plan)
    # A missing value widens integer columns to float. Preserve nulls and
    # serialize whole numbers as integers for PostgreSQL COPY.
    for column in ("unknown_qty_orders", "reorder_point", "on_order"):
        sp[column] = sp[column].astype("Int64")
    sp["days_to_stockout"] = None
    with conn.connection.cursor() as cur:
        copy_df(cur, su, "features.supplier_daily", list(su))
        copy_df(cur, sp, "features.stockpoint_daily", list(sp))
    sp, su, comp = score_frames(conn, model, sp, su)
    tr = score_open_shipments(conn, su, model, end)
    versions = {k: v["model_version"] for k, v in model.provenance.items()}
    hashes = {
        name: dict(rows=len(df), sha256=hashlib.sha256(df.to_json().encode()).hexdigest())
        for name, df in (("suppliers", su), ("stockpoints", sp), ("shipments", tr))
    }
    conn.execute(
        text("""INSERT INTO serving.scoring_runs(run_id,model_versions,input_fingerprints,code_sha256)
        VALUES (:run,cast(:versions AS jsonb),cast(:hashes AS jsonb),:code)"""),
        dict(
            run=run_id,
            versions=json.dumps(versions),
            hashes=json.dumps(hashes),
            code=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        ),
    )

    def append(cur, table, df, task, fields):
        if df.score.isna().any() or not df.score.between(0, 100).all():
            raise ValueError(f"Invalid {task} scores")
        copy_df(
            cur,
            df.assign(scoring_run_id=run_id, model_version=versions[task]),
            "serving.risk_scores_" + table,
            fields.split() + ["as_of_date", "score", "level", "model_version", "scoring_run_id"],
        )

    with conn.connection.cursor() as cur:
        append(
            cur,
            "stockpoint",
            sp.assign(p_stockout_14d=sp.p_stockout),
            "stockpoint",
            "component_id warehouse_id p_stockout_14d rule_score anomaly_score cover_days tti_days primary_supplier_id",
        )
        append(
            cur,
            "component",
            comp.assign(ml_disruption_prob=comp.p_stockout),
            "stockpoint",
            "component_id tti_days ml_disruption_prob",
        )
        append(
            cur,
            "supplier",
            su.assign(ml_disruption_prob=su.p_delay, anomaly_score=su.anomaly),
            "supplier",
            "supplier_id reliability_sub leadtime_sub inventory_sub financial_sub weather_sub country_sub "
            "event_sub dependency_sub port_sub rule_score ml_disruption_prob anomaly_score",
        )
        if not tr.empty:
            append(cur, "shipment", tr.assign(delay_prob=tr.p_delay_adj), "shipment", "shipment_id delay_prob")
        copy_df(
            cur,
            su.assign(entity_id=su.supplier_id, entity_type="supplier", anomaly_score=su.anomaly, is_anomaly=su.anomaly >= 0.98),
            "serving.anomalies",
            ["entity_type", "entity_id", "as_of_date", "anomaly_score", "is_anomaly"],
        )
        demand = data["dem"].groupby(["component_id", "date"], as_index=False).demand_qty.sum()
        forecasts = []
        for part, series in demand.groupby("component_id"):
            train = series.rename(columns={"date": "ds", "demand_qty": "y"})
            forecast = _seasonal_fallback(train, 30).rename(columns={"ds": "forecast_date"})
            forecasts.append(forecast.assign(component_id=part, generated_on=day, model_version="factory-weekday-28d"))
        output = pd.concat(forecasts, ignore_index=True)
        copy_df(cur, output, "serving.forecasts", list(output))
    _alerts(conn, day, set(sp.component_id), set(su.supplier_id))
    return {"stockpoints": len(sp), "suppliers": len(su), "shipments": len(tr), "forecasts": len(output)}


def advance(conn, prior, seed, model, run_id):
    """Called under the same transaction lock as planner deliveries."""
    if not factory_mode() or not conn.scalar(
        text("""SELECT EXISTS(SELECT 1 FROM dwh.erp_ingestion_registry
            WHERE source_system='synthetic_demo_restore' AND entity_type='demo_snapshot' AND status='SUCCESS')
            AND NOT EXISTS(SELECT 1 FROM serving.pipeline_jobs
                WHERE status IN ('queued','running') AND steps='["delivery_risk_refresh"]'::jsonb)""")
    ):
        raise ValueError("An isolated restored simulation with no pending delivery updates is required")
    current = conn.scalar(text("SELECT max(date) FROM dwh.fact_inventory_daily"))
    if current != prior:
        raise ValueError("Factory event does not follow the last completed day")
    from supplypulse.risk.case_updates import watch

    watch(conn, prior, initialize=True)
    day = prior + timedelta(days=1)
    stamp = datetime.combine(day, time.min, tzinfo=timezone.utc)
    received, receipts = _arrivals(conn, day, stamp, seed)
    dispatched = _dispatch(conn, day, stamp)
    _record_plans(conn, stamp)
    stamp += timedelta(microseconds=1)
    from supplypulse.streaming.network import dispatch

    transfers = dispatch(conn, day, stamp)
    standby = conn.execute(text("SELECT order_id FROM dwh.factory_allocations "
                                "WHERE dispatched_on=:day AND state='ordered'"), dict(day=day)).scalars().all()
    dispatched.extend(standby)
    _record_plans(conn, stamp)
    stamp += timedelta(microseconds=1)
    rows = _balances(conn, day, stamp, seed, received, transfers)
    _record_plans(conn, stamp)
    from supplypulse.streaming.erp import active

    if active():
        from supplypulse.streaming.public import apply_available

        apply_available(conn, day)
    results = _rescore_day(conn, day, model, run_id)
    if results["stockpoints"] != len(rows):
        raise ValueError("Incomplete stockpoint scores")
    totals = {
        k: sum(r[k] for r in rows)
        for k in ("opening", "received", "transfer_net", "demand", "consumed", "shortage", "closing", "ordered",
                  "deferred", "on_order")
    }
    return dict(
        snapshot=str(day),
        seed=seed,
        sales_required=active() and os.getenv("ERP_SALES") == "true",
        totals=totals,
        rows=rows,
        dispatched=dispatched,
        receipts=receipts,
        orders=sum(bool(r["order_id"]) for r in rows) + len(standby),
        scores=results,
    )
