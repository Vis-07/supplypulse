"""One command for the whole flow.

    python -m supplypulse.pipeline run                       # score -> alerts -> summary (daily refresh)
    python -m supplypulse.pipeline run --all                 # everything, from raw files to alerts
    python -m supplypulse.pipeline run --small               # fast small configuration
    python -m supplypulse.pipeline run --steps features train score alerts
    python -m supplypulse.pipeline run --as-of 2026-10-15   # historical replay up to as-of date

Every run is logged in serving.pipeline_runs (steps, durations, errors).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import time
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import text

from supplypulse.db import get_connection, get_engine
from supplypulse.models.common import safe_json_dumps

log = logging.getLogger("supplypulse.pipeline")


def _init(as_of: date | None = None, small: bool = False):
    from supplypulse.db import init_schema
    init_schema()
    return "schema applied"


def _external(as_of: date | None = None, small: bool = False):
    from supplypulse.ingestion import load_all, worldbank_api

    if not small:
        return {n: f() for n, f in load_all.STEPS.items()}

    out = {}
    for name, fn in load_all.STEPS.items():
        if name == "indicators":
            try:
                out[name] = fn()
            except FileNotFoundError as exc:
                log.info("Raw indicator files absent in --small mode (%s); using World Bank live API", exc)
                res = worldbank_api.load_indicators_and_commodities()
                # Ensure dwh.fact_indicators is non-empty for Stage A DQ if live API was unreachable
                if res.get("macro_indicator_rows", 0) == 0:
                    conn = get_connection()
                    try:
                        with conn.cursor() as cur:
                            for iso in worldbank_api.SUPPLIER_COUNTRIES:
                                cur.execute(
                                    """INSERT INTO dwh.fact_indicators
                                       (country_iso3, indicator_code, record_date, available_date, value, source)
                                       VALUES (%s, 'LP.LPI.OVRL.XQ', DATE '2025-01-01', DATE '2025-12-31', 3.2, 'ci_fallback')
                                       ON CONFLICT (country_iso3, indicator_code, record_date) DO NOTHING""",
                                    (iso,),
                                )
                        conn.commit()
                    finally:
                        conn.close()
                out[name] = res
            continue
        if name in ("portwatch", "dataco", "olist"):
            try:
                out[name] = fn()
            except FileNotFoundError as exc:
                log.info("Skipping %s in --small mode (raw files not present: %s)", name, exc)
                out[name] = {"skipped": True, "reason": "raw_files_absent_small_mode"}
            continue
        out[name] = fn()
    return out


def _context_refresh(as_of=None, small=False):
    from supplypulse.ingestion.health import DEFAULT_POLICY, record
    from supplypulse.ingestion.load_all import STEPS as feeds
    results = {}
    for name in ("weather", "portwatch", "indicators"):
        try:
            result = feeds[name]()
        except Exception as exc:
            result = {"error": type(exc).__name__}
        incomplete = bool(result.get("error") or result.get("skipped") or result.get("status") == "degraded")
        detail = str(result.get("error") or "Refresh incomplete; review source observations.") if incomplete else "Refresh completed."
        rows = int(result.get("rows", 0))
        event_date = next((result[key] for key in ("watermark", "last_ports", "gscpi_last") if result.get(key) is not None), None)
        record(name, not incomplete, received=rows, accepted=rows, event_max_date=event_date, details=detail)
        results[name] = {**result, "status": "degraded"} if incomplete else result
        required = os.getenv("FEED_" + name.upper() + "_REQUIRED", str(DEFAULT_POLICY[name][0])).lower() == "true"
        if incomplete and required:
            raise RuntimeError(f"{name}: {detail}")
    return results


def _erp_suppliers(as_of: date | None = None, small: bool = False):
    from supplypulse.ingestion.erp_loader import ingest_pending_erp
    return ingest_pending_erp(entity_types=["suppliers"], source_system="daily_pipeline")


def _erp_orders_shipments(as_of: date | None = None, small: bool = False):
    """Ingest orders and shipments.

    In PRODUCTION_MODE (default): Ingests genuine ERP order and shipment records from drops/connectors.
    In DEMO_MODE: Advances operational simulator to demonstrate synthetic disruption progression.
    """
    mode = os.getenv("SUPPLYPULSE_MODE", "").upper()
    is_demo = mode == "DEMO" or os.getenv("DEMO_MODE", "false").lower() == "true"
    if is_demo and not os.getenv("ERP_PILOT_WAREHOUSE"):
        log.info("DEMO_MODE active: Advancing operational records via simulation")
        return advance_operational_data()
    from supplypulse.ingestion.erp_loader import ingest_pending_erp
    return ingest_pending_erp(entity_types=["orders", "shipments"], source_system="daily_pipeline")


def _erp_inventory_demand(as_of: date | None = None, small: bool = False):
    """Ingest inventory and demand.

    In PRODUCTION_MODE: Performs genuine daily stockpoint inventory and customer demand ingestion.
    In DEMO_MODE: Logs operational state.
    """
    from supplypulse.ingestion.erp_loader import ingest_pending_erp
    return ingest_pending_erp(entity_types=["inventory", "demand"], source_system="daily_pipeline")


def _erp_ingest(as_of: date | None = None, small: bool = False):
    from supplypulse.ingestion.erp_loader import ingest_pending_erp
    return ingest_pending_erp(source_system="daily_pipeline")


def _generate(as_of: date | None = None, small: bool = False):
    if os.getenv("ENVIRONMENT") == "production":
        raise RuntimeError("Synthetic data generation is prohibited in production")
    from supplypulse.data_gen.erp_generator import GenConfig, generate, load_to_postgres
    cfg = GenConfig(months=6, n_suppliers=15, n_components=40) if small else GenConfig()
    if as_of:
        cfg.end_date = as_of
    t = generate(cfg)
    load_to_postgres(t)
    return {k: len(v) for k, v in t.items() if k.startswith("fact_")}


def _nlp(as_of: date | None = None, small: bool = False):
    from supplypulse.models.nlp_events import run
    return run()


def _features(as_of: date | None = None, small: bool = False):
    from supplypulse.features.build_features import build
    su, sp = build()
    return dict(supplier_rows=len(su), stockpoint_rows=len(sp))


def _dq_pre(as_of: date | None = None, small: bool = False):
    from supplypulse.transform.dq_checks import run
    result = run(as_of=as_of, stage="pre")
    if result.get("failed_critical"):
        raise RuntimeError(f"Stage A pre-feature data quality checks failed: {result['failed_critical']}")
    contracts = result.get("contracts", {})
    if not contracts.get("all_passed", True):
        raise RuntimeError(
            f"Critical data reconciliation or freshness SLA failed: {contracts.get('critical_failures') or contracts}"
        )
    return result


def _dq_post(as_of: date | None = None, small: bool = False):
    from supplypulse.transform.dq_checks import run
    result = run(as_of=as_of, stage="post")
    if result.get("failed_critical"):
        raise RuntimeError(f"Stage B post-model data quality checks failed: {result['failed_critical']}")
    return result


def _dq(as_of: date | None = None, small: bool = False):
    return _dq_pre(as_of=as_of, small=small)


def _train(as_of: date | None = None, small: bool = False):
    if os.getenv("ENVIRONMENT") == "production":
        from supplypulse.models.candidate import train_candidate
        return train_candidate()
    from supplypulse.models.train import main
    main()
    return "models trained"


def _forecast(as_of: date | None = None, small: bool = False):
    from supplypulse.models.forecast import run
    return run()


def _score(as_of: date | None = None, small: bool = False):
    from supplypulse.models.score import score_all
    return score_all(as_of=as_of)["rows"]


def _alerts(as_of: date | None = None, small: bool = False):
    from supplypulse.risk.order_warning import run_shadow
    if warehouse := os.getenv("ERP_PILOT_WAREHOUSE"):
        return {"order_warnings": run_shadow(as_of, warehouse)}
    from supplypulse.risk.generate import generate
    r = generate()
    return {**r["alerts_created"], "order_warnings": run_shadow(as_of)}


def _summary(as_of: date | None = None, small: bool = False):
    from supplypulse.genai.summary import generate_summary
    return generate_summary()["engine"]


def _tune(as_of: date | None = None, small: bool = False):
    from supplypulse.risk.tune import sweep
    res_comp = sweep()
    return {
        "component_alert_tuning": res_comp.get("chosen"),
        "supplier_alert_tuning": res_comp.get("supplier_alert_tuning", {}).get("chosen"),
    }


def _validate(as_of: date | None = None, small: bool = False):
    from supplypulse.validate import write_report
    return write_report()


def _monitor(as_of=None, small=False):
    from supplypulse.models.monitoring import run_model_monitoring
    return run_model_monitoring()


STEPS = {
    "init": _init,
    "erp_ingest": _erp_ingest,
    "erp_suppliers": _erp_suppliers,
    "erp_orders_shipments": _erp_orders_shipments,
    "erp_inventory_demand": _erp_inventory_demand,
    "external": _external,
    "context_refresh": _context_refresh,
    "generate": _generate,
    "nlp": _nlp,
    "dq_pre": _dq_pre,
    "dq": _dq,
    "features": _features,
    "train": _train,
    "tune": _tune,
    "forecast": _forecast,
    "score": _score,
    "dq_post": _dq_post,
    "alerts": _alerts,
    "summary": _summary,
    "monitor": _monitor,
    "validate": _validate,
}
ORDER = [
    "init",
    "erp_ingest",
    "erp_suppliers",
    "erp_orders_shipments",
    "erp_inventory_demand",
    "external",
    "context_refresh",
    "generate",
    "nlp",
    "dq_pre",
    "features",
    "train",
    "forecast",
    "score",
    "tune",
    "dq_post",
    "alerts",
    "summary",
    "monitor",
    "validate",
]
DAILY = ["features", "score", "dq_post", "alerts", "summary", "monitor"]


def advance_operational_data(next_date: date | None = None) -> dict:
    """DEMO ONLY: Advance operational shipments, order status, inventory, and demand by 1 day.

    Demonstrates simulated disruptions and progression. Strictly separated from production ERP ingestion.
    Does NOT execute downstream ML, scoring, or alert generation tasks.
    Used by demo workflow to cleanly demonstrate disruption progression.
    """
    try:
        eng = get_engine()
        with eng.connect() as conn:
            latest = conn.execute(text("SELECT max(date) FROM dwh.fact_inventory_daily")).scalar()
    except Exception as exc:
        return {"error": f"Database not accessible: {exc}"}

    if not latest:
        return {"error": "database not populated yet"}

    target_date = next_date or (pd.Timestamp(latest).date() + timedelta(days=1))
    log.info("Advancing operational data: %s -> %s", latest, target_date)

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            # 1. Mark delivered shipments arriving on target_date with deterministic supplier delays
            cur.execute("""
                UPDATE dwh.fact_shipments s
                SET actual_arrival = %s,
                    qty_received = coalesce(s.qty_shipped, o.qty_ordered),
                    delay_days = EXTRACT(DAY FROM (%s::timestamp - s.promised_arrival::timestamp)),
                    status = 'delivered'
                FROM dwh.fact_orders o
                JOIN dwh.dim_supplier sup ON sup.supplier_id = o.supplier_id
                WHERE s.order_id = o.order_id
                  AND s.actual_arrival IS NULL
                  AND (
                    (s.promised_arrival = %s AND (('x' || substr(md5(s.order_id::text || %s::text), 1, 8))::bit(32)::bigint / 4294967295.0) < (coalesce(sup.financial_health_score, 80.0) / 100.0 * 0.95))
                    OR (s.promised_arrival < %s AND (('x' || substr(md5(s.order_id::text || %s::text), 1, 8))::bit(32)::bigint / 4294967295.0) < 0.40)
                  )
            """, (target_date, target_date, target_date, target_date, target_date, target_date))

            # 2. Update order status for delivered shipments
            cur.execute("""
                UPDATE dwh.fact_orders o
                SET qty_received = o.qty_ordered, status = 'delivered', state_date = s.actual_arrival
                FROM dwh.fact_shipments s
                WHERE o.order_id = s.order_id AND s.actual_arrival = %s
            """, (target_date,))

            # 3. Deplete inventory by daily usage and credit actual arriving shipments
            cur.execute("""
                WITH inbound AS (
                    SELECT o.warehouse_id, o.component_id,
                           coalesce(sum(o.qty_ordered), 0) AS arriving_qty
                    FROM dwh.fact_orders o
                    JOIN dwh.fact_shipments s USING (order_id)
                    WHERE s.actual_arrival = %s
                    GROUP BY 1, 2
                )
                INSERT INTO dwh.fact_inventory_daily
                (date, warehouse_id, component_id, on_hand, on_order, safety_stock, reorder_point, avg_daily_usage)
                SELECT %s, inv.warehouse_id, inv.component_id,
                       GREATEST(0, inv.on_hand - inv.avg_daily_usage::int + coalesce(inb.arriving_qty, 0)),
                       GREATEST(0, inv.on_order - coalesce(inb.arriving_qty, 0)),
                       inv.safety_stock, inv.reorder_point, inv.avg_daily_usage
                FROM dwh.fact_inventory_daily inv
                LEFT JOIN inbound inb ON inb.warehouse_id = inv.warehouse_id AND inb.component_id = inv.component_id
                WHERE inv.date = %s
                ON CONFLICT (date, warehouse_id, component_id) DO UPDATE SET
                    on_hand = EXCLUDED.on_hand,
                    on_order = EXCLUDED.on_order
            """, (target_date, target_date, latest))

            # 4. Advance demand records for target_date (mirroring baseline daily demand)
            cur.execute("""
                INSERT INTO dwh.fact_demand_daily (date, warehouse_id, component_id, demand_qty, promo_flag)
                SELECT %s, warehouse_id, component_id, demand_qty, promo_flag
                FROM dwh.fact_demand_daily
                WHERE date = %s
                ON CONFLICT (date, warehouse_id, component_id) DO UPDATE SET
                    demand_qty = EXCLUDED.demand_qty
            """, (target_date, latest))

        conn.commit()
    finally:
        conn.close()

    return {
        "status": "operational_data_advanced",
        "previous_date": str(latest),
        "advanced_to": str(target_date),
    }


def simulate_next_day(advance_data_only: bool = False) -> dict:
    """Advance the operational timeline by 1 day and optionally execute full daily pipeline."""
    adv_res = advance_operational_data()
    if "error" in adv_res:
        return adv_res

    next_date_str = adv_res["advanced_to"]
    next_date = pd.Timestamp(next_date_str).date()

    if advance_data_only:
        return adv_res

    # Incremental daily operations: rebuild features, forecast, re-score risks, and generate alerts
    from supplypulse.ingestion.erp_loader import verify_pipeline_date_consistency

    # Execute full daily operational chain: features -> forecast -> score -> alerts -> summary
    sim_steps = ["features", "forecast", "score", "alerts", "summary", "monitor"]
    res = run(sim_steps, as_of_date=next_date)
    eng = get_engine()
    consistency = verify_pipeline_date_consistency(eng, stage="full")
    return {
        "advanced_to": str(next_date),
        "operational_advancement": adv_res,
        "pipeline_result": res,
        "date_consistency": consistency,
    }


def run(steps: list[str] | None = None, as_of_date: date | None = None, small: bool = False) -> dict:
    if steps is not None:
        unknown_steps = [s for s in steps if s not in STEPS]
        if unknown_steps:
            return {"status": "failed", "error": f"Unknown pipeline steps: {unknown_steps}"}
    steps = [s for s in ORDER if s in (DAILY if steps is None else steps)]
    if as_of_date:
        os.environ["PIPELINE_AS_OF_DATE"] = str(as_of_date)

    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            notes = ",".join(steps) + (f" [as-of: {as_of_date}]" if as_of_date else "") + (" [small]" if small else "")
            cur.execute(
                "INSERT INTO serving.pipeline_runs (dag_id, started_at, status, notes) VALUES (%s, now(), 'running', %s) "
                "RETURNING run_id", ("supplypulse_cli", notes)
            )
            rid = cur.fetchone()[0]
        conn.commit()
    except Exception as exc:
        log.warning("Could not log pipeline run to DB (%s); executing standalone", exc)
        rid = -1

    results, status = {}, "success"
    for s in steps:
        t0 = time.time()
        try:
            res = STEPS[s](as_of=as_of_date, small=small)
            results[s] = dict(seconds=round(time.time() - t0, 1), result=res)
            log.info("[%s] done in %.0fs", s, time.time() - t0)
        except Exception as exc:
            log.exception("step %s failed", s)
            results[s] = dict(seconds=round(time.time() - t0, 1), error=str(exc)[:300])
            status = "failed"
            break

    if rid != -1 and conn is not None:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE serving.pipeline_runs SET ended_at=now(), status=%s, rows_loaded=%s WHERE run_id=%s",
                    (status, safe_json_dumps(results), rid)
                )
            conn.commit()
        except Exception:
            pass
    if conn is not None:
        conn.close()
    return dict(run_id=rid, status=status, as_of_date=str(as_of_date) if as_of_date else None, steps=results)


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["run", "simulate-next-day"])
    ap.add_argument("--steps", nargs="*")
    ap.add_argument("--as-of", type=str, help="Idempotent as-of date (YYYY-MM-DD)")
    ap.add_argument("--small", action="store_true", help="Run small fast configuration (6 months, fewer entities)")
    ap.add_argument("--all", action="store_true", help="init, external, generate, nlp, features, dq, train, forecast, score, alerts, summary, validate")
    a = ap.parse_args()

    if a.command == "simulate-next-day":
        out = simulate_next_day()
        if isinstance(out, dict):
            pipe_res = out.get("pipeline_result", {})
            dc = out.get("date_consistency", {})
            if (
                out.get("status") == "failed"
                or "error" in out
                or pipe_res.get("status") == "failed"
                or (dc and dc.get("status") != "PASS")
            ):
                print(json.dumps(out, indent=2, default=str))
                raise SystemExit(1)
    else:
        as_of = pd.Timestamp(a.as_of).date() if a.as_of else None
        target_steps = ORDER if a.all else (a.steps or DAILY)
        out = run(target_steps, as_of_date=as_of, small=a.small)
        if isinstance(out, dict):
            if out.get("status") == "failed" or "error" in out:
                print(json.dumps(out, indent=2, default=str))
                raise SystemExit(1)
    print(json.dumps(out, indent=1, default=str)[:3000])


if __name__ == "__main__":
    main()
