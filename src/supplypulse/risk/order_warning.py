"""Freeze a 14-day purchase-order need schedule and compare it with the known ETAs."""
from __future__ import annotations

import json
import math
import os
from collections import defaultdict
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.risk.receipts import outstanding_receipts
from supplypulse.risk.scoring import level_of

RULE_VERSION = "po-eta-cover-v1"
HORIZON = 14
ONE_DAY = timedelta(days=1)


def _optional(value):
    return None if pd.isna(value) else value


def order_predictions(day, stock, receipts):
    """Consume on-hand first, then allocate each unit of projected demand to only one lot.

    Prefer scheduled lots in ETA order. Overdue and undated lots require a
    new ETA. Unknown-quantity lots cannot support a numerical commitment.
    """
    if receipts.empty:
        return []
    inventory = stock.set_index(["warehouse_id", "component_id"])
    results = []
    for key, group in receipts.groupby(["warehouse_id", "component_id"]):
        if key not in inventory.index:
            continue
        inv = inventory.loc[key]
        if pd.isna(inv.avg_daily_usage) or pd.isna(inv.on_hand):
            continue
        usage, on_hand = float(inv.avg_daily_usage), float(inv.on_hand)
        if not math.isfinite(usage) or usage <= 0 or not math.isfinite(on_hand) or on_hand < 0:
            continue
        ordered = group.copy()
        ordered["eta"] = pd.to_datetime(ordered.promised_date)
        ordered["eta"] = ordered.eta.where(ordered.eta > pd.Timestamp(day))
        ordered = ordered.sort_values(["eta", "order_id", "shipment_id"], na_position="last")
        required = defaultdict(lambda: [0] * HORIZON)
        scheduled = defaultdict(lambda: [0] * HORIZON)
        lots = defaultdict(list)
        suppliers = {}
        allocated = 0
        for lot in ordered.itertuples(index=False):
            oid = lot.order_id
            suppliers[oid] = lot.supplier_id
            qty = int(lot.outstanding_qty) if pd.notna(lot.outstanding_qty) else None
            promised = pd.Timestamp(lot.promised_date).date() if pd.notna(lot.promised_date) else None
            eta = lot.eta.date() if pd.notna(lot.eta) else None
            lots[oid].append({
                "shipment_id": _optional(lot.shipment_id), "outstanding_units": qty,
                "promised_date": str(promised) if promised else None,
                "eta_status": "scheduled" if eta else "overdue" if promised else "undated",
                "order_batch": _optional(getattr(lot, "order_batch_id", None)),
                "shipment_batch": _optional(getattr(lot, "shipment_batch_id", None)),
                "receipt_batches": list(getattr(lot, "receipt_batch_ids", ()) or ()),
            })
            if qty is None or qty <= 0:
                continue
            for i in range(HORIZON):
                uncovered = max(0, math.ceil(usage * (i + 1) - on_hand) - allocated)
                required[oid][i] += min(qty, uncovered)
                if eta and eta <= day + timedelta(days=i + 1):
                    scheduled[oid][i] += qty
            allocated += qty
        # Keep other lots in the input evidence: their quantities and priority affect this order's need date.
        for oid, daily in required.items():
            milestones = [{"date": str(day + timedelta(days=i + 1)), "required": n, "scheduled": scheduled[oid][i]}
                          for i, n in enumerate(daily) if n > 0]
            if not milestones:
                continue
            target = next((m for m in milestones if m["required"] > m["scheduled"]), milestones[0])
            short = max(0, target["required"] - target["scheduled"])
            price = inv.get("unit_cost")
            unit_cost = float(price) if pd.notna(price) and math.isfinite(float(price)) and price >= 0 else None
            evidence = dict(stock_date=str(day), on_hand=on_hand, avg_daily_usage=usage, unit_cost_inr=unit_cost,
                            inventory_batch=_optional(inv.get("batch_id")), lots=dict(lots), milestones=milestones)
            results.append(dict(warehouse_id=key[0], component_id=key[1], order_id=oid, supplier_id=suppliers[oid],
                                need_by=date.fromisoformat(target["date"]), required_units=target["required"],
                                units_at_risk=short, warned=bool(short), evidence=evidence))
    return results


def _save_case(conn, prediction, day, buyer, prior_alert):
    # The issuing case and its evidence stay together. Later forecasts have
    # their own dated observations, including any change to the need date.
    if prior_alert is not None:
        return prior_alert
    p = prediction
    deadline = p["need_by"]
    evidence = p["evidence"]
    batch_ids = {lot[k] for group in evidence["lots"].values() for lot in group
                 for k in ("order_batch", "shipment_batch") if lot[k]}
    batch_ids.update(batch for group in evidence["lots"].values() for lot in group for batch in lot["receipt_batches"])
    if evidence["inventory_batch"]:
        batch_ids.add(evidence["inventory_batch"])
    unit_cost = evidence["unit_cost_inr"]
    exposure = round(unit_cost * p["units_at_risk"], 2) if unit_cost is not None else None
    context = dict(action_by=str(deadline - ONE_DAY), need_by=str(deadline), order_ids=[p["order_id"]],
                   units_at_risk=p["units_at_risk"], evidence_as_of=str(day), component_id=p["component_id"],
                   rule_version=RULE_VERSION, source_batches=sorted(batch_ids), unit_cost_inr=unit_cost,
                   assumptions="14-day flat usage, on-hand first, earliest dated lot first. Allow one day to act. "
                               "Score is the percent of the required order quantity unscheduled by the need date. "
                               "Material exposure is unmet units times the INR standard unit cost read at issuance.")
    action = (f"Confirm {p['order_id']} at {p['warehouse_id']}. Of {p['required_units']} units needed by {deadline}, "
              f"{p['units_at_risk']} lack a timely receipt.")
    score = round(100 * p["units_at_risk"] / p["required_units"], 1)
    args = {**p, "context": json.dumps(context), "action": action, "score": score, "level": level_of(score),
            "day": day, "buyer": buyer, "days": (deadline - day).days, "exposure": exposure}
    aid = conn.execute(text("""INSERT INTO serving.alerts (entity_type,entity_id,warehouse_id,driver_supplier_id,
        as_of_date,created_at,new_level,score,priority,tti_days,status,assigned_owner,recommended_action,
        confirmed_signals,planning_context,is_shadow,expected_loss)
        VALUES ('order',:order_id,:warehouse_id,:supplier_id,:day,:day,:level,:score,:score,:days,'open',
                :buyer,:action,'eta,stock_cover',CAST(:context AS jsonb),true,:exposure) RETURNING alert_id"""), args).scalar_one()
    conn.execute(text("""INSERT INTO serving.alert_evidence (alert_id,event_time,signal_type,description,
        value,baseline,source) VALUES (:aid,:day,'order_need',:action,:units_at_risk,:required_units,:version)"""),
                 {**args, "aid": aid, "version": RULE_VERSION})
    return aid


def run_shadow(day=None, warehouse=None, buyer=None, engine=None):
    warehouse = warehouse or os.getenv("ERP_PILOT_WAREHOUSE") or os.getenv("ORDER_WARNING_WAREHOUSE") or "W01"
    buyer = buyer or os.getenv("ORDER_WARNING_BUYER") or None
    eng = engine if engine is not None else get_engine()
    with eng.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('supplypulse_order_shadow'),hashtext(:wh))"), {"wh": warehouse})
        if day is None:
            day = conn.execute(text("SELECT max(date) FROM dwh.fact_inventory_daily WHERE warehouse_id=:wh"),
                               {"wh": warehouse}).scalar()
        if day is None:
            return {"status": "missing inventory", "warehouse": warehouse}
        day = pd.Timestamp(day).date()
        params = {"day": day, "wh": warehouse, "rule": RULE_VERSION, "buyer": buyer}
        prior = conn.execute(text("""SELECT max(as_of_date) FROM serving.order_warning_runs
            WHERE warehouse_id=:wh AND rule_version=:rule"""), params).scalar()
        if prior and prior >= day:
            recorded = conn.execute(text("""SELECT 1 FROM serving.order_warning_runs
                WHERE warehouse_id=:wh AND rule_version=:rule AND as_of_date=:day"""), params).scalar()
            if recorded:
                return {"status": "already recorded", "as_of": str(day), "warehouse": warehouse}
            raise ValueError("An earlier unrecorded day requires a separate chronological replay database.")
        inventory = pd.read_sql(text("""SELECT i.warehouse_id, i.component_id, i.on_hand, i.avg_daily_usage,
            i.batch_id, c.unit_cost FROM dwh.fact_inventory_daily i LEFT JOIN dwh.dim_component c USING(component_id)
            WHERE i.date=:day AND i.warehouse_id=:wh"""), conn, params=params)
        if inventory.empty:
            return {"status": "missing inventory", "as_of": str(day), "warehouse": warehouse}
        receipts = outstanding_receipts(conn, day, warehouse_id=warehouse)
        rows = order_predictions(day, inventory, receipts)
        conn.execute(text("""INSERT INTO serving.order_warning_runs (warehouse_id,as_of_date,rule_version,buyer,inventory_rows)
                          VALUES (:wh,:day,:rule,:buyer,:n)"""), {**params, "n": len(inventory)})
        old = dict(conn.execute(text("""SELECT DISTINCT ON (entity_id) entity_id, alert_id FROM serving.alerts
            WHERE warehouse_id=:wh AND is_shadow AND entity_type='order' AND status IN ('open','acknowledged','snoozed')
              AND planning_context->>'rule_version'=:rule ORDER BY entity_id, as_of_date DESC"""), params).all())
        old.update(conn.execute(text("""SELECT o.order_id,o.alert_id
            FROM serving.order_warning_observations o
            WHERE o.warehouse_id=:wh AND o.rule_version=:rule AND o.as_of_date=:prior
              AND o.alert_id IS NOT NULL"""), {**params, "prior": prior}).all())
        active = set()
        for p in rows:
            aid = None
            if p["warned"]:
                aid = _save_case(conn, p, day, buyer, old.get(p["order_id"]))
                active.add(aid)
            conn.execute(text("""INSERT INTO serving.order_warning_observations
                (warehouse_id,as_of_date,rule_version,buyer,order_id,component_id,supplier_id,warned,
                 need_by,required_units,units_at_risk,alert_id,evidence)
                VALUES (:wh,:day,:rule,:buyer,:order_id,:component_id,:supplier_id,:warned,
                        :need_by,:required_units,:units_at_risk,:aid,CAST(:evidence AS jsonb))"""),
                         {**params, **p, "aid": aid, "evidence": json.dumps(p["evidence"])})
        # Only close cases whose stockpoint supplied a usable inventory snapshot.
        unknown_components = receipts.loc[receipts.outstanding_qty.isna(), "component_id"]
        valid_components = inventory.loc[inventory.avg_daily_usage.notna() & (inventory.avg_daily_usage >= 0)
                                         & inventory.on_hand.notna() & (inventory.on_hand >= 0)
                                         & ~inventory.component_id.isin(unknown_components), "component_id"].tolist()
        conn.execute(text("""UPDATE serving.alerts SET status='resolved', resolved_at=:day
            WHERE entity_type='order' AND is_shadow AND status='open' AND warehouse_id=:wh
              AND planning_context->>'rule_version'=:rule AND planning_context->>'component_id'=ANY(:components)
              AND NOT (alert_id=ANY(CAST(:active AS integer[])))"""),
                     {**params, "components": valid_components, "active": list(active)})
        return {"status": "shadow", "as_of": str(day), "warehouse": warehouse,
                "orders_evaluated": len(rows), "orders_at_risk": len(active), "new_warnings": len(active - set(old.values()))}
