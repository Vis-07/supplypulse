"""Operational drill-down queries for the planner dashboard."""

from fastapi import APIRouter, Depends, Query


def build_router(require_permission, q, rec, latest):
    router = APIRouter()

    @router.get("/inventory/components")
    def inventory_components(search: str = "", selected: str | None = None, warehouse_id: str | None = None,
                             user=Depends(require_permission("inventory.read"))):
        date = latest("serving.risk_scores_stockpoint")
        rows = q(
            """SELECT r.component_id,c.component_name,max(r.score) score
                 FROM serving.risk_scores_stockpoint r JOIN dwh.dim_component c USING(component_id)
                 WHERE r.as_of_date=:d AND (CAST(:warehouse AS text) IS NULL OR r.warehouse_id=:warehouse) AND
                 ((r.component_id ILIKE :term OR c.component_name ILIKE :term) OR r.component_id=:selected)
                 GROUP BY r.component_id,c.component_name
                 ORDER BY (r.component_id IS NOT DISTINCT FROM :selected) DESC,max(r.score) DESC,r.component_id
                 LIMIT 51""",
            d=date,
            term="%" + search + "%",
            selected=selected,
            warehouse=warehouse_id,
        )
        return {"as_of_date": str(date), "components": rec(rows.head(50)), "more": len(rows) > 50}

    @router.get("/orders/open")
    def open_orders(
        component_id: str | None = None,
        warehouse_id: str | None = None,
        supplier_id: str | None = None,
        page: int = Query(1, ge=1),
        page_size: int = Query(25, ge=1, le=100),
        user=Depends(require_permission("orders.read")),
    ):
        date = q("SELECT max(date) AS snapshot FROM dwh.fact_inventory_daily").iloc[0]["snapshot"]
        # Current ERP receipt balance at the displayed snapshot; no historical replay.
        where = """ FROM dwh.fact_orders o WHERE o.po_date<=:d
            AND coalesce(lower(o.status),'') NOT IN ('cancelled','canceled','closed','delivered')
            AND o.qty_ordered>coalesce(o.qty_received,0)
            AND (CAST(:component AS text) IS NULL OR o.component_id=:component)
            AND (CAST(:warehouse AS text) IS NULL OR o.warehouse_id=:warehouse)
            AND (CAST(:supplier AS text) IS NULL OR o.supplier_id=:supplier) """
        binds = dict(d=date, component=component_id, warehouse=warehouse_id, supplier=supplier_id)
        totals = q(
            """SELECT count(*) AS total, coalesce(sum(o.qty_ordered-coalesce(o.qty_received,0)),0) AS open_units,
                   coalesce(sum(o.qty_ordered-coalesce(o.qty_received,0)) FILTER (WHERE o.promised_date<:d),0) AS overdue_units"""
            + where,
            **binds,
        )
        rows = q(
            """SELECT o.order_id,o.component_id,o.warehouse_id,o.supplier_id,o.promised_date,
                 o.qty_ordered-coalesce(o.qty_received,0) AS open_units,
                 greatest(:d-o.promised_date,0) AS days_overdue"""
            + where
            + " ORDER BY o.promised_date NULLS LAST,o.order_id LIMIT :size OFFSET :skip",
            size=page_size,
            skip=(page - 1) * page_size,
            **binds,
        )
        return {"as_of_date": str(date) if date else None, **rec(totals)[0], "orders": rec(rows)}

    @router.get("/orders/{order_id}/shipments")
    def order_shipments(order_id: str, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
                        user=Depends(require_permission("shipments.read"))):
        date = q("SELECT max(date) AS snapshot FROM dwh.fact_inventory_daily").iloc[0]["snapshot"]
        orders = rec(q("""SELECT order_id,component_id,warehouse_id,qty_ordered,coalesce(qty_received,0) AS received,
                           greatest(qty_ordered-coalesce(qty_received,0),0) AS remaining
                           FROM dwh.fact_orders WHERE order_id=:oid AND po_date<=:d""", oid=order_id, d=date))
        base = " FROM dwh.fact_shipments s WHERE s.order_id=:oid AND s.ship_date<=:d"
        total = int(q("SELECT count(*) AS n" + base, oid=order_id, d=date).iloc[0]["n"])
        rows = q("""SELECT s.shipment_id,s.ship_date,s.promised_arrival,
                     CASE WHEN s.actual_arrival<=:d THEN s.actual_arrival END AS arrived,
                     (SELECT r.score FROM serving.risk_scores_shipment r WHERE r.shipment_id=s.shipment_id
                      AND r.as_of_date=:d AND (s.actual_arrival IS NULL OR s.actual_arrival>:d)) AS score""" + base +
                 " ORDER BY s.ship_date DESC,s.shipment_id LIMIT :size OFFSET :skip",
                 oid=order_id, d=date, size=page_size, skip=(page-1)*page_size)
        return {"order": orders[0] if orders else None, "shipments": rec(rows), "total": total, "as_of_date": str(date)}

    return router
