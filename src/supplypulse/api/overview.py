"""Compute snapshot-level portfolio or warehouse metrics with explicit score coverage."""

import pandas as pd
from fastapi import HTTPException
from sqlalchemy import text

from supplypulse.risk.planning_context import component_context, stock_plan, supplier_context
from supplypulse.risk.prescriptive import calculate_expected_loss, delay_test
from supplypulse.risk.receipts import outstanding_receipts
from supplypulse.streaming.control import factory_mode

# Keep missing daily scores distinct from the severity recorded at issuance.
CURRENT_RISK_JOIN = """
    LEFT JOIN LATERAL (
        SELECT r.level AS risk_level, r.score AS risk_score
        FROM serving.risk_scores_stockpoint r
        WHERE a.entity_type='component' AND r.component_id=a.entity_id
          AND r.warehouse_id=a.warehouse_id AND r.as_of_date=:risk_day
        UNION ALL
        SELECT s.level, s.score FROM serving.risk_scores_supplier s
        WHERE a.entity_type='supplier' AND s.supplier_id=a.entity_id AND s.as_of_date=:risk_day
    ) current_risk ON true
"""


def attach_current_metrics(conn, alerts, day, warehouse):
    """Revalue an overview page on one inventory date without changing issued alerts."""
    if not alerts:
        return
    inventory = pd.read_sql(text("""
        SELECT i.date,i.component_id,i.warehouse_id,i.on_hand,i.avg_daily_usage,i.safety_stock,
               c.unit_cost,c.criticality,r.score,r.level,r.p_stockout_14d,
               i.on_hand::float / NULLIF(i.avg_daily_usage,0) AS cover
        FROM dwh.fact_inventory_daily i
        LEFT JOIN dwh.dim_component c USING(component_id)
        LEFT JOIN serving.risk_scores_stockpoint r
          ON (r.component_id,r.warehouse_id,r.as_of_date)=(i.component_id,i.warehouse_id,i.date)
        WHERE i.date=:day AND (CAST(:wh AS text) IS NULL OR i.warehouse_id=:wh)
    """), conn, params={"day": day, "wh": warehouse})
    points = {(r.component_id, r.warehouse_id): r for r in inventory.itertuples()}
    suppliers = {}
    ids = [a["entity_id"] for a in alerts if a["entity_type"] == "supplier"]
    # Include other suppliers' receipts for each affected part when estimating a supplier loss.
    components = {a["entity_id"] for a in alerts if a["entity_type"] == "component"}
    if ids:
        components.update(conn.scalars(text("""SELECT DISTINCT component_id FROM dwh.fact_orders
            WHERE supplier_id=ANY(:ids) AND po_date<=:day"""), {"ids": ids, "day": day}))
        rows = conn.execute(text("""
            SELECT s.supplier_id,r.score,r.level,p.component_id,p.warehouse_id,p.days
            FROM dwh.dim_supplier s LEFT JOIN serving.risk_scores_supplier r
              ON r.supplier_id=s.supplier_id AND r.as_of_date=:day
            LEFT JOIN LATERAL (
                SELECT i.component_id,i.warehouse_id,i.on_hand::float/i.avg_daily_usage AS days
                FROM dwh.fact_inventory_daily i JOIN dwh.supplier_components sc USING(component_id)
                WHERE sc.supplier_id=s.supplier_id AND i.date=:day AND i.on_hand IS NOT NULL
                  AND i.avg_daily_usage>0 AND (CAST(:wh AS text) IS NULL OR i.warehouse_id=:wh)
                ORDER BY days,i.component_id,i.warehouse_id LIMIT 1
            ) p ON true WHERE s.supplier_id=ANY(:ids)
        """), {"ids": ids, "day": day, "wh": warehouse})
        suppliers = {r.supplier_id: r for r in rows}

    receipts = outstanding_receipts(conn, day, warehouse_id=warehouse, components=sorted(components))
    for alert in alerts:
        entity = alert["entity_id"]
        current = alert["current"] = {}
        if alert["entity_type"] == "supplier":
            supplier = suppliers.get(entity)
            if supplier:
                context, value = supplier_context(day, entity, receipts, inventory)
                current.update(planning_context=context, score=supplier.score, level=supplier.level, expected_loss=value,
                               cover=supplier.days, component_id=supplier.component_id,
                               warehouse_id=supplier.warehouse_id)
        elif alert["entity_type"] == "component":
            wh = alert["warehouse_id"]
            point = points.get((entity, wh))
            if point is None:
                continue
            current.update(score=point.score, level=point.level, cover=point.cover, p_stockout_14d=point.p_stockout_14d)
            lots = receipts[(receipts.component_id == entity) & (receipts.warehouse_id == wh)]
            current["planning_context"] = component_context(day, point.on_hand, point.avg_daily_usage, lots)
            inputs = (point.on_hand, point.avg_daily_usage, point.unit_cost, point.p_stockout_14d)
            if (any(pd.isna(v) or v < 0 for v in inputs) or point.p_stockout_14d > 1
                    or point.criticality not in ("A", "B", "C")):
                continue
            plan = stock_plan(day, point.on_hand, point.avg_daily_usage, lots)
            current.update(on_hand=point.on_hand, safety_stock=getattr(point, "safety_stock", None),
                           delay_test=delay_test(plan, point.p_stockout_14d, point.unit_cost, point.criticality))
            loss = calculate_expected_loss(point.p_stockout_14d, plan.avg_daily_usage, plan.on_hand,
                                           point.unit_cost, point.criticality, plan=plan)
            current["expected_loss"] = loss["expected_loss_inr"]


def demo_scope(query, snapshot):
    """Distinguish the restored case from later dates in its isolated simulation."""
    factory = factory_mode()
    if not factory and str(snapshot)[:10] != "2026-10-31":
        return None
    receipt = query(
        """SELECT (SELECT count(DISTINCT component_id) FROM dwh.fact_inventory_daily
                   WHERE date=CAST(:day AS date)) AS components,
                  ARRAY(SELECT name FROM (VALUES
                    ('Weather', EXISTS (SELECT 1 FROM dwh.fact_weather_daily
                        WHERE available_date <= CAST(:day AS date))),
                    ('PortWatch chokepoints', EXISTS (SELECT 1 FROM dwh.fact_port_activity
                        WHERE port_or_chokepoint_id LIKE 'chokepoint%' AND available_date <= CAST(:day AS date))),
                    ('PortWatch ports', EXISTS (SELECT 1 FROM dwh.fact_port_activity
                        WHERE port_or_chokepoint_id NOT LIKE 'chokepoint%' AND available_date <= CAST(:day AS date))),
                    ('Commodity prices', EXISTS (SELECT 1 FROM dwh.fact_commodity_prices
                        WHERE available_date <= CAST(:day AS date))),
                    ('NY Fed GSCPI', EXISTS (SELECT 1 FROM dwh.fact_indicators
                        WHERE indicator_code='GSCPI' AND available_date <= CAST(:day AS date))),
                    ('World Bank indicators', EXISTS (SELECT 1 FROM dwh.fact_indicators
                        WHERE source IN ('World Bank API','World Bank LPI') AND available_date <= CAST(:day AS date))),
                    ('News events', EXISTS (SELECT 1 FROM dwh.fact_events
                        WHERE available_date <= CAST(:day AS date)))
                  ) AS feeds(name, present) WHERE NOT present) AS excluded_feeds
           FROM dwh.erp_ingestion_registry WHERE entity_type='demo_snapshot' AND source_system='synthetic_demo_restore'
             AND status='SUCCESS' AND batch_id='2026-10-31' AND file_checksum=:checksum LIMIT 1""",
        day=str(snapshot)[:10], checksum="e996976c86a5d5174c1b96758df570f8b0095bc5e460d1c6c0d52bc45615854b",
    )
    if receipt.empty:
        return None
    scope = {"components": int(receipt.iloc[0].components), "excluded_feeds": list(receipt.iloc[0].excluded_feeds)}
    if factory:
        scope["factory"] = True
    return scope


def delivery_kpis(query, snapshot, warehouse):
    # One observation per PO with a receipt in the window. Include earlier lots
    # of the same PO, but never attribute a later receipt to the snapshot.
    return query(
        """WITH received AS (
            SELECT o.order_id, o.qty_ordered,
                   CASE WHEN NOT EXISTS (SELECT 1 FROM dwh.fact_shipments other
                       WHERE other.order_id=o.order_id AND (other.actual_arrival IS NULL
                       OR other.actual_arrival>CAST(:d AS date))) THEN o.qty_received END AS balance,
                   count(*) AS lots, count(s.qty_received) AS sized,
                   sum(s.qty_received) AS units,
                   sum(s.qty_received) FILTER (WHERE s.actual_arrival<=s.promised_arrival+1) AS timely,
                   bool_and(s.actual_arrival<=s.promised_arrival+1) AS on_time,
                   max(s.actual_arrival) AS last_arrival
            FROM dwh.fact_orders o JOIN dwh.fact_shipments s USING(order_id)
            WHERE s.actual_arrival<=CAST(:d AS date)
              AND (CAST(:wh AS text) IS NULL OR o.warehouse_id=:wh)
            GROUP BY o.order_id, o.qty_ordered, o.qty_received
        ), per_order AS (
            SELECT qty_ordered,
                   CASE WHEN sized=lots THEN units WHEN lots=1 THEN balance END AS filled,
                   CASE WHEN sized=lots THEN coalesce(timely,0)
                        WHEN lots=1 THEN CASE WHEN on_time THEN balance ELSE 0 END END AS timely
            FROM received WHERE last_arrival>CAST(:d AS date)-30
        )
        SELECT round(100*avg((timely>=0.98*qty_ordered)::int),1) AS otif,
               round(100*avg(filled::numeric/nullif(qty_ordered,0)),1) AS fill
        FROM per_order""", d=snapshot, wh=warehouse,
    ).iloc[0]


def overview_metrics(query, records, snapshot, warehouse):
    locations = records(query("SELECT warehouse_id, warehouse_name FROM dwh.dim_warehouse ORDER BY warehouse_name, warehouse_id"))
    if warehouse and not any(item["warehouse_id"] == warehouse for item in locations):
        raise HTTPException(404, "Warehouse not found")
    params = {"d": snapshot, "wh": warehouse}
    alerts = query(
        f"""SELECT status, coalesce(risk_level,'unscored') AS new_level, entity_type, count(*) n
           FROM serving.alerts a {CURRENT_RISK_JOIN}
           WHERE NOT is_shadow AND status IN ('open','acknowledged','snoozed')
             AND (CAST(:wh AS text) IS NULL OR warehouse_id=:wh) GROUP BY 1,2,3""",
        wh=warehouse, risk_day=snapshot,
    )
    statuses = alerts.groupby("status").n.sum().to_dict()
    opened = alerts.loc[alerts.status == "open", ["new_level", "entity_type", "n"]]
    suppliers = query(
        """WITH linked AS (
               SELECT sc.supplier_id FROM dwh.supplier_components sc
               JOIN dwh.fact_inventory_daily i USING(component_id)
               WHERE i.date=:d AND (CAST(:wh AS text) IS NULL OR i.warehouse_id=:wh)
               UNION
               SELECT o.supplier_id FROM dwh.fact_orders o
               WHERE o.po_date<=:d AND (CAST(:wh AS text) IS NULL OR o.warehouse_id=:wh)
           )
           SELECT count(*) total, count(r.level) scored, avg(r.score) average,
                  (SELECT count(*) FROM dwh.dim_supplier) directory_total,
                  count(*) FILTER (WHERE r.level IN ('high','critical')) high
           FROM dwh.dim_supplier s JOIN linked USING(supplier_id)
           LEFT JOIN serving.risk_scores_supplier r
             ON r.supplier_id=s.supplier_id AND r.as_of_date=:d""",
        **params,
    ).iloc[0]
    inventory = query(
        """SELECT count(*) total, count(r.level) scored, count(*) FILTER (WHERE i.on_hand<i.safety_stock) below,
                  count(*) FILTER (WHERE r.level IN ('high','critical')) high,
                  count(*) FILTER (WHERE r.level IN ('high','critical') AND EXISTS (
                      SELECT 1 FROM serving.alerts a WHERE a.entity_type='component'
                        AND a.entity_id=i.component_id AND a.warehouse_id=i.warehouse_id
                        AND a.status='open' AND NOT a.is_shadow AND a.as_of_date<=i.date
                  )) with_open_alert,
                  count(i.avg_daily_usage*c.unit_cost) FILTER (WHERE r.level IN ('high','critical')) valued,
                  sum(i.avg_daily_usage*14*c.unit_cost) FILTER (WHERE r.level IN ('high','critical')) exposure
           FROM dwh.fact_inventory_daily i LEFT JOIN dwh.dim_component c USING(component_id)
           LEFT JOIN serving.risk_scores_stockpoint r ON r.component_id=i.component_id
             AND r.warehouse_id=i.warehouse_id AND r.as_of_date=i.date
           WHERE i.date=:d AND (CAST(:wh AS text) IS NULL OR i.warehouse_id=:wh)""",
        **params,
    ).iloc[0]
    kpis = delivery_kpis(query, snapshot, warehouse)
    inventory_complete = inventory.total > 0 and inventory.scored == inventory.total
    suppliers_complete = suppliers.total > 0 and suppliers.scored == suppliers.total
    exposure = None
    if inventory_complete and inventory.valued == inventory.high:
        exposure = float(inventory.exposure) if inventory.high else 0.0
    return {
        "as_of_date": str(snapshot),
        "demo_scope": demo_scope(query, snapshot),
        "warehouse_id": warehouse,
        "warehouses": locations,
        "alerts_by_level": records(opened),
        "actionable_alerts": int(opened.loc[opened.new_level.isin(["critical", "high"]), "n"].sum()),
        "stockpoints_with_open_alerts": int(inventory.with_open_alert),
        "actionable_supplier_alerts": int(opened.loc[(opened.entity_type == "supplier")
                                                    & opened.new_level.isin(["critical", "high"]), "n"].sum()),
        "open_alerts": int(statuses.get("open", 0)),
        "acknowledged_alerts": int(statuses.get("acknowledged", 0)),
        "snoozed_alerts": int(statuses.get("snoozed", 0)),
        "active_unresolved_alerts": int(statuses.get("open", 0) + statuses.get("acknowledged", 0)),
        "avg_supplier_score": round(float(suppliers.average), 1) if suppliers_complete else None,
        "high_risk_suppliers": int(suppliers.high) if suppliers_complete else None,
        "high_risk_suppliers_among_scored": int(suppliers.high) if suppliers.scored else None,
        "suppliers_total": int(suppliers.total),
        "supplier_directory_total": int(suppliers.directory_total),
        "suppliers_scored": int(suppliers.scored),
        "stockpoints_total": int(inventory.total),
        "stockpoints_scored": int(inventory.scored),
        "stockpoints_below_safety_stock": int(inventory.below) if inventory.total else None,
        "high_risk_stockpoints": int(inventory.high) if inventory_complete else None,
        "demand_value_14d_at_high_risk_stockpoints": exposure,
        "otif_30d_pct": float(kpis.otif) if pd.notna(kpis.otif) else None,
        "fill_rate_30d_pct": float(kpis["fill"]) if pd.notna(kpis["fill"]) else None,
    }
