"""Read-only end-of-run reconciliation for an unattended factory with ERP sales."""

import argparse
import json
from datetime import date, timedelta

from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.streaming.briefing import refresh_briefing
from supplypulse.streaming.erp import active


def verify(first):
    if not active():
        raise SystemExit("Use a continuous simulation only.")
    engine = get_engine()
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
        if c.scalar(text("SELECT running FROM serving.stream_control")):
            raise SystemExit("Pause generation before reconciling daily balances.")
        if c.scalar(text("SELECT lag FROM serving.stream_workers WHERE role='consumer'")) != 0:
            raise SystemExit("Wait for the consumer to catch up.")
        if c.scalar(text("SELECT count(*) FROM serving.processed_events WHERE processing_status='failed'")):
            raise SystemExit("There are failed events. Inspect Data Health.")
        last = c.scalar(text("SELECT max(date) FROM dwh.fact_inventory_daily"))
        days = (last - first).days + 1
        if days <= 0:
            raise SystemExit("Choose a completed operating day.")
        events = c.execute(
            text("""SELECT processed_at, details FROM serving.processed_events
            WHERE event_type='factory.day' AND processing_status='processed'
            AND (details->>'snapshot')::date BETWEEN :first AND :last
            ORDER BY details->>'snapshot'"""),
            dict(first=first, last=last),
        ).all()
        if len(events) != days:
            raise SystemExit("Unexpected number of days in the ledger")
        checked = 0
        model_days = {}
        for i, event in enumerate(events):
            day = first + timedelta(days=i)
            if event.details["snapshot"] != str(day) or not event.details["sales_required"]:
                raise SystemExit(f"Missing day or ERP integration on {day}")
            if (
                c.scalar(
                    text("""SELECT count(*) FROM serving.live_imports
                WHERE kind='sale' AND filename=:ref AND status='imported'"""),
                    dict(ref="sales-" + str(day)),
                )
                != 1
            ):
                raise SystemExit(f"Expected exactly one sales batch on {day}")
            rows = c.execute(
                text("""SELECT i.component_id,i.warehouse_id,i.on_hand,i.on_order,
                CASE WHEN f.activated_on=i.date THEN 0 ELSE p.on_hand END AS opening,
                d.demand_qty,r.score,r.model_version FROM dwh.fact_inventory_daily i
                LEFT JOIN dwh.fact_inventory_daily p ON (p.component_id,p.warehouse_id,p.date)=(i.component_id,i.warehouse_id,i.date-1)
                LEFT JOIN dwh.factory_routes f ON f.component_id=i.component_id AND f.destination=i.warehouse_id
                LEFT JOIN dwh.fact_demand_daily d ON (d.component_id,d.warehouse_id,d.date)=(i.component_id,i.warehouse_id,i.date)
                LEFT JOIN serving.risk_scores_stockpoint r ON (r.component_id,r.warehouse_id,r.as_of_date)=(i.component_id,i.warehouse_id,i.date)
                WHERE i.date=:day"""),
                dict(day=day),
            ).all()
            ledger = {(x["component_id"], x["warehouse_id"]): x for x in event.details["rows"]}
            if not rows or len(rows) != len(ledger) or len({r.model_version for r in rows}) != 1:
                raise SystemExit(f"Missing balances or mixed model versions on {day}")
            model_days[rows[0].model_version] = model_days.get(rows[0].model_version, 0) + 1
            sales = set()
            for row in rows:
                x = ledger[row.component_id, row.warehouse_id]
                units = row.demand_qty - x["demand"]
                if units:
                    if not 1 <= units <= 3 or row.warehouse_id in sales:
                        raise SystemExit(f"Unexpected demand at {row.warehouse_id} on {day}")
                    sales.add(row.warehouse_id)
                if (
                    row.opening != x["opening"]
                    or row.on_order != x["on_order"]
                    or row.on_hand != max(0, row.opening + x["received"] + x.get("transfer_net", 0) - x["consumed"] - units)
                    or row.score is None
                    or not 0 <= row.score <= 100
                    or not row.model_version
                ):
                    raise SystemExit(f"Balance or scoring mismatch for {row.component_id} at {row.warehouse_id} on {day}")
                checked += 1
            if sales != {r.warehouse_id for r in rows}:
                raise SystemExit(f"Incomplete warehouse coverage on {day}")
        summary = c.scalar(text("SELECT facts FROM serving.llm_summaries ORDER BY summary_id DESC LIMIT 1"))
    fresh = refresh_briefing(engine, save=False)
    if not fresh or summary != fresh["facts"]:
        raise SystemExit("Wait for the automatic briefing to match the final state")
    print(
        json.dumps(
            dict(
                first=str(first),
                last=str(last),
                days=days,
                checked=checked,
                models=model_days,
                elapsed_seconds=(events[-1].processed_at - events[0].processed_at).total_seconds(),
                summary_matches=True,
            )
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=date.fromisoformat)
    verify(parser.parse_args().first)
