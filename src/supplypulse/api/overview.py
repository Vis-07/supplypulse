"""Compute snapshot-level portfolio or warehouse metrics with explicit score coverage."""

import pandas as pd
from fastapi import HTTPException


def demo_scope(query, snapshot):
    """Describe only the known fixture registered by a successful restore on its operating date."""
    if str(snapshot)[:10] != "2026-10-31":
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
             AND status='SUCCESS' AND batch_id=:day AND file_checksum=:checksum LIMIT 1""",
        day="2026-10-31", checksum="e996976c86a5d5174c1b96758df570f8b0095bc5e460d1c6c0d52bc45615854b",
    )
    if receipt.empty:
        return None
    return {"components": int(receipt.iloc[0].components), "excluded_feeds": list(receipt.iloc[0].excluded_feeds)}


def overview_metrics(query, records, snapshot, warehouse):
    locations = records(query("SELECT warehouse_id, warehouse_name FROM dwh.dim_warehouse ORDER BY warehouse_name, warehouse_id"))
    if warehouse and not any(item["warehouse_id"] == warehouse for item in locations):
        raise HTTPException(404, "Warehouse not found")
    params = {"d": snapshot, "wh": warehouse}
    alerts = query(
        """SELECT status, new_level, entity_type, count(*) n FROM serving.alerts
           WHERE NOT is_shadow AND status IN ('open','acknowledged','snoozed')
             AND (CAST(:wh AS text) IS NULL OR warehouse_id=:wh) GROUP BY 1,2,3""",
        wh=warehouse,
    )
    statuses = alerts.groupby("status").n.sum().to_dict()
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
                  count(i.avg_daily_usage*c.unit_cost) FILTER (WHERE r.level IN ('high','critical')) valued,
                  sum(i.avg_daily_usage*14*c.unit_cost) FILTER (WHERE r.level IN ('high','critical')) exposure
           FROM dwh.fact_inventory_daily i LEFT JOIN dwh.dim_component c USING(component_id)
           LEFT JOIN serving.risk_scores_stockpoint r ON r.component_id=i.component_id
             AND r.warehouse_id=i.warehouse_id AND r.as_of_date=i.date
           WHERE i.date=:d AND (CAST(:wh AS text) IS NULL OR i.warehouse_id=:wh)""",
        **params,
    ).iloc[0]
    kpis = query(
        """SELECT round(100*avg((s.delay_days<=1 AND o.qty_received>=0.98*o.qty_ordered)::int)::numeric,1) otif,
                  round(100*avg(o.qty_received::float/nullif(o.qty_ordered,0))::numeric,1) fill
           FROM dwh.fact_orders o JOIN dwh.fact_shipments s USING(order_id)
           WHERE s.actual_arrival>CAST(:d AS date)-30 AND s.actual_arrival<=:d
             AND (CAST(:wh AS text) IS NULL OR o.warehouse_id=:wh)""",
        **params,
    ).iloc[0]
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
        "alerts_by_level": records(alerts.loc[alerts.status == "open", ["new_level", "entity_type", "n"]]),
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
