"""Daily indicative INR offers for the isolated synthetic factory only."""

import math
import os
from datetime import timedelta
from hashlib import sha256

import pandas as pd
from sqlalchemy import text

from supplypulse.risk.receipts import outstanding_receipts
from supplypulse.streaming.erp import active

PREFIX = "SIMQ-"


def enabled():
    return active() and os.getenv("OPERATING_MODE") in {"real", "simulation"} and not os.getenv("ERP_PILOT_WAREHOUSE")


def offers(day, points, schedule):
    rows = []
    by_location = {(r.component_id, r.warehouse_id): r for r in points}

    def add(point, kind, source, capacity, days, fee, premium, order=None, shipment=None, supplier=None):
        if capacity <= 0:
            return
        supplier = supplier or point.supplier_id
        key = (day.isoformat(), point.component_id, point.warehouse_id, kind, source, order, shipment, supplier)
        digest = sha256(repr(key).encode()).hexdigest()
        rows.append(
            dict(
                qid=f"{PREFIX}{day:%Y%m%d}-{supplier}-{digest[:16]}",
                cid=point.component_id,
                wid=point.warehouse_id,
                kind=kind,
                src=source,
                qty=int(capacity),
                day=day,
                eta=day + timedelta(days=days),
                fee=fee,
                premium=max(1, round(float(point.unit_cost) * premium, 2)),
                oid=order,
                sid=shipment,
            )
        )

    for p in points:
        if p.backup_supplier_id and p.backup_supplier_id != p.supplier_id and p.backup_units > 0:
            add(p, "switch_backup_supplier", p.backup_supplier_id, p.backup_units, p.backup_days, 1200, 0.12)
    for (cid, wid), p in by_location.items():
        for (component, donor), other in by_location.items():
            if cid == component and donor != wid and None not in (p.lat, p.lon, other.lat, other.lon):
                surplus = math.floor(other.on_hand - other.safety_stock - 3 * other.avg_daily_usage)
                km = distance(other, p)
                add(p, "transfer_buffer_stock", donor, surplus, 1 + km // 1500, 500 + km, 0.025)
    for lot in schedule.itertuples(index=False):
        point = by_location.get((lot.component_id, lot.warehouse_id))
        if (
            point
            and pd.notna(lot.outstanding_qty)
            and pd.notna(lot.promised_date)
            and (pd.Timestamp(lot.promised_date).date() > day + timedelta(days=1))
        ):
            add(
                point,
                "air_expedite",
                "SIM-AIR",
                lot.outstanding_qty,
                1,
                2000,
                0.18,
                lot.order_id,
                lot.shipment_id if pd.notna(lot.shipment_id) else None,
                lot.supplier_id,
            )
    return rows


def distance(a, b):
    lat, end = math.radians(a.lat), math.radians(b.lat)
    h = math.sin((lat - end) / 2)**2 + math.cos(lat) * math.cos(end) * math.sin(math.radians(a.lon - b.lon) / 2)**2
    return round(12742 * math.asin(math.sqrt(min(1, h))))


def refresh(c, day):
    if not enabled() or not day:
        return 0
    if not c.scalar(
        text("""SELECT current_database() LIKE 'supplypulse_demo_stream%'
            AND EXISTS(SELECT 1 FROM dwh.erp_ingestion_registry WHERE source_system='synthetic_demo_restore'
            AND entity_type='demo_snapshot' AND status='SUCCESS')""")
    ):
        return 0
    points = c.execute(
        text("""SELECT i.component_id,i.warehouse_id,i.on_hand,i.safety_stock,i.avg_daily_usage,
            b.unit_cost,s.supplier_id,w.lat,w.lon,k.supplier_id backup_supplier_id,
            k.daily_units backup_units,k.lead_days backup_days FROM dwh.fact_inventory_daily i
            JOIN dwh.dim_component b USING(component_id)
            JOIN dwh.dim_warehouse w USING(warehouse_id)
            JOIN dwh.supplier_components sc USING(component_id)
            JOIN dwh.dim_supplier s USING(supplier_id)
            LEFT JOIN dwh.factory_contracts k ON k.component_id=i.component_id AND k.standby AND k.qualified
               AND :d BETWEEN k.valid_from AND k.valid_until AND :d+k.lead_days<=k.valid_until
            WHERE i.date=:d AND b.unit_cost>0 AND i.avg_daily_usage>=0 AND sc.is_primary
            ORDER BY sc.is_primary, s.supplier_id"""),
        {"d": day},
    ).all()
    rows = offers(day, points, outstanding_receipts(c, day))
    c.execute(text("DELETE FROM dwh.intervention_quotes WHERE quoted_on=:day AND left(quote_id,5)='SIMQ-'"), dict(day=day))
    if rows:
        c.execute(
            text("""INSERT INTO dwh.intervention_quotes
            (quote_id, component_id,warehouse_id,action_type,source_id,available_units,
             quoted_on,valid_until,revised_eta,fixed_cost,unit_premium,order_id,shipment_id)
            VALUES (:qid,:cid,:wid,:kind,:src,:qty,:day,:day,:eta,:fee,:premium,:oid,:sid)"""),
            rows,
        )
    return len(rows)
