"""Opt-in smoke check that changes the dedicated synthetic stream database.

Run once on a fresh expanded snapshot, with the normal producer paused.
"""

import os
import time
from datetime import timedelta

from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.streaming.control import enabled, factory_mode, sales_pending
from supplypulse.streaming.events import generate, next_day
from supplypulse.streaming.transport import publish
from supplypulse.streaming.worker import connect


def check_factory(engine, producer):
    """Send the same day twice and match the ledger against every warehouse."""
    with engine.connect() as conn:
        event = next_day(conn, int(os.getenv("STREAM_SEED", "7")))
        assert conn.scalar(text("SELECT NOT running FROM serving.stream_control")), "Pause generation first"
        assert not sales_pending(conn, event.snapshot), "Wait for the previous ERP sales batch"
        assert conn.scalar(text("SELECT lag=0 FROM serving.stream_workers WHERE role='consumer'")), "Wait for zero lag"
    publish(producer, event)
    publish(producer, event)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        time.sleep(1)
        with engine.connect() as conn:
            detail = conn.scalar(
                text("""SELECT details FROM serving.processed_events e JOIN serving.stream_workers w
                    ON w.role='consumer' AND w.heartbeat>e.processed_at AND w.lag=0
                    WHERE e.event_id=:uid AND e.processing_status='processed'"""),
                {"uid": str(event.event_id)},
            )
            if not detail:
                continue
            day = event.snapshot + timedelta(days=1)
            if detail.get("sales_required") and sales_pending(conn, day):
                continue
            assert conn.scalar(text("SELECT max(date) FROM dwh.fact_inventory_daily")) == day
            rows = conn.execute(
                text("""SELECT j.component_id,j.warehouse_id,
                        CASE WHEN f.activated_on=j.date THEN 0 ELSE i.on_hand END AS opening,j.on_hand AS closing,
                        j.on_order,d.demand_qty,r.score
                    FROM dwh.fact_inventory_daily j
                    LEFT JOIN dwh.factory_routes f ON f.component_id=j.component_id AND f.destination=j.warehouse_id
                    LEFT JOIN dwh.fact_inventory_daily i ON j.component_id=i.component_id
                        AND j.warehouse_id=i.warehouse_id AND i.date=:prior
                    LEFT JOIN dwh.fact_demand_daily d ON d.component_id=j.component_id
                        AND d.warehouse_id=j.warehouse_id AND d.date=:day
                    LEFT JOIN serving.risk_scores_stockpoint r ON r.component_id=j.component_id
                        AND r.warehouse_id=j.warehouse_id AND r.as_of_date=:day
                    WHERE j.date=:day"""),
                dict(day=day, prior=event.snapshot),
            ).all()
            points = {(r["component_id"], r["warehouse_id"]): r for r in detail["rows"]}
            assert len(points) == len(rows) == detail["scores"]["stockpoints"] > 0
            sales = set()
            for row in rows:
                point = points[row.component_id, row.warehouse_id]
                assert row.opening == point["opening"] and row.on_order == point["on_order"]
                assert row.opening + point["received"] + point.get("transfer_net", 0) - point["consumed"] == point["closing"]
                extra = row.demand_qty - point["consumed"] - point["shortage"]
                if extra:
                    assert detail.get("sales_required") and 1 <= extra <= 3
                    assert row.warehouse_id not in sales
                    sales.add(row.warehouse_id)
                assert row.closing == max(0, point["closing"] - extra)
                assert row.closing >= 0 and 0 <= row.score <= 100
            if detail.get("sales_required"):
                assert sales == {row.warehouse_id for row in rows}
            print(f"Verified one advance to {day}, duplicate replay and {len(rows)} stockpoint balances and scores.")
            return
    raise RuntimeError("Timed out waiting for a completed factory day and zero consumer lag")


def main():
    if not enabled():
        raise SystemExit("Requires the streaming demo overlay")
    engine = get_engine()
    _, producer = connect()
    if factory_mode():
        return check_factory(engine, producer)
    with engine.connect() as conn:
        if conn.scalar(text("SELECT running FROM serving.stream_control")):
            raise SystemExit("Pause the simulator before testing")
        events = [generate(conn, i, 7) for i in (0, 2, 3)]
        stock = generate(conn, 1, 7, entity="CX029@W02")
        stock.payload.on_hand = 0
        stock.payload.status = "below_safety"
        events.append(stock)
        previous = conn.scalar(
            text("""SELECT count(*) FROM serving.alerts WHERE entity_id='CX029'
            AND warehouse_id='W02' AND as_of_date=:day"""),
            {"day": stock.snapshot},
        )
    for event in events:
        publish(producer, event)
    publish(producer, stock)
    deadline = time.monotonic() + 90
    ids = [e.event_id for e in events]
    while time.monotonic() < deadline:
        with engine.connect() as conn:
            rows = (
                conn.execute(
                    text("""SELECT event_id,processing_status,details FROM serving.processed_events
                WHERE event_id=ANY(:ids)"""),
                    {"ids": ids},
                )
                .mappings()
                .all()
            )
            lag = conn.scalar(
                text("""SELECT lag FROM serving.stream_workers WHERE role='consumer'
                AND heartbeat>(SELECT max(processed_at) FROM serving.processed_events)""")
            )
            if len(rows) == 4 and lag == 0:
                for row in rows:
                    assert row.processing_status in ("processed", "unchanged")
                    detail = row.details
                    print(row.event_id, detail["before"], detail["after"], detail["alerts"])
                assert (
                    conn.scalar(
                        text("""SELECT on_hand FROM dwh.fact_inventory_daily WHERE component_id='CX029'
                    AND warehouse_id='W02' AND date=:day"""),
                        {"day": stock.snapshot},
                    )
                    == 0
                )
                assert (
                    conn.scalar(
                        text("""SELECT score FROM serving.risk_scores_stockpoint WHERE component_id='CX029'
                    AND warehouse_id='W02' AND as_of_date=:day"""),
                        {"day": stock.snapshot},
                    )
                    >= 65
                )
                assert (
                    conn.scalar(
                        text("""SELECT count(*) FROM serving.alerts WHERE entity_id='CX029'
                    AND warehouse_id='W02' AND as_of_date=:day"""),
                        {"day": stock.snapshot},
                    )
                    == 1
                )
                if not previous:
                    assert len(next(r.details["alerts"] for r in rows if str(r.event_id) == str(stock.event_id))) == 1
                assert conn.scalar(
                    text("""SELECT s.status='delayed' AND s.promised_arrival=:eta AND r.score BETWEEN 0 AND 100
                    FROM dwh.fact_shipments s JOIN serving.risk_scores_shipment r USING(shipment_id)
                    WHERE shipment_id=:shipment AND r.as_of_date=:day"""),
                    dict(shipment=events[0].entity_id, eta=events[0].payload.expected_date, day=stock.snapshot),
                )
                print("Verified four records, replay, scores and a single CX029 alert.")
                return
        time.sleep(1)
    raise RuntimeError("Timed out waiting for event records and consumer catch-up")


if __name__ == "__main__":
    main()
