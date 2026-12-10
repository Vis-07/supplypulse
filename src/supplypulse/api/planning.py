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

    return router
