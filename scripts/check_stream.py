"""Opt-in smoke check that changes the dedicated synthetic stream database.

Run once on a fresh expanded snapshot, with the normal producer paused.
"""

import time

from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.streaming.control import enabled
from supplypulse.streaming.events import generate
from supplypulse.streaming.transport import publish
from supplypulse.streaming.worker import connect


def main():
    if not enabled():
        raise SystemExit("Requires the streaming demo overlay")
    engine = get_engine()
    _, producer = connect()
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
