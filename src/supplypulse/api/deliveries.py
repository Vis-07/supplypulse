"""Post a purchase-order receipt and re-score its stockpoint in one transaction."""
import hashlib
import json
import math
from datetime import date, timezone
from pathlib import Path
from uuid import UUID

import pandas as pd
from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from supplypulse.features.build_features import stockpoint_receipt_features, update_inventory_features
from supplypulse.risk import scoring
from supplypulse.risk.receipts import outstanding_receipts


class Delivery(BaseModel):
    request_id: UUID
    as_of_date: date
    component_id: str
    warehouse_id: str
    order_id: str
    shipment_id: str | None = None
    outstanding_qty: int = Field(strict=True, gt=0)
    units: int = Field(strict=True, gt=0)


def _receive_lot(conn, p):
    if p["shipment_id"]:
        lot = conn.execute(text("""SELECT * FROM dwh.fact_shipments
            WHERE order_id=:order_id AND shipment_id=:shipment_id AND actual_arrival IS NULL
            AND ship_date<=:as_of_date AND coalesce(lower(status),'') NOT IN ('cancelled','canceled')
            AND (source_updated_at IS NULL OR source_updated_at<:stamp) FOR UPDATE"""), p).mappings().first()
        if not lot:
            raise HTTPException(409, "Shipment changed. Refresh before recording delivery.")
        if p["units"] == p["outstanding_qty"]:
            conn.execute(text("""UPDATE dwh.fact_shipments SET actual_arrival=:as_of_date,
                delay_days=:as_of_date-promised_arrival, qty_received=:units, status='delivered',
                source_updated_at=:stamp WHERE shipment_id=:shipment_id"""), p)
            p["received_id"] = p["shipment_id"]
        else:
            # Retain the original tracking number on the portion still in transit.
            conn.execute(text("""UPDATE dwh.fact_shipments SET qty_shipped=:outstanding_qty-:units,
                source_updated_at=:stamp WHERE shipment_id=:shipment_id"""), p)
            conn.execute(text("""INSERT INTO dwh.fact_shipments
                (shipment_id,order_id,carrier_id,mode,origin_port,destination_port,route_chokepoints,
                 ship_date,promised_arrival,actual_arrival,delay_days,qty_shipped,qty_received,status,source,source_updated_at)
                SELECT :received_id,order_id,carrier_id,mode,origin_port,destination_port,route_chokepoints,
                 ship_date,promised_arrival,:as_of_date,:as_of_date-promised_arrival,:units,:units,'delivered','planner',:stamp
                FROM dwh.fact_shipments WHERE shipment_id=:shipment_id"""), p)
    else:
        conn.execute(text("""INSERT INTO dwh.fact_shipments
            (shipment_id,order_id,ship_date,promised_arrival,actual_arrival,delay_days,
             qty_shipped,qty_received,status,source,source_updated_at)
            SELECT :received_id,order_id,:as_of_date,promised_date,:as_of_date,:as_of_date-promised_date,
                   :units,:units,'delivered','planner',:stamp FROM dwh.fact_orders WHERE order_id=:order_id"""), p)
    conn.execute(text("""INSERT INTO dwh.shipment_plan_revision
        (shipment_id,source_updated_at,ship_date,promised_arrival,actual_arrival,qty_shipped,qty_received,
         status,origin_port,destination_port,batch_id)
        SELECT shipment_id,source_updated_at,ship_date,promised_arrival,actual_arrival,qty_shipped,qty_received,
               status,origin_port,destination_port,batch_id FROM dwh.fact_shipments
        WHERE shipment_id IN (:shipment_id,:received_id)"""), p)


def _rescore(conn, p, plan, model=None):
    from supplypulse.models.score import StockpointModel

    frame = pd.read_sql(text("""SELECT * FROM features.stockpoint_daily
        WHERE component_id=:component_id AND warehouse_id=:warehouse_id AND as_of_date=:as_of_date
        FOR UPDATE"""), conn, params=p)
    if frame.empty or frame.avg_daily_usage.iloc[0] <= 0:
        raise HTTPException(409, "Current scoring inputs or daily usage are missing. Refresh the pipeline.")
    plan["date"] = pd.Timestamp(p["as_of_date"])
    plan["overdue"] = (plan.date - plan.promised_date).dt.days.clip(lower=0)
    suppliers = pd.read_sql(text("""SELECT as_of_date AS date,supplier_id,delay_mean_14d
        FROM features.supplier_daily WHERE as_of_date=:as_of_date"""), conn, params=p, parse_dates=["date"])
    totals = stockpoint_receipt_features(plan, suppliers)
    fields = ["open_qty", "open_n", "max_overdue", "inbound_14d", "unscheduled_qty", "unknown_qty_orders"]
    for field in fields:
        frame[field] = 0 if totals.empty else totals[field].iloc[0]
    frame["on_hand"], frame["on_order"] = p["on_hand"], p["on_order"]
    update_inventory_features(frame)
    try:
        model = model or StockpointModel()
        probability = float(model.p_stock(frame)[0])
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        raise HTTPException(503, "Stockout model unavailable. Delivery was rolled back.") from exc
    rule = scoring.stockpoint_rule_score(frame)
    score = float(scoring.stockpoint_score([probability], rule).iloc[0])
    if not math.isfinite(score) or not 0 <= probability <= 1:
        raise HTTPException(409, "Scoring inputs are incomplete. Delivery was rolled back.")
    fields += ["on_hand", "on_order", "cover_days", "inv_vs_safety", "below_safety", "cover_vs_lt",
               "pos_cover_days", "pos_vs_rop", "stockout_prob_14d", "cover_after_inbound"]
    values = frame[fields].to_dict("records")[0]
    assignment = ", ".join(f"{key}=:{key}" for key in fields)
    conn.execute(text(f"""UPDATE features.stockpoint_daily SET {assignment}
        WHERE component_id=:component_id AND warehouse_id=:warehouse_id AND as_of_date=:as_of_date"""),
        {**p, **values})
    version = model.version
    digest = hashlib.sha256(frame[model.stock_feats].to_json().encode()).hexdigest()
    p.update(probability=probability, rule=float(rule.iloc[0]), score=score, level=str(scoring.level_of(score)),
             version=version, cover=values["cover_days"], tti=values["cover_after_inbound"],
             code=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), digest=digest)
    conn.execute(text("""INSERT INTO serving.scoring_runs(run_id,model_versions,input_fingerprints,code_sha256)
        VALUES (:request_id,jsonb_build_object('stockpoint',cast(:version AS text)),
            jsonb_build_object('stockpoints',jsonb_build_object('rows',1,'sha256',cast(:digest AS text))),:code)"""), p)
    updated = conn.execute(text("""UPDATE serving.risk_scores_stockpoint SET score=:score, level=:level,
        rule_score=:rule,p_stockout_14d=:probability,cover_days=:cover,tti_days=:tti,
        scoring_run_id=:request_id,model_version=:version
        WHERE component_id=:component_id AND warehouse_id=:warehouse_id AND as_of_date=:as_of_date"""), p)
    if not updated.rowcount:
        raise HTTPException(409, "Current stockpoint score missing. Refresh the pipeline.")
    conn.execute(text("""UPDATE serving.risk_scores_component c SET score=r.score,level=r.level,
        ml_disruption_prob=r.p_stockout_14d,tti_days=r.min_tti,model_version=r.model_version,
        scoring_run_id=r.scoring_run_id FROM (
            SELECT *,min(tti_days) OVER () min_tti FROM serving.risk_scores_stockpoint
            WHERE component_id=:component_id AND as_of_date=:as_of_date
            ORDER BY score DESC, warehouse_id LIMIT 1
        ) r WHERE c.component_id=r.component_id AND c.as_of_date=r.as_of_date"""), p)


def record_delivery(conn, body, user):
    conn.execute(text("SELECT pg_advisory_xact_lock_shared(7823462)"))
    payload = body.model_dump(mode="json")
    p = {**payload, "as_of_date": body.as_of_date, "received_id": "RCV-" + body.request_id.hex}
    # Serialize retries and the worst-warehouse rollup for this component.
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:request_id, 1))"), p)
    prior = conn.execute(text("""SELECT details FROM serving.audit_log WHERE action='record_delivery'
        AND details->>'request_id'=:request_id"""), p).scalar()
    if prior:
        if prior["request"] != payload:
            raise HTTPException(409, "Receipt reference already used.")
        return prior["result"]
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:component_id, 2))"), p)
    order = conn.execute(text("""SELECT qty_ordered,qty_received FROM dwh.fact_orders
        WHERE order_id=:order_id AND component_id=:component_id AND warehouse_id=:warehouse_id
        AND coalesce(lower(status),'') NOT IN ('closed','cancelled','canceled','delivered')
        AND (state_date IS NULL OR state_date<=:as_of_date)
        AND :as_of_date=(SELECT max(date) FROM dwh.fact_inventory_daily) FOR UPDATE"""), p).first()
    if not order:
        raise HTTPException(409, "Check the warehouse, open order and operating date. Refresh and retry.")

    def current_plan():
        return outstanding_receipts(conn, body.as_of_date, component_id=body.component_id,
                                    warehouse_id=body.warehouse_id)

    plan = current_plan()
    lots = plan[plan.order_id == body.order_id]
    matched = lots[lots.shipment_id == body.shipment_id] if body.shipment_id else lots[lots.shipment_id.isna()]
    if (len(matched) != 1 or lots.outstanding_qty.isna().any()
            or matched.outstanding_qty.iloc[0] != body.outstanding_qty or body.units > body.outstanding_qty):
        raise HTTPException(409, "Quantity exceeds or differs from the open balance. Refresh and check the delivery.")
    balance = int(lots.outstanding_qty.sum()) - body.units
    p["received"] = order.qty_ordered - balance
    p["status"] = "partial" if balance else "delivered"
    # Keep revisions ordered even when a fixed operating date is used over several days.
    p["stamp"] = conn.execute(text("""SELECT greatest(
        (:as_of_date + (clock_timestamp() AT TIME ZONE 'UTC')::time) AT TIME ZONE 'UTC',
        (SELECT source_updated_at FROM dwh.fact_orders WHERE order_id=:order_id) + interval '1 microsecond',
        (SELECT source_updated_at FROM dwh.fact_shipments WHERE shipment_id=:shipment_id) + interval '1 microsecond'
        )"""), p).scalar()
    if p["stamp"].astimezone(timezone.utc).date() != body.as_of_date:
        raise HTTPException(409, "A later revision exists. Refresh the operating date.")
    if p["received"] < (order.qty_received or 0) + body.units:
        raise HTTPException(409, "The order balance needs reconciliation.")
    updated = conn.execute(text("""UPDATE dwh.fact_orders SET qty_received=:received,status=:status,
        source_updated_at=:stamp,state_date=:as_of_date WHERE order_id=:order_id
        AND (source_updated_at IS NULL OR source_updated_at<:stamp)"""), p)
    if not updated.rowcount:
        raise HTTPException(409, "A newer order revision exists. Refresh the order.")
    conn.execute(text("""INSERT INTO dwh.order_plan_revision
        (order_id,source_updated_at,qty_ordered,promised_date,qty_received,status,batch_id)
        SELECT order_id,source_updated_at,qty_ordered,promised_date,qty_received,status,batch_id
        FROM dwh.fact_orders WHERE order_id=:order_id"""), p)
    conn.execute(text("""INSERT INTO dwh.order_state_daily(order_id,state_date,qty_received,status)
        VALUES (:order_id,:as_of_date,:received,:status) ON CONFLICT (order_id,state_date)
        DO UPDATE SET qty_received=excluded.qty_received,status=excluded.status"""), p)
    _receive_lot(conn, p)
    stock = conn.execute(text("""UPDATE dwh.fact_inventory_daily SET on_hand=on_hand+:units,
        on_order=greatest(0,on_order-:units) WHERE component_id=:component_id AND warehouse_id=:warehouse_id
        AND date=:as_of_date RETURNING on_hand,on_order"""), p).first()
    if not stock:
        raise HTTPException(409, "No inventory for this warehouse and date.")
    p.update(on_hand=stock.on_hand, on_order=stock.on_order)
    remaining_plan = current_plan()
    if remaining_plan.loc[remaining_plan.order_id == body.order_id, "outstanding_qty"].sum() != balance:
        raise HTTPException(409, "The remaining shipment quantities need reconciliation. Delivery was rolled back.")
    _rescore(conn, p, remaining_plan)
    job = conn.scalar(text("""INSERT INTO serving.pipeline_jobs(steps,requested_by)
        VALUES ('["delivery_risk_refresh"]',:user) RETURNING job_id"""), {"user": user})
    result = dict(job_id=job, order_id=body.order_id, remaining=balance, received=body.units, shipment_id=p["received_id"],
                  on_hand=p["on_hand"], score=p["score"], level=p["level"])
    details = dict(request_id=p["request_id"], request=payload, result=result)
    conn.execute(text("""INSERT INTO serving.audit_log(user_name,action,details)
        VALUES (:user,'record_delivery',cast(:details AS jsonb))"""), {"user": user, "details": json.dumps(details)})
    return result
