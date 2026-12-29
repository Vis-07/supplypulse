"""Expand only the packaged local October snapshot. No production or external data."""
import csv
import hashlib
import io
import json
import zipfile
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import text

from supplypulse.config import get_settings
from supplypulse.data_gen import erp_generator as erp
from supplypulse.data_gen.industry_case import DAY, _write, score_single_source
from supplypulse.db import get_engine
from supplypulse.features.build_features import build_stockpoint_features, build_supplier_features, load_inputs
from supplypulse.models.forecast import _seasonal_fallback
from supplypulse.models.score import score_open_shipments
from supplypulse.risk.alerts import AlertParams, add_signals, coalesce_alert_episodes, detect_alerts, stockpoint_series
from supplypulse.risk.generate import issue_detected_alerts, supplier_alert_params, supplier_series
from supplypulse.risk.receipts import receipt_plan_history

BATCH = "portfolio61-v1"
CFG = erp.GenConfig(seed=6110, months=8, end_date=DAY, use_external=False)
DATES = pd.date_range(CFG.start_date, DAY)
ARCHIVE = Path(__file__).resolve().parents[1] / "data/sample/portfolio61_2026-10-31.zip"


def simulate(suppliers):
    rng = np.random.default_rng(CFG.seed)
    suppliers = suppliers.sort_values("supplier_id").reset_index(drop=True).copy()
    suppliers["archetype"] = rng.choice(erp.ARCH_NAMES, len(suppliers), p=erp.ARCH_PROBS)
    wh = pd.DataFrame(erp.WAREHOUSES, columns=["warehouse_id","warehouse_name","country_iso3","lat","lon","port","region"])
    carriers = pd.DataFrame(erp.CARRIERS, columns=erp.LOAD_COLUMNS["dim_carrier"])
    components, links, assignments = [], [], {}
    for n, s in enumerate(suppliers.itertuples()):
        cid = "CX" + s.supplier_id[1:]
        components.append(dict(component_id=cid, component_name=f"{s.category} part {cid}", category=s.category,
                               criticality=str(rng.choice(list("ABC"))), unit_cost=int(rng.integers(80, 3201))))
        links.append(dict(component_id=cid, supplier_id=s.supplier_id, is_primary=True, share_pct=1.0,
                          contract_lead_time_days=int(rng.integers(10, 27))))
        assignments[cid] = [wh.warehouse_id.iloc[n % len(wh)]]
    components, links = pd.DataFrame(components), pd.DataFrame(links)
    events = [e for e, _, _ in erp.build_events(rng, CFG, suppliers, links, components)]
    orders, lots, inventory, demand = erp.simulate_operations(
        rng, DATES, suppliers, components, links, wh, carriers, events, None, assignments=assignments)
    orders["order_id"] = "X" + orders.order_id
    lots["order_id"] = "X" + lots.order_id
    lots["shipment_id"] = "X" + lots.shipment_id
    # Cap dispatch at the snapshot date so in-transit lots have already departed.
    lots["ship_date"] = lots.ship_date.map(lambda day: min(day, DAY))
    for frame in (orders, lots, inventory, demand):
        frame["batch_id"] = BATCH
        frame["source"] = erp.SOURCE
    return dict(dim_component=components, supplier_components=links, fact_orders=orders,
                fact_shipments=lots, fact_inventory_daily=inventory, fact_demand_daily=demand)


def score(conn, ids, components):
    inputs = load_inputs(conn)
    for name in ("sup", "comp", "sc", "ship", "order_terms", "inv", "dem"):
        frame = inputs[name]
        mask = frame.component_id.isin(components) if "component_id" in frame else frame.supplier_id.isin(ids)
        inputs[name] = frame.loc[mask].copy()
    plan = receipt_plan_history(conn, CFG.start_date, DAY)
    plan = plan[plan.component_id.isin(components)].copy()
    plan["overdue"] = (plan.date - plan.promised_date).dt.days.clip(lower=0)
    suppliers = build_supplier_features(inputs, DATES, plan)
    stock = build_stockpoint_features(inputs, DATES, suppliers, plan)
    start = pd.Timestamp(DAY - timedelta(days=91))
    suppliers = suppliers[suppliers.as_of_date >= start].copy()
    stock = stock[stock.as_of_date >= start].copy()
    _, _, model = score_single_source(conn, stock, suppliers, plan)
    lots = score_open_shipments(conn, suppliers, model, pd.Timestamp(DAY))
    lots = lots[lots.supplier_id.isin(ids)].rename(columns={"p_delay_adj":"delay_prob"}).copy()
    lots["model_version"] = model.provenance["shipment"]["model_version"]
    _write(conn, "serving.risk_scores_shipment", lots[["shipment_id","as_of_date","score","level","delay_prob","model_version"]])
    forecasts = []
    for cid, group in inputs["dem"].groupby("component_id"):
        series = group.sort_values("date").rename(columns={"date":"ds","demand_qty":"y"})
        forecast = _seasonal_fallback(series[["ds","y"]], 30).rename(columns={"ds":"forecast_date","method":"model_version"})
        forecasts.append(forecast.assign(component_id=cid, generated_on=DAY))
    _write(conn, "serving.forecasts", pd.concat(forecasts, ignore_index=True))
    points = stockpoint_series(conn)
    alerts = detect_alerts(add_signals(points[points.component_id.isin(components)].copy()), AlertParams.from_settings())
    series = supplier_series(conn)
    raw = detect_alerts(series[series.supplier_id.isin(ids)].copy(), supplier_alert_params(), entity="supplier_id")
    warnings = coalesce_alert_episodes(raw, entity="supplier_id", merge_gap_days=14, issuance_snapshot=True)
    directory = pd.read_sql("SELECT supplier_id,backup_supplier_id FROM dwh.dim_supplier", conn).set_index("supplier_id")
    return issue_detected_alerts(conn, alerts, warnings, directory, connection=conn.connection.driver_connection)


def verify(conn):
    result = dict(conn.execute(text("""
        SELECT (SELECT count(*) FROM dwh.dim_supplier) AS suppliers,
          (SELECT count(DISTINCT supplier_id) FROM serving.risk_scores_supplier
           WHERE as_of_date=:day AND score BETWEEN 0 AND 100 AND level IS NOT NULL) AS scored,
          (SELECT count(DISTINCT supplier_id) FROM dwh.fact_orders JOIN dwh.fact_shipments USING(order_id)
           WHERE actual_arrival<=:day) AS with_receipts,
          (SELECT count(DISTINCT warehouse_id) FROM dwh.fact_inventory_daily
           JOIN serving.risk_scores_stockpoint USING(warehouse_id,component_id)
           WHERE date=:day AND as_of_date=:day AND score BETWEEN 0 AND 100) AS warehouses,
          (SELECT count(*) FROM dwh.fact_inventory_daily i WHERE i.date=:day) AS stockpoints,
          (SELECT count(*) FROM serving.risk_scores_stockpoint WHERE as_of_date=:day AND score BETWEEN 0 AND 100) AS points_scored,
          (SELECT count(DISTINCT component_id) FROM serving.forecasts WHERE generated_on=:day) AS forecast_components,
          (SELECT count(*) FROM dwh.fact_shipments s LEFT JOIN serving.risk_scores_shipment r
             ON r.shipment_id=s.shipment_id AND r.as_of_date=:day
           WHERE s.batch_id=:batch AND s.actual_arrival IS NULL AND r.score IS NULL) AS missing_shipment_scores
    """), dict(day=DAY, batch=BATCH)).mappings().one())
    expected = dict(suppliers=61, scored=61, with_receipts=61, warehouses=9, stockpoints=64,
                    points_scored=64, forecast_components=59, missing_shipment_scores=0)
    if result != expected:
        raise ValueError(result)
    return result


def expand(conn):
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": BATCH})
    if not conn.scalar(text("""SELECT EXISTS(SELECT 1 FROM dwh.erp_ingestion_registry WHERE entity_type='demo_snapshot'
        AND source_system='synthetic_demo_restore' AND status='SUCCESS' AND batch_id='2026-10-31'
        AND file_checksum='e996976c86a5d5174c1b96758df570f8b0095bc5e460d1c6c0d52bc45615854b')
        AND (SELECT max(date) FROM dwh.fact_inventory_daily)=:day
        AND EXISTS(SELECT 1 FROM dwh.dim_component WHERE component_id='C-VALVE')"""), {"day":DAY}):
        raise ValueError("Restore the packaged snapshot and valve case first.")
    if conn.scalar(text("SELECT EXISTS(SELECT 1 FROM dwh.fact_orders WHERE batch_id=:b)"), {"b":BATCH}):
        return verify(conn)
    suppliers = pd.read_sql(text("""SELECT * FROM dwh.dim_supplier s WHERE
        NOT EXISTS(SELECT 1 FROM dwh.supplier_components c WHERE c.supplier_id=s.supplier_id)
        AND NOT EXISTS(SELECT 1 FROM dwh.fact_orders o WHERE o.supplier_id=s.supplier_id)
        AND NOT EXISTS(SELECT 1 FROM serving.risk_scores_supplier r WHERE r.supplier_id=s.supplier_id)
        ORDER BY supplier_id"""), conn)
    if len(suppliers) != 53:
        raise ValueError("Expected the 53 unlinked suppliers in the original snapshot.")
    if hashlib.sha256(ARCHIVE.read_bytes()).hexdigest() != "df8b7bc8caa81e3958e4abf13f4e7880057693c9c2ba9ffb85b74c0ef41b08ca":
        raise ValueError("Expanded portfolio archive checksum mismatch.")
    with zipfile.ZipFile(ARCHIVE) as archive, conn.connection.cursor() as cur:
        for table in ("dim_component", "supplier_components", "fact_orders", "fact_shipments",
                      "fact_inventory_daily", "fact_demand_daily"):
            columns = list(erp.LOAD_COLUMNS[table])
            if table in ("fact_inventory_daily", "fact_demand_daily"):
                columns.extend(["source", "batch_id"])
            with archive.open(table + ".csv") as raw, io.TextIOWrapper(raw, encoding="utf-8", newline="") as stream:
                if next(csv.reader([stream.readline()])) != columns:
                    raise ValueError(f"Unexpected column names in {table}.csv")
                cur.copy_expert(f"COPY dwh.{table} ({','.join(columns)}) FROM STDIN WITH CSV", stream)
    conn.execute(text("SELECT dwh.seed_factory_network()"))
    components = conn.execute(text("SELECT DISTINCT component_id FROM dwh.fact_orders WHERE batch_id=:batch"),
                              {"batch": BATCH}).scalars()
    alerts = score(conn, set(suppliers.supplier_id), set(components))
    return {**verify(conn), **alerts}


if __name__ == "__main__":
    settings = get_settings()
    if settings.environment != "demo" or not settings.postgres_db.startswith("supplypulse_demo_"):
        raise SystemExit("Only a local supplypulse_demo_ database in demo mode is supported.")
    with get_engine().begin() as conn:
        print(json.dumps(expand(conn), indent=2))
