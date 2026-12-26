"""One reproducible synthetic ERP history for the industry's single-source example."""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta

import pandas as pd
from sqlalchemy import text

from supplypulse.features.build_features import build_stockpoint_features, build_supplier_features, load_inputs
from supplypulse.models.score import Models
from supplypulse.risk import scoring
from supplypulse.risk.alerts import AlertParams, add_signals, detect_alerts
from supplypulse.risk.evidence import EvidenceBuilder
from supplypulse.risk.generate import _component_economics, persist_alert_batch
from supplypulse.risk.planning_context import component_context
from supplypulse.risk.receipts import receipt_plan_history
from supplypulse.risk.scenarios import Params, ScenarioData, run_scenario

COMPONENT, WAREHOUSE, SUPPLIER = "C-VALVE", "W-CASE", "S-VALVE"
ORDER, SHIPMENT = "PO-VALVE-100", "SH-VALVE-100"
DAY, FIRST = date(2026, 10, 31), date(2026, 10, 24)
BATCH = "industry-valve-v1"


def _write(conn, qualified_name, rows):
    schema, table = qualified_name.split(".")
    frame = rows if isinstance(rows, pd.DataFrame) else pd.DataFrame(rows)
    frame.to_sql(table, conn, schema=schema, if_exists="append", index=False)


def load_operations(conn):
    _write(conn, "dwh.dim_supplier", [dict(supplier_id=SUPPLIER, supplier_name="Shanghai Valve Works (synthetic)",
           country_iso3="CHN", region="Asia", lat=31.23, lon=121.47, tier=1,
           financial_health_score=80, source="synthetic_case", batch_id=BATCH)])
    _write(conn, "dwh.dim_component", [dict(component_id=COMPONENT, component_name="Pressure control valve",
                                            criticality="A", category="Machinery", unit_cost=100)])
    _write(conn, "dwh.dim_warehouse", [dict(warehouse_id=WAREHOUSE, warehouse_name="Rotterdam case warehouse",
                                            country_iso3="NLD", lat=51.92, lon=4.48)])
    _write(conn, "dwh.supplier_components", [dict(supplier_id=SUPPLIER, component_id=COMPONENT, share_pct=1.0,
                                                  is_primary=True, contract_lead_time_days=20)])
    orders, lots, received = [], [], {}
    # Earlier receipts establish the supplier's normal 20-day lead time. The three
    # late receipts enter stock on their actual posting dates.
    history = [(date(2026, 8, d), 20) for d in (6, 13, 20, 27)]
    history += [(date(2026, 10, d), elapsed) for d, elapsed in ((5, 20), (13, 20), (28, 28), (29, 34), (30, 38))]
    keys = dict(supplier_id=SUPPLIER, component_id=COMPONENT, warehouse_id=WAREHOUSE)
    for n, (arrival, lead) in enumerate(history):
        placed = arrival - timedelta(days=lead)
        due = placed + timedelta(days=20)
        oid = f"PO-VALVE-H{n:02d}"
        qty = 30 if arrival == date(2026, 10, 28) else 1
        orders.append(dict(**keys, order_id=oid, po_date=placed, qty_ordered=qty, qty_received=qty,
                           promised_date=due, status="delivered", unit_price=100, source="synthetic_case", batch_id=BATCH))
        lots.append(dict(order_id=oid, shipment_id=f"SH-VALVE-H{n:02d}", ship_date=placed,
                         promised_arrival=due, actual_arrival=arrival, qty_shipped=qty, qty_received=qty,
                         delay_days=lead-20, status="delivered"))
        received[arrival] = qty
    orders.append(dict(**keys, order_id=ORDER, po_date=date(2026, 10, 6), qty_ordered=500, qty_received=0,
                       promised_date=date(2026, 10, 26), status="open", unit_price=100, source="synthetic_case", batch_id=BATCH))
    lots.append(dict(order_id=ORDER, shipment_id=SHIPMENT, ship_date=date(2026, 10, 9),
                     promised_arrival=date(2026, 10, 26), actual_arrival=None, qty_shipped=500, qty_received=None,
                     delay_days=None, status="in_transit"))
    _write(conn, "dwh.fact_orders", orders)
    # Native array bind preserves the route type on PostgreSQL.
    conn.execute(text("""INSERT INTO dwh.fact_shipments
       (shipment_id,order_id,ship_date,promised_arrival,actual_arrival,qty_shipped,qty_received,delay_days,status,
        mode,carrier_id,origin_port,destination_port,route_chokepoints,source,batch_id)
       VALUES(:shipment_id,:order_id,:ship_date,:promised_arrival,:actual_arrival,:qty_shipped,:qty_received,
        :delay_days,:status,'sea','CARRIER_GEN','Shanghai','Rotterdam',ARRAY['Suez Canal'],'synthetic_case',:batch)"""),
                 [dict(lot, batch=BATCH) for lot in lots])
    inventory, demand = [], []
    end_stock = 16
    for ts in reversed(pd.date_range("2026-09-26", DAY)):
        day = ts.date()
        common = dict(warehouse_id=WAREHOUSE, component_id=COMPONENT, date=day, source="synthetic_case",
                      batch_id=f"{BATCH}-{day}")
        inventory.append(dict(**common, on_hand=end_stock, safety_stock=65, avg_daily_usage=10,
                              reorder_point=200, on_order=sum(o["qty_ordered"] for o, lot in zip(orders, lots)
                              if o["po_date"] <= day and (lot["actual_arrival"] is None or lot["actual_arrival"] > day))))
        demand.append(dict(**common, demand_qty=10))
        end_stock += 10 - received.get(day, 0)
    _write(conn, "dwh.fact_inventory_daily", inventory)
    _write(conn, "dwh.fact_demand_daily", demand)


def score_history(conn, first=FIRST, last=DAY):
    inputs = load_inputs(conn)
    for key in ("sup", "comp", "sc", "ship", "order_terms", "inv", "dem"):
        frame = inputs[key]
        column, value = ("component_id", COMPONENT) if "component_id" in frame else ("supplier_id", SUPPLIER)
        inputs[key] = frame[frame[column] == value].copy()
    # Public evidence is joined separately. The controlled experiment isolates ERP drivers.
    for key in ("wx", "link", "port", "pdim", "events", "ind"):
        inputs[key] = inputs[key].iloc[:0]
    dates = pd.date_range("2026-07-01", DAY)
    plan = receipt_plan_history(conn, dates[0], DAY, component_id=COMPONENT, warehouse_id=WAREHOUSE)
    plan["overdue"] = (plan.date - plan.promised_date).dt.days.clip(lower=0)
    suppliers = build_supplier_features(inputs, dates, plan)
    stock = build_stockpoint_features(inputs, dates, suppliers, plan)
    suppliers = suppliers[suppliers.as_of_date.between(pd.Timestamp(first), pd.Timestamp(last))].copy()
    stock = stock[stock.as_of_date.between(pd.Timestamp(first), pd.Timestamp(last))].copy()
    return score_single_source(conn, stock, suppliers, plan)


def score_single_source(conn, stock, suppliers, plan):
    """Score one warehouse and one dedicated supplier per component."""
    _write(conn, "features.stockpoint_daily", stock)
    _write(conn, "features.supplier_daily", suppliers)
    model = Models(reference=True)
    stock["p_stockout_14d"] = model.p_stock(stock)
    stock["rule_score"] = scoring.stockpoint_rule_score(stock)
    stock["score"] = scoring.stockpoint_score(stock.p_stockout_14d, stock.rule_score)
    stock["level"] = scoring.level_of(stock.score)
    stock["tti_days"] = stock.cover_after_inbound
    suppliers["anomaly_score"] = model.anomaly(suppliers)
    keys = pd.MultiIndex.from_frame(stock[["as_of_date", "primary_supplier_id"]])
    stock["anomaly_score"] = suppliers.set_index(["as_of_date", "supplier_id"]).anomaly_score.reindex(keys).to_numpy()
    stock["model_version"] = model.provenance["stockpoint"]["model_version"]
    _write(conn, "serving.risk_scores_stockpoint", stock[["as_of_date", "component_id", "warehouse_id", "primary_supplier_id",
           "score", "level", "rule_score", "cover_days", "tti_days", "p_stockout_14d", "anomaly_score", "model_version"]])
    _write(conn, "serving.risk_scores_component", stock.rename(columns={"p_stockout_14d": "ml_disruption_prob"})[
           ["as_of_date", "component_id", "score", "level", "tti_days", "ml_disruption_prob", "model_version"]])
    exposure = (100 * scoring.clip01((1.3-stock.inv_vs_safety)/1.3) * stock.criticality / 3).set_axis(keys)
    supplier_keys = pd.MultiIndex.from_frame(suppliers[["as_of_date", "supplier_id"]])
    subs = scoring.supplier_subscores(suppliers, pd.Series(exposure.reindex(supplier_keys).to_numpy(), index=suppliers.index))
    suppliers["rule_score"] = scoring.supplier_rule_score(subs, scoring.get_supplier_rule_weights(model.directory))
    suppliers["ml_disruption_prob"] = model.p_sup(suppliers)
    suppliers["score"] = scoring.supplier_score(suppliers.ml_disruption_prob, suppliers.rule_score)
    suppliers["level"] = scoring.level_of(suppliers.score)
    suppliers["model_version"] = model.provenance["supplier"]["model_version"]
    _write(conn, "serving.risk_scores_supplier", pd.concat([suppliers[["as_of_date", "supplier_id", "score", "level",
           "rule_score", "ml_disruption_prob", "anomaly_score", "model_version"]], subs.add_suffix("_sub")], axis=1))
    return stock, plan, model


def issue_case(conn, stock, plan, model):
    from supplypulse.risk.case_public_context import load_public_context, public_context_evidence
    policy = AlertParams.from_settings()
    alerts = detect_alerts(add_signals(stock), policy)
    if len(alerts) != 1 or alerts.iloc[0].created.date() != DAY or tuple(alerts.iloc[0][["prev_level", "new_level"]]) != ("medium", "high"):
        raise ValueError(f"The supplied models and policy must reproduce one Medium to High case on {DAY}. Scores: "
                         + str(stock[["as_of_date", "score", "level"]].to_dict("records")))
    alert = alerts.iloc[0]
    schedule = plan[plan.date == pd.Timestamp(DAY)]
    context = component_context(DAY, alert.on_hand, alert.avg_daily_usage, schedule)
    context["source_batches"] = sorted({*context["source_batches"], f"{BATCH}-{DAY}"})
    context["model_version"] = alert.model_version
    context["alert_policy"] = dict(raise_score=policy.raise_score, persistence_days=policy.persistence_days,
                                   min_signals=policy.min_signals, first_qualifying_day=str(alert.streak_observed_from.date()))
    action, loss, options = _component_economics(conn, alert, 100, "A", None, schedule)
    evidence = EvidenceBuilder(conn, model)
    evidence.precompute_shap(alerts)
    items = evidence.component_evidence(alert, schedule)
    load_public_context(conn)
    public_items = public_context_evidence(conn, SHIPMENT, DAY)
    if len(public_items) != 1:
        raise ValueError("The archived public evidence must match the shipment route and case date.")
    items.extend(public_items)
    row = dict(alert_id=1, entity_type="component", entity_id=COMPONENT, warehouse_id=WAREHOUSE,
               driver_supplier_id=SUPPLIER, as_of_date=DAY, created_at=datetime.combine(DAY, time.max), prev_level=alert.prev_level,
               new_level=alert.new_level, score=float(alert.score), priority=float(alert.priority), expected_loss=float(loss),
               tti_days=float(alert.cover_days), status="open", assigned_owner="Jury buyer",
               confirmed_signals=alert.signals, recommended_action=action, prescriptive_action_options=json.dumps(options),
               backup_supplier_id=None, resolved_at=None, planning_context=json.dumps(context))
    events = pd.DataFrame(items).assign(alert_id=1)
    events["event_time"] = pd.to_datetime(events.event_time)
    persist_alert_batch([row], events, connection=conn.connection.driver_connection)
    return row["alert_id"]


def reproduce(conn):
    from supplypulse.risk.case_public_context import load_map_observations
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": BATCH})
    latest = conn.execute(text("SELECT max(date) FROM dwh.fact_inventory_daily")).scalar()
    if latest and latest > DAY:
        raise ValueError("Use an empty or October 31 jury demo database to keep the Scenario Lab on the case date.")
    alert_id = conn.execute(text("""SELECT alert_id FROM serving.alerts WHERE entity_type='component'
        AND entity_id=:cid AND warehouse_id=:wid AND as_of_date=:day"""), dict(cid=COMPONENT, wid=WAREHOUSE, day=DAY)).scalar()
    if not alert_id:
        load_operations(conn)
        stock, plan, model = score_history(conn)
        alert_id = issue_case(conn, stock, plan, model)
    # Earlier restores scored only the final alert window. Score the preceding
    # inventory history with the same models, preserving the issued alert.
    intervals = conn.execute(text("""SELECT missing_from, missing_to FROM serving.stockpoint_snapshot_gaps()
        WHERE component_id=:cid AND warehouse_id=:wid AND missing_to < :first"""),
        {"cid": COMPONENT, "wid": WAREHOUSE, "first": FIRST}).all()
    for start, end in intervals:
        score_history(conn, start, end)
    load_map_observations(conn)
    history = conn.execute(text("""SELECT as_of_date::text AS day,on_hand,safety_stock,sm_lt_pct_change,
        round(r.score::numeric,2)::float AS score,r.level FROM features.stockpoint_daily f
        JOIN serving.risk_scores_stockpoint r USING (as_of_date, warehouse_id, component_id)
        WHERE component_id=:cid AND warehouse_id=:wid AND as_of_date>=:first ORDER BY as_of_date"""),
                           {"cid": COMPONENT, "wid": WAREHOUSE, "first": FIRST}).mappings().all()
    if not conn.execute(text("SELECT 1 FROM serving.risk_scores_shipment WHERE shipment_id=:s AND as_of_date=:d"),
                        {"s": SHIPMENT, "d": DAY}).scalar():
        from supplypulse.models.score import score_open_shipments
        suppliers = pd.read_sql(text("SELECT * FROM features.supplier_daily WHERE supplier_id=:s AND as_of_date=:d"),
                                conn, params={"s": SUPPLIER, "d": DAY}, parse_dates=["as_of_date"])
        model = Models(reference=True)
        scored = score_open_shipments(conn, suppliers, model, pd.Timestamp(DAY))
        lot = scored.loc[scored.shipment_id == SHIPMENT].rename(columns={"p_delay_adj": "delay_prob"})
        lot = lot.assign(model_version=model.provenance["shipment"]["model_version"])
        _write(conn, "serving.risk_scores_shipment", lot[["shipment_id", "as_of_date", "score", "level", "delay_prob", "model_version"]])
    if not conn.execute(text("SELECT 1 FROM serving.forecasts WHERE component_id=:c AND generated_on=:d"),
                        {"c": COMPONENT, "d": DAY}).scalar():
        from supplypulse.models.forecast import _seasonal_fallback
        demand = pd.read_sql(text("SELECT date AS ds, demand_qty AS y FROM dwh.fact_demand_daily "
                                  "WHERE component_id=:c AND warehouse_id=:w AND date<=:d ORDER BY date"),
                             conn, params={"c": COMPONENT, "w": WAREHOUSE, "d": DAY}, parse_dates=["ds"])
        forecast = _seasonal_fallback(demand, 30).rename(columns={"ds": "forecast_date", "method": "model_version"})
        _write(conn, "serving.forecasts", forecast.assign(component_id=COMPONENT, generated_on=DAY))
    scenario = run_scenario(Params(scope="component", component_id=COMPONENT, warehouse_id=WAREHOUSE,
                            delay_days=14, bridge_days=10, bridge_lead_days=2,
                            n_sims=800, seed=7), ScenarioData(conn), include_comparison=True)
    return dict(alert_id=alert_id, alert_url=f"/app/alerts?alert_id={alert_id}", component=COMPONENT, warehouse=WAREHOUSE,
                supplier=SUPPLIER, order=ORDER, shipment=SHIPMENT, daily_scores=list(map(dict, history)),
                scenario_inputs=scenario["params"], comparison=scenario["comparison"], as_of_date=scenario["as_of_date"])
