"""Generate and evaluate the frozen PO warning rule in an empty, migrated demo database."""
import argparse
import json
from contextlib import closing
from datetime import date
from pathlib import Path

from sqlalchemy import text

from supplypulse.data_gen.erp_generator import LOAD_COLUMNS, LOAD_ORDER, GenConfig, generate
from supplypulse.db import get_connection, get_engine
from supplypulse.ingestion.common import copy_df
from supplypulse.risk.order_warning import RULE_VERSION, run_shadow
from supplypulse.risk.order_warning_evaluation import evaluate_database, replay_days

START, END, THROUGH = date(2027, 9, 1), date(2027, 10, 17), date(2027, 10, 31)
WAREHOUSE, BUYER, SEED = "W01", "synthetic-buyer", 9137


def load_fixture():
    with closing(get_connection()) as conn, conn, conn.cursor() as cur:
        cur.execute("SELECT EXISTS (SELECT 1 FROM dwh.dim_supplier) OR EXISTS (SELECT 1 FROM serving.alerts)")
        if cur.fetchone()[0]:
            raise ValueError("Use an empty migrated database. The evaluation fixture inserts fresh synthetic records.")
        cfg = GenConfig(seed=SEED, n_suppliers=15, n_components=40, n_warehouses=3, months=9,
                        end_date=THROUGH, use_external=False)
        tables = generate(cfg)
        for name in LOAD_ORDER:
            rows, cols = tables[name], list(LOAD_COLUMNS[name])
            if name == "fact_inventory_daily":
                rows["batch_id"] = "sim-stock-" + rows.date.astype(str)
                cols.append("batch_id")
            if name in {"fact_orders", "fact_shipments"}:
                rows["batch_id"] = f"sim-{SEED}-{name}"
            copy_df(cur, rows, f"dwh.{name}", cols)
        # Reconcile all actual receipts in the pilot window against the generated source ledger.
        orders = tables["fact_orders"].query("warehouse_id == @WAREHOUSE").set_index("order_id")
        lots = tables["fact_shipments"].dropna(subset=["actual_arrival"])
        lots = lots[lots.order_id.isin(orders.index) & lots.actual_arrival.between(START, THROUGH)]
        expected = {(r.shipment_id, r.order_id, r.actual_arrival, int(r.qty_received)) for r in lots.itertuples()}
        cur.execute("""SELECT shipment_id,order_id,actual_arrival,s.qty_received FROM dwh.fact_shipments s
            JOIN dwh.fact_orders o USING(order_id) WHERE o.warehouse_id=%s AND actual_arrival BETWEEN %s AND %s""",
                    (WAREHOUSE, START, THROUGH))
        if set(cur.fetchall()) != expected:
            raise ValueError("Imported receipt dates and quantities differ from the synthetic source ledger.")
        return {"receipts_checked": len(expected), "received_units": int(lots.qty_received.sum()),
                "partial_receipts": int((lots.qty_received < lots.qty_shipped).sum())}


def snapshot(engine):
    with engine.connect() as conn:
        result = {}
        for name, table in (("cases", "alerts"), ("observations", "order_warning_observations")):
            count, digest = conn.execute(text(f"""SELECT count(*), md5(string_agg(to_jsonb(t)::text,''
                ORDER BY to_jsonb(t)::text)) FROM serving.{table} t""")).one()
            result[name] = (count, digest)
        return result


def rehearse():
    ledger = load_fixture()
    eng = get_engine()
    try:
        for day in replay_days(START, END):
            run_shadow(day, WAREHOUSE, BUYER, eng)
        first = snapshot(eng)
        for day in replay_days(START, END):
            if run_shadow(day, WAREHOUSE, BUYER, eng)["status"] != "already recorded":
                raise RuntimeError("Replay created a new daily observation.")
        if snapshot(eng) != first:
            raise RuntimeError("Replay changed cases or evidence.")
        with eng.connect() as conn:
            queued = conn.execute(text("""SELECT count(*) FROM serving.notification_outbox n
                JOIN serving.alerts a USING(alert_id) WHERE a.is_shadow""")).scalar_one()
            without_source = conn.execute(text("""SELECT count(*) FROM serving.alerts WHERE is_shadow AND
                (jsonb_array_length(planning_context->'source_batches')=0 OR planning_context->>'rule_version' IS NULL)""")).scalar_one()
        if queued or without_source:
            raise RuntimeError("A shadow case entered the outbox or lacked provenance.")
        return {"source": "Synthetic warehouse replay", "seed": SEED, "rule": RULE_VERSION,
                "warehouse": WAREHOUSE, "ledger": ledger, "same_cases_and_evidence_after_replay": True,
                "shadow_notifications": queued, "observations": first["observations"][0],
                **evaluate_database(WAREHOUSE, START, END, THROUGH, eng)}
    finally:
        eng.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Save the verified evaluation as UTF-8 JSON")
    args = parser.parse_args()
    report = json.dumps(rehearse(), indent=2)
    if args.output:
        args.output.write_text(report + "\n", encoding="utf-8")
    print(report)
