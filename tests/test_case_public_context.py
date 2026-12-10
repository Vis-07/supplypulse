"""The packaged PortWatch row reaches a case only through a known shipment route."""
import json
import uuid
from datetime import date, datetime, time

from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.risk.case_public_context import SNAPSHOT, load_public_context, public_context_evidence


def test_portwatch_case_uses_available_dated_route_and_preserves_source(db_ready):
    observation = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert observation["original_publication_at"] is None
    assert observation["source_export_modified_utc"].startswith("2026-10-31")
    assert observation["pct_vs_baseline"] == round(100 * ((289 / 7) / (3742 / 90) - 1), 1)
    params = {"sid": f"test-port-context-{uuid.uuid4().hex}"}
    with get_engine().connect() as conn:  # All test writes roll back together.
        load_public_context(conn)
        load_public_context(conn)
        conn.execute(text("""INSERT INTO dwh.fact_shipments
            (shipment_id,mode,origin_port,destination_port,route_chokepoints,ship_date)
            VALUES (:sid,'sea','Shanghai','Rotterdam',ARRAY['Suez Canal'],'2026-10-25')"""), params)
        day = date(2026, 10, 31)
        assert public_context_evidence(conn, params["sid"], date(2026, 10, 30)) == []
        assert public_context_evidence(conn, params["sid"], datetime(2026, 10, 31, 20)) == []
        event, = public_context_evidence(conn, params["sid"], day)
        assert event["event_time"] == datetime.combine(day, time.max)
        assert event["value"] == 46 and event["contribution"] == 0.0
        assert event["source"] == observation["source_url"]
        assert "2026-10-25" in event["description"] and "Shanghai to Rotterdam" in event["description"]
        conn.execute(text("UPDATE dwh.fact_shipments SET route_chokepoints=ARRAY['Panama Canal'] WHERE shipment_id=:sid"), params)
        assert public_context_evidence(conn, params["sid"], day) == []
        conn.execute(text("""UPDATE dwh.fact_shipments SET route_chokepoints=ARRAY['Suez Canal'],
                          ship_date='2026-11-01' WHERE shipment_id=:sid"""), params)
        assert public_context_evidence(conn, params["sid"], day) == []
