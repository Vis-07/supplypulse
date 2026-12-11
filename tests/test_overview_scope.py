import pandas as pd
import pytest
from fastapi.testclient import TestClient
from flask import session
from sqlalchemy import text

from supplypulse.api import main
from supplypulse.api.overview import demo_scope, overview_metrics
from supplypulse.dashboard import app
from supplypulse.db import get_engine
from supplypulse.risk.case_public_context import load_public_context


@pytest.mark.parametrize(
    "total,scored,high,valued,exposure,expected",
    [(2, 1, 0, 0, None, (None, None)), (0, 0, 0, 0, None, (None, None)),
     (2, 2, 0, 0, None, (0, 0)), (2, 2, 1, 0, None, (1, None)),
     (2, 2, 1, 1, 500, (1, 500))],
)
def test_stockpoint_coverage_and_price_gaps(total, scored, high, valued, exposure, expected):
    inventory = dict(total=total, scored=scored, below=0, high=high, valued=valued, exposure=exposure)
    def query(sql, **params):
        if "dim_warehouse" in sql:
            return pd.DataFrame([dict(warehouse_id="W1", warehouse_name="Main")])
        if "serving.alerts" in sql:
            return pd.DataFrame(columns=["status", "new_level", "entity_type", "n"])
        if "FROM dwh.dim_supplier" in sql:
            return pd.DataFrame([dict(total=2, scored=1, average=14, high=0, directory_total=5)])
        if "FROM dwh.fact_inventory_daily i" in sql:
            return pd.DataFrame([inventory])
        return pd.DataFrame([dict(otif=None, fill=None)])

    risk = overview_metrics(query, main.rec, "2026-01-01", "W1")
    assert (risk["high_risk_stockpoints"], risk["demand_value_14d_at_high_risk_stockpoints"]) == expected
    assert risk["high_risk_suppliers"] is None and risk["suppliers_total"] == 2


def test_overview_scopes_failures_and_saved_queue(monkeypatch):
    available = True
    paths = []
    def api(path):
        paths.append(path)
        if path.startswith("/v1/overview"):
            return {"as_of_date": "2026-01-03", "warehouses": [{"warehouse_id": "W1", "warehouse_name": "Main"}]}
        if path.startswith("/v1/alerts"):
            return {"alerts": [{"alert_id": 43, "entity_id": "C17", "entity_type": "component", "entity_name": "Pressure seal",
                                "warehouse_id": "W1", "new_level": "high", "score": 70.7, "expected_loss": 900,
                                "as_of_date": "2026-01-01", "tti_days": 1.9,
                                "current": {"score": 78, "level": "critical", "cover": 0, "expected_loss": 123}}],
                    "age_reference": "2026-01-03", "current_as_of": "2026-01-03"} if available else {"_error": "offline"}
        return {}

    monkeypatch.setattr(app, "api", api)
    profile = {"user": "test_planner", "permissions": [], "selection": {"warehouse_id": "W1", "refresh": "1"}}
    with app.app.server.test_request_context():
        session["api_token"] = "test-session"
        view = str(app.page_overview(profile))
        assert "Pressure seal" in view and "Investigate" in view
        assert "/v1/overview?warehouse_id=W1&refresh=true" in paths
        assert "/v1/alerts?status=open&limit=5&warehouse_id=W1&current_as_of=2026-01-03" in paths
        assert all(value in view for value in ("70.7", "78.0", "Critical", "0.0 days", "₹123", "2026-01-01"))
        assert "1.9 days" not in view and "₹900" not in view
        available = False
        view = str(app.page_overview(profile))
        assert "Last successful queue loaded" in view and "Pressure seal" in view and "No open alerts" not in view
        assert "78.0" in view and "0.0 days" in view
        for other in ({**profile, "selection": {}}, {**profile, "user": "other"}):
            view = str(app.page_overview(other))
            assert "Alert queue unavailable" in view and "Pressure seal" not in view


def test_frozen_scope_requires_restore_provenance_and_keeps_runtime_failures(monkeypatch):
    from hashlib import sha256
    from pathlib import Path

    snapshot = "2026-10-31"
    assert demo_scope(lambda *a, **kw: pd.DataFrame(), snapshot) is None
    def lookup(sql, day, checksum):
        fixture = Path(__file__).resolve().parents[1] / "data" / "sample" / "jury_2026-10-31.json.gz"
        assert checksum == sha256(fixture.read_bytes()).hexdigest() and day == snapshot
        return pd.DataFrame([{"components": 6, "excluded_feeds": ["Weather"]}])
    metadata = demo_scope(lookup, snapshot)
    def api(path):
        if path.startswith("/v1/overview"):
            return {"as_of_date": snapshot, "demo_scope": metadata, "suppliers_scored": 7, "suppliers_total": 60,
                    "high_risk_suppliers_among_scored": 1, "high_risk_suppliers": None}
        if path == "/v1/dq/status":
            return {"freshness": [{"source": "Weather", "status": "MISSING"},
                                  {"source": "PortWatch ports", "status": "FAILED"}], "checks": []}
        return {}
    monkeypatch.setattr(app, "api", api)
    result = str(app.page_overview({"permissions": []}))
    assert "Frozen synthetic demonstration · 31 Oct 2026 · 6 selected components" in result
    assert "1 flagged" in result and "7 of 60 linked suppliers scored · 53 awaiting assessment" in result
    assert "Excluded from the frozen fixture · Weather" in result and "Source checks failed for PortWatch ports" in result
    assert "Critical data-quality checks passed" not in result


@pytest.mark.parametrize("total,scored,high,expected", [
    (8, 8, 2, "53 directory entries without links"),
    (3, 2, 0, "0 flagged"),
    (3, 0, None, "3 awaiting assessment"),
    (0, 0, None, "No suppliers"),
])
def test_supplier_card_scope(monkeypatch, total, scored, high, expected):
    data = dict(suppliers_total=total, suppliers_scored=scored, supplier_directory_total=61,
                high_risk_suppliers=high if total == scored else None,
                high_risk_suppliers_among_scored=high)
    monkeypatch.setattr(app, "api", lambda path: data if path.startswith("/v1/overview") else {})
    page = app.page_overview({"permissions": []})
    card = next(node for node in page._traverse() if getattr(node, "className", "") == "ov-metric"
                and node.children[0].children == "Suppliers needing review")
    _, value, detail = (node.children for node in card.children)
    assert expected in (value, detail) or expected in detail
    if scored == 8:
        assert "8 of 8 linked suppliers scored" in detail and value == "2"


def test_warehouse_totals_match_filtered_alerts_and_inventory(db_ready):
    client = TestClient(main.app)
    portfolio = client.get("/v1/overview?refresh=true").json()
    locations = portfolio["warehouses"]
    assert locations
    total_inventory = 0
    with get_engine().connect() as conn:
        day = portfolio["as_of_date"]
        links = conn.execute(text("""
            SELECT DISTINCT warehouse_id, supplier_id
            FROM dwh.fact_inventory_daily JOIN dwh.supplier_components USING(component_id)
            WHERE date=:day
            UNION ALL SELECT warehouse_id, supplier_id FROM dwh.fact_orders WHERE po_date<=:day
        """), {"day": day}).all()
        levels = dict(conn.execute(text("""
            SELECT supplier_id,level FROM serving.risk_scores_supplier WHERE as_of_date=:day
        """), {"day": day}).all())
        assert portfolio["supplier_directory_total"] == conn.scalar(text("SELECT count(*) FROM dwh.dim_supplier"))

    def check_suppliers(result, wid=None):
        ids = {sid for location, sid in links if wid is None or location == wid}
        scored = {sid for sid in ids if levels.get(sid)}
        high = sum(levels[sid] in ("high", "critical") for sid in scored)
        assert result["suppliers_total"] == len(ids)
        assert result["suppliers_scored"] == len(scored)
        assert result["high_risk_suppliers"] == (high if ids and ids == scored else None)
        assert result["high_risk_suppliers_among_scored"] == (high if scored else None)

    check_suppliers(portfolio)
    for warehouse in locations:
        wid = warehouse["warehouse_id"]
        scoped = client.get("/v1/overview", params={"warehouse_id": wid}).json()
        alerts = client.get("/v1/alerts", params={"status": "open", "warehouse_id": wid, "limit": 2}).json()
        assert scoped["warehouse_id"] == wid
        check_suppliers(scoped, wid)
        assert scoped["open_alerts"] == alerts["total"]
        assert scoped["stockpoints_scored"] <= scoped["stockpoints_total"]
        assert all(a["warehouse_id"] == wid for a in alerts["alerts"])
        total_inventory += scoped["stockpoints_total"]
    assert total_inventory == portfolio["stockpoints_total"]
    assert client.get("/v1/overview?warehouse_id=missing-location").status_code == 404


def test_supplier_alert_cover_uses_issue_day_inventory(db_ready):
    client = TestClient(main.app)
    response = client.get("/v1/alerts", params={"entity_type": "supplier", "limit": 1000})
    assert response.status_code == 200
    with get_engine().connect() as conn:
        for alert in response.json()["alerts"]:
            rows = conn.execute(text("""
                SELECT component_id,warehouse_id,on_hand,avg_daily_usage FROM dwh.fact_inventory_daily
                JOIN dwh.supplier_components USING(component_id)
                WHERE date=:day AND supplier_id=:sid AND on_hand IS NOT NULL AND avg_daily_usage>0
            """), {"day": alert["as_of_date"][:10], "sid": alert["entity_id"]})
            expected = min(((r.on_hand / r.avg_daily_usage, r.component_id, r.warehouse_id) for r in rows),
                           default=None)
            cover = alert["supplier_stock_cover"]
            if expected is None:
                assert cover is None
            else:
                assert (cover["component_id"], cover["warehouse_id"]) == expected[1:]
                assert cover["days"] == pytest.approx(expected[0])


def test_frozen_scope_reflects_added_inventory_and_public_feed(db_ready):
    from hashlib import sha256
    from pathlib import Path
    from uuid import uuid4

    day = "2026-10-31"
    snapshot = Path(__file__).resolve().parents[1] / "data/sample/jury_2026-10-31.json.gz"
    with get_engine().connect() as conn:
        def query(sql, **params):
            return pd.read_sql(text(sql), conn, params=params)

        conn.execute(text("""INSERT INTO dwh.erp_ingestion_registry
            (file_name,file_checksum,entity_type,source_system,batch_id,row_count,valid_count,rejected_count,status)
            VALUES (:file,:checksum,'demo_snapshot','synthetic_demo_restore',:day,0,0,0,'SUCCESS')
            ON CONFLICT (file_checksum) DO NOTHING"""),
            {"file": snapshot.name, "checksum": sha256(snapshot.read_bytes()).hexdigest(), "day": day})
        before = demo_scope(query, day)
        params = {"component": str(uuid4()), "day": day}
        conn.execute(text("INSERT INTO dwh.dim_component (component_id,component_name) VALUES (:component,'Test valve')"), params)
        conn.execute(text("""INSERT INTO dwh.fact_inventory_daily
            (date,warehouse_id,component_id,on_hand,safety_stock,avg_daily_usage)
            SELECT :day, warehouse_id, :component, 1, 1, 1 FROM dwh.dim_warehouse LIMIT 1"""), params)
        load_public_context(conn)
        after = demo_scope(query, day)
        assert after["components"] == before["components"] + 1
        assert "PortWatch chokepoints" not in after["excluded_feeds"]
