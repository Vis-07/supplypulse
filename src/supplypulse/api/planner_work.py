"""Planner ownership, supplier commitments and current receipt-based coverage."""
from dataclasses import replace
from datetime import date

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from supplypulse.api.deliveries import Delivery, record_delivery
from supplypulse.db import get_engine
from supplypulse.risk.planning_context import stock_plan
from supplypulse.risk.receipts import outstanding_receipts


class Promise(BaseModel):
    order_id: str = Field(min_length=1, max_length=200)
    promised_units: int = Field(gt=0)
    due_date: date


def commitment_schedule(plan, promises):
    """Re-date only the still-outstanding units covered by each PO commitment."""
    by_order = {row["order_id"]: row for row in promises if row["remaining"] is not None}
    left = {key: row["remaining"] for key, row in by_order.items()}
    receipts = []
    for receipt in plan.receipts:
        amount = min(left.get(receipt.order_id, 0), receipt.quantity or 0)
        if amount:
            receipts.append(replace(receipt, quantity=amount, eta=by_order[receipt.order_id]["due_date"]))
            left[receipt.order_id] -= amount
        if not amount or amount < receipt.quantity:
            receipts.append(replace(receipt, quantity=receipt.quantity-amount) if amount else receipt)
    return receipts


def current_coverage(conn, component, warehouse, promises):
    params = {"c": component, "w": warehouse}
    stock = conn.execute(text("""SELECT date,on_hand,avg_daily_usage FROM dwh.fact_inventory_daily
        WHERE component_id=:c AND warehouse_id=:w ORDER BY date DESC LIMIT 1"""), params).mappings().first()
    if not stock or stock["on_hand"] is None or stock["avg_daily_usage"] is None:
        return None
    # A closing inventory balance already includes that day's receipts and usage.
    # Replay later days in order, using observed demand where available.
    daily = conn.execute(text("""WITH receipts AS (
        SELECT s.actual_arrival AS day, sum(s.qty_received) qty, bool_or(s.qty_received IS NULL) incomplete
        FROM dwh.fact_shipments s JOIN dwh.fact_orders o USING(order_id)
        WHERE o.component_id=:c AND o.warehouse_id=:w AND s.actual_arrival>:day
          AND lower(coalesce(s.status,'')) NOT IN ('canceled','cancelled') GROUP BY 1
      ), demand AS (SELECT date AS day,demand_qty FROM dwh.fact_demand_daily
        WHERE component_id=:c AND warehouse_id=:w AND date>:day)
      SELECT day,qty,incomplete,demand_qty FROM receipts FULL JOIN demand USING(day) ORDER BY day"""),
        {**params, "day": stock["date"]}).mappings()
    balance, usage, last = float(stock["on_hand"]), float(stock["avg_daily_usage"]), stock["date"]
    for row in daily:
        if row["incomplete"]:
            return None
        balance = max(0, balance - usage * ((row["day"] - last).days - 1))
        used = float(row["demand_qty"]) if row["demand_qty"] is not None else usage
        balance = max(0, balance + float(row["qty"] or 0) - used)
        last = row["day"]
    schedule = outstanding_receipts(conn, last, component_id=component, warehouse_id=warehouse)
    plan = stock_plan(last, balance, usage, schedule)
    shortage = plan.shortage(commitment_schedule(plan, promises))
    return dict(as_of=last, inventory_date=stock["date"], on_hand=balance,
                cover_days=round(balance / usage, 2) if usage else None, shortage_14d=shortage.units)


def build_router(permission, get_alert, invalidate):
    router = APIRouter()

    @router.get("/inventory/deliveries/refresh/{job_id}")
    def delivery_status(job_id: int, user=Depends(permission("inventory.receive"))):
        with get_engine().connect() as conn:
            state = conn.scalar(text("""SELECT status FROM serving.pipeline_jobs WHERE job_id=:id
                AND requested_by=:user AND steps='["delivery_risk_refresh"]'::jsonb"""),
                {"id": job_id, "user": user.user})
        if state is None:
            raise HTTPException(404, "Delivery refresh unavailable.")
        if state == "success":
            invalidate()
        return {"status": state}

    @router.post("/inventory/deliveries")
    def receive(body: Delivery, user=Depends(permission("inventory.receive"))):
        with get_engine().begin() as conn:
            result = record_delivery(conn, body, user.user)
        invalidate()
        return result

    @router.post("/alerts/{aid}/claim")
    def claim(aid: int, user=Depends(permission("alerts.acknowledge"))):
        with get_engine().begin() as conn:
            alert = conn.execute(text("SELECT assigned_owner,status FROM serving.alerts WHERE alert_id=:a FOR UPDATE"),
                                 {"a": aid}).mappings().first()
            if not alert:
                raise HTTPException(404, "Alert not found")
            if alert["assigned_owner"] == user.user:
                return {"owner": user.user}
            if alert["status"] == "resolved" or alert["assigned_owner"] not in (None, "", "planner_unassigned"):
                raise HTTPException(409, "This alert is resolved or already has an owner. Refresh the inbox.")
            conn.execute(text("UPDATE serving.alerts SET assigned_owner=:u WHERE alert_id=:a"), {"a": aid, "u": user.user})
            conn.execute(text("""INSERT INTO serving.audit_log(user_name,action,alert_id,details)
                VALUES (:u,'claimed_alert',:a,'{}')"""), {"a": aid, "u": user.user})
        invalidate()
        return {"owner": user.user}

    @router.post("/alerts/{aid}/promises")
    def record_promise(aid: int, body: Promise, user=Depends(permission("alerts.acknowledge"))):
        alert = get_alert(aid)
        params = dict(a=aid, c=alert["entity_id"], w=alert["warehouse_id"], u=user.user, **body.model_dump())
        with get_engine().begin() as conn:
            order = conn.execute(text("""SELECT qty_ordered,po_date FROM dwh.fact_orders WHERE order_id=:order_id
                AND component_id=:c AND warehouse_id=:w FOR SHARE"""), params).first()
            if alert["entity_type"] != "component" or not order:
                raise HTTPException(422, "Use a purchase order for this alert’s component and warehouse.")
            if body.promised_units > order.qty_ordered or body.due_date < order.po_date:
                raise HTTPException(422, "Check the promise against the purchase order quantity and placement date.")
            updated = conn.execute(text("""INSERT INTO serving.delivery_promises
                (alert_id,order_id,promised_units,due_date,recorded_by) VALUES (:a,:order_id,:promised_units,:due_date,:u)
                ON CONFLICT (alert_id,order_id) DO UPDATE SET promised_units=excluded.promised_units,
                due_date=excluded.due_date,recorded_by=excluded.recorded_by,recorded_at=now()
                WHERE (delivery_promises.promised_units,delivery_promises.due_date) IS DISTINCT FROM
                (excluded.promised_units,excluded.due_date)"""), params)
            if updated.rowcount:
                conn.execute(text("""INSERT INTO serving.audit_log(user_name,action,alert_id,details)
                    VALUES (:u,'recorded_delivery_promise',:a,jsonb_build_object('order',cast(:order_id as text),
                    'units',cast(:promised_units as int),'due',cast(:due_date as date)))"""), params)
        return {"order_id": body.order_id}

    @router.get("/alerts/{aid}/promises")
    def promises(aid: int, user=Depends(permission("alerts.read"))):
        a = get_alert(aid)
        with get_engine().connect() as conn:
            rows = conn.execute(text("""SELECT p.order_id,o.supplier_id,p.due_date,p.promised_units,
                CASE WHEN count(*) FILTER(WHERE s.actual_arrival IS NOT NULL AND s.qty_received IS NULL)=0
                     THEN coalesce(sum(s.qty_received),0) END AS received,
                CASE WHEN count(*) FILTER(WHERE s.actual_arrival<=p.due_date AND s.qty_received IS NULL)=0
                     THEN coalesce(sum(s.qty_received) FILTER(WHERE s.actual_arrival<=p.due_date),0) END AS received_by_due
                FROM serving.delivery_promises p JOIN dwh.fact_orders o USING(order_id)
                LEFT JOIN dwh.fact_shipments s ON s.order_id=p.order_id AND s.actual_arrival IS NOT NULL
                  AND lower(coalesce(s.status,'')) NOT IN ('canceled','cancelled')
                WHERE p.alert_id=:a GROUP BY p.order_id,o.supplier_id,p.due_date,p.promised_units ORDER BY p.due_date,p.order_id"""),
                {"a": aid}).mappings()
            items = [dict(r, remaining=max(0, r["promised_units"]-r["received"]) if r["received"] is not None else None)
                     for r in rows]
            coverage = current_coverage(conn, a["entity_id"], a["warehouse_id"], items) if items else None
        return {"promises": items, "coverage": coverage}
    return router
