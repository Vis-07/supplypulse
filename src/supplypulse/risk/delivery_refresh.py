"""Recalculate today's receipt-dependent scores without replacing earlier snapshots."""
import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pandas as pd
from sqlalchemy import text

from supplypulse.api.deliveries import _rescore
from supplypulse.features.build_features import SUP_MIX, delivery_metrics, delivery_observations
from supplypulse.models.score import Models, score_open_shipments
from supplypulse.risk import scoring
from supplypulse.risk.alerts import AlertParams, add_signals, coalesce_alert_episodes, detect_alerts, stockpoint_series
from supplypulse.risk.generate import issue_detected_alerts, resolve_recovered, supplier_alert_params, supplier_series
from supplypulse.risk.receipts import outstanding_receipts


def _update(conn, table, where, values, keys):
    # Identifiers originate only from the feature builder and scoring code.
    columns = ", ".join(f"{key}=:{key}" for key in values)
    result = conn.execute(text(f"UPDATE {table} SET {columns} WHERE {where}"), {**keys, **values})
    if result.rowcount != 1:
        raise ValueError(f"Expected one current row in {table}")


def _alerts(conn, day, components, suppliers):
    points = stockpoint_series(conn)
    points = points[points.component_id.isin(components)]
    found = detect_alerts(add_signals(points), AlertParams.from_settings())
    series = supplier_series(conn)
    raw = detect_alerts(series[series.supplier_id.isin(suppliers)], supplier_alert_params(), entity="supplier_id")
    warnings = coalesce_alert_episodes(raw, entity="supplier_id", merge_gap_days=14, issuance_snapshot=True)
    found = found[pd.to_datetime(found.created).dt.date == day]
    warnings = warnings[pd.to_datetime(warnings.created).dt.date == day]
    if len(found) or len(warnings):
        directory = pd.read_sql("SELECT supplier_id,backup_supplier_id FROM dwh.dim_supplier", conn).set_index("supplier_id")
        issue_detected_alerts(conn, found, warnings, directory, connection=conn.connection.driver_connection)
    with conn.connection.cursor() as cur:
        resolve_recovered(cur)


def refresh_delivery(conn, job):
    # The receipt path takes a shared lock, so each refresh sees whole deliveries.
    conn.execute(text("SELECT pg_advisory_xact_lock(7823462)"))
    receipt = conn.execute(text("""SELECT o.component_id,o.supplier_id,
        (SELECT max(date) FROM dwh.fact_inventory_daily) AS day FROM serving.audit_log a
        JOIN dwh.fact_orders o ON o.order_id=a.details->'request'->>'order_id'
        WHERE a.action='record_delivery' AND a.details->'result'->>'job_id'=:job"""),
        {"job": str(job)}).mappings().one()
    return refresh_scope(conn, receipt)


def refresh_scope(conn, receipt, *, model=None, delivery=True):
    """Re-score a locked component and supplier scope in the caller's transaction."""
    sid, day = receipt["supplier_id"], receipt["day"]
    keys = dict(receipt)
    plan = outstanding_receipts(conn, day)
    plan["date"] = pd.Timestamp(day)
    plan["overdue"] = (plan.date-plan.promised_date).dt.days.clip(lower=0)
    if delivery:
        history = delivery_observations(conn, sid)
        # 120-day lead-time baseline plus its 45-day carry-forward window.
        dates = pd.date_range(end=day, periods=166)
        metrics = delivery_metrics(history, [sid], dates, plan[plan.supplier_id == sid])
        operational = {name: float(values[sid].iloc[-1]) for name, values in metrics.items() if not name.startswith("y_")}
        _update(conn, "features.supplier_daily", "supplier_id=:supplier_id AND as_of_date=:day", operational, keys)
    else:
        # Stream events preserve historical delivery measures and refresh all supplier mix inputs.
        operational = SUP_MIX
    model = model or Models()
    # A changed supplier can affect every warehouse carrying one of its parts.
    points = conn.execute(text("""SELECT i.component_id,i.warehouse_id,i.on_hand,i.on_order
        FROM dwh.fact_inventory_daily i WHERE i.date=:day AND (i.component_id=:component_id OR EXISTS
        (SELECT 1 FROM dwh.supplier_components sc WHERE sc.component_id=i.component_id
        AND sc.supplier_id=:supplier_id)) ORDER BY i.component_id,i.warehouse_id"""), keys).mappings().all()
    mix_cols = [c for c in SUP_MIX if c in operational]
    aggregates = ", ".join(f"sum(f.{c}*sc.share_pct)/nullif(sum(sc.share_pct),0) AS sm_{c}" for c in mix_cols)
    mixes = pd.read_sql(text(f"""SELECT sc.component_id,{aggregates},max(f.delay_mean_14d) sm_delay_max_14d
        FROM dwh.supplier_components sc JOIN features.supplier_daily f USING(supplier_id)
        WHERE f.as_of_date=:day GROUP BY sc.component_id"""), conn, params=keys).set_index("component_id")
    for point in points:
        scope = dict(point, as_of_date=day, request_id=uuid4().hex)
        part, warehouse = point["component_id"], point["warehouse_id"]
        if part in mixes.index:
            values = mixes.loc[part].to_dict()
            _update(conn, "features.stockpoint_daily",
                    "component_id=:component_id AND warehouse_id=:warehouse_id AND as_of_date=:as_of_date", values, scope)
        lots = plan[(plan.component_id == part) & (plan.warehouse_id == warehouse)].copy()
        _rescore(conn, scope, lots, model)

    # Co-suppliers of the delivered component share its inventory exposure.
    sup = pd.read_sql(text("""SELECT f.* FROM features.supplier_daily f WHERE as_of_date=:day AND
        (supplier_id=:supplier_id OR supplier_id IN (SELECT supplier_id FROM dwh.supplier_components
        WHERE component_id=:component_id))"""), conn, params=keys)
    exposures = pd.read_sql(text("""SELECT supplier_id,
        sum(100*least(1,greatest(0,(1.3-f.inv_vs_safety)/1.3))*f.criticality/3*share_pct)
        /nullif(sum(share_pct),0) AS exposure FROM features.stockpoint_daily f
        JOIN dwh.supplier_components USING(component_id) WHERE as_of_date=:day GROUP BY supplier_id"""),
        conn, params=keys).set_index("supplier_id").exposure
    sub = scoring.supplier_subscores(sup, sup.supplier_id.map(exposures))
    rule = scoring.supplier_rule_score(sub)
    probability = model.p_sup(sup)
    scores = scoring.supplier_score(probability, rule)
    anomalies = model.anomaly(sup)
    sup["as_of_date"] = pd.to_datetime(sup.as_of_date)
    transit = score_open_shipments(conn, sup, model, pd.Timestamp(day))
    if not transit.empty:
        transit = transit[transit.supplier_id == sid]
    run_id = uuid4().hex
    fingerprints = {name: {"rows": len(frame), "sha256": hashlib.sha256(frame.to_json().encode()).hexdigest()}
                    for name, frame in (("suppliers", sup.assign(inventory_exposure=sup.supplier_id.map(exposures))),
                                        ("shipments", transit))}
    versions = {task: model.provenance[task]["model_version"] for task in ("supplier", "shipment")}
    conn.execute(text("""INSERT INTO serving.scoring_runs(run_id,model_versions,input_fingerprints,code_sha256)
        VALUES (:run,cast(:versions AS jsonb),cast(:inputs AS jsonb),:code)"""),
        dict(run=run_id,versions=json.dumps(versions),inputs=json.dumps(fingerprints),
             code=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()))
    for idx, supplier in enumerate(sup.supplier_id):
        values = {f"{name}_sub": round(float(sub[name].iloc[idx]), 1) for name in sub}
        score = float(scores.iloc[idx])
        values.update(score=score, level=str(scoring.level_of(score)), rule_score=float(rule.iloc[idx]),
                      anomaly_score=float(anomalies[idx]), ml_disruption_prob=float(probability[idx]),
                      model_version=versions["supplier"], scoring_run_id=run_id)
        k = dict(day=day, supplier=supplier, anomaly=values["anomaly_score"])
        _update(conn, "serving.risk_scores_supplier", "supplier_id=:supplier AND as_of_date=:day", values, k)
        conn.execute(text("""INSERT INTO serving.anomalies(entity_type,entity_id,as_of_date,anomaly_score,is_anomaly)
            VALUES ('supplier',:supplier,:day,:anomaly,:anomaly>=0.98) ON CONFLICT(entity_type,entity_id,as_of_date)
            DO UPDATE SET anomaly_score=excluded.anomaly_score,is_anomaly=excluded.is_anomaly"""), k)
        conn.execute(text("""UPDATE serving.risk_scores_stockpoint SET anomaly_score=:anomaly
            WHERE primary_supplier_id=:supplier AND as_of_date=:day"""), k)

    for lot in transit.itertuples():
        conn.execute(text("""INSERT INTO serving.risk_scores_shipment(shipment_id,as_of_date,score,level,
            delay_prob,model_version,scoring_run_id) VALUES (:shipment,:day,:score,:level,:prob,:version,:run)
            ON CONFLICT(shipment_id,as_of_date) DO UPDATE SET score=excluded.score,level=excluded.level,
            delay_prob=excluded.delay_prob,model_version=excluded.model_version,scoring_run_id=excluded.scoring_run_id"""),
            dict(shipment=lot.shipment_id,day=day,score=lot.score,level=lot.level,prob=lot.p_delay_adj,
                 version=versions["shipment"],run=run_id))
    _alerts(conn, day, {p["component_id"] for p in points}, set(sup.supplier_id))
    return {"status": "success", "stockpoints": len(points), "suppliers": len(sup)}
