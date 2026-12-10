"""The public observation packaged with the single-source valve case."""
import json
from datetime import date, datetime, time, timezone
from pathlib import Path

from sqlalchemy import text

SNAPSHOT = Path(__file__).resolve().parents[3] / "data/sample/industry_case_portwatch.json"


def load_map_observations(conn):
    rows = json.loads(SNAPSHOT.with_name("map_portwatch.json").read_text(encoding="utf-8"))
    conn.execute(text("""INSERT INTO dwh.dim_port_chokepoint (port_or_chokepoint_id,name,kind)
        VALUES (:port_or_chokepoint_id,:name,:kind) ON CONFLICT DO NOTHING"""), rows)
    conn.execute(text("""INSERT INTO dwh.fact_port_activity
        (record_date,available_date,port_or_chokepoint_id,transit_calls,pct_vs_baseline,source,fetched_at)
        VALUES (:record_date,:available_date,:port_or_chokepoint_id,:transit_calls,:pct_vs_baseline,:source,
                now() AT TIME ZONE 'UTC') ON CONFLICT DO NOTHING"""), rows)


def load_public_context(conn):
    """Load the public row alongside the synthetic case in the caller's transaction."""
    row = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    conn.execute(text("""INSERT INTO dwh.dim_port_chokepoint (port_or_chokepoint_id,name,kind)
        VALUES (:port_or_chokepoint_id,:name,'chokepoint') ON CONFLICT DO NOTHING"""), row)
    conn.execute(text("""INSERT INTO dwh.fact_port_activity
        (record_date,available_date,port_or_chokepoint_id,transit_calls,pct_vs_baseline,source,fetched_at)
        VALUES (:record_date,:available_date,:port_or_chokepoint_id,:transit_calls,:pct_vs_baseline,:source,
                now() AT TIME ZONE 'UTC') ON CONFLICT DO NOTHING"""), row)


def public_context_evidence(conn, shipment_id, as_of):
    """Join the dispatched vessel route to the frozen public record at close of business (UTC)."""
    row = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    if isinstance(as_of, str):
        as_of = date.fromisoformat(as_of) if len(as_of) == 10 else datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    if isinstance(as_of, datetime):
        instant = as_of.astimezone(timezone.utc).replace(tzinfo=None) if as_of.tzinfo else as_of
    else:
        instant = datetime.combine(as_of, time.max)
    cutoff = instant.date()
    if cutoff < date.fromisoformat(row["available_date"]):
        return []
    query = text("""SELECT s.origin_port, s.destination_port, s.order_id, p.record_date, p.transit_calls,
                     greatest(p.available_date, CAST(:available_date AS date)) AS available
        FROM dwh.fact_shipments s
        JOIN dwh.dim_port_chokepoint c ON c.name=ANY(s.route_chokepoints)
        JOIN dwh.fact_port_activity p USING (port_or_chokepoint_id)
        WHERE s.shipment_id=:shipment_id AND s.mode='sea' AND s.ship_date <= :cutoff
          AND (s.source_updated_at IS NULL OR (s.source_updated_at AT TIME ZONE 'UTC')::date <= :cutoff)
          AND c.port_or_chokepoint_id=:port_or_chokepoint_id AND c.kind='chokepoint' AND c.name=:name
          AND p.record_date=:record_date AND p.available_date <= :cutoff
          AND p.source=:source AND p.transit_calls=:transit_calls""")
    match = conn.execute(query, {**row, "shipment_id": shipment_id, "cutoff": cutoff}).one_or_none()
    if match is None or instant < datetime.combine(match.available, time.max):
        return []
    description = (
        f'{row["name"]} recorded {match.transit_calls:g} vessel transits on {match.record_date}. '
        f'The replay uses this export from the close of {match.available} UTC, based on its archived modification time. '
        f'The original publication time is unknown. '
        f'The simulated route for {shipment_id} ({match.order_id}) runs from {match.origin_port} '
        f'to {match.destination_port} via {row["name"]}. This is route context with zero score contribution.'
    )
    return [dict(event_time=datetime.combine(match.available, time.max), signal_type="public_route_context", description=description,
                 value=match.transit_calls, baseline=None, change_pct=None, source=row["source_url"],
                 contribution=0.0, raw_shap=None, explanation_scale=None)]
