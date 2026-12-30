import pytest

pytestmark = pytest.mark.usefixtures("db_ready")


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient

    from supplypulse.api.main import app
    return TestClient(app)


@pytest.fixture(scope="module")
def sd():
    from supplypulse.risk.scenarios import ScenarioData
    return ScenarioData()


def test_delay_never_reduces_risk(sd):
    from supplypulse.risk.scenarios import Params, run_scenario
    r = run_scenario(Params(scope="supplier", supplier_id=sd.orders.supplier_id.iloc[0], delay_days=14, n_sims=300), sd)
    for s in r["stockpoints"]:
        assert s["after_p_stockout_30d"] >= s["before_p_stockout_30d"] - 0.05
        assert s["after_units_short"] >= s["before_units_short"] - 1e-6


def test_bridging_order_helps(sd):
    from supplypulse.risk.scenarios import Params, run_scenario
    sid = sd.orders.supplier_id.iloc[0]
    bad = run_scenario(Params(scope="supplier", supplier_id=sid, delay_days=14, n_sims=300), sd)["summary"]["extra_units_short"]
    fix = run_scenario(Params(scope="supplier", supplier_id=sid, delay_days=14, bridge_days=14, bridge_lead_days=8, n_sims=300), sd)["summary"]["extra_units_short"]
    assert fix <= bad


def test_monte_carlo_is_reproducible_and_a_probability(sd):
    from supplypulse.risk.scenarios import Params, simulate_mc
    cid, wid = sd.inv.index[0]
    a = simulate_mc(sd, cid, wid, Params(scope="component", component_id=cid, n_sims=400))
    b = simulate_mc(sd, cid, wid, Params(scope="component", component_id=cid, n_sims=400))
    assert a == b and 0 <= a["p_stockout_30d"] <= 1 and a["p_stockout_14d"] <= a["p_stockout_30d"]


def test_api_read_endpoints(client):
    sid = client.get("/v1/suppliers?limit=1").json()["suppliers"][0]["supplier_id"]
    for path in ["/health", "/v1/overview", f"/v1/suppliers/{sid}", f"/v1/leadtime/{sid}", "/v1/components?limit=3", "/v1/alerts?limit=3",
                 "/v1/graph/dependencies", f"/v1/graph/blast-radius/{sid}", "/v1/dq/status", "/v1/models", "/v1/validation", "/v1/orders/analytics"]:
        assert client.get(path).status_code == 200, path
    assert client.get("/v1/suppliers/NOPE").status_code == 404
    # Duplicate unversioned API root routes must be removed (only /health and /version remain at root)
    assert client.get("/overview").status_code == 404


def test_every_open_alert_has_evidence_and_an_action(client):
    for a in client.get("/v1/alerts?status=open&limit=5").json()["alerts"]:
        e = client.get(f"/v1/alerts/{a['alert_id']}/evidence").json()
        assert a["recommended_action"] and e["summary"] and len(e["events"]) >= 2


def test_human_in_the_loop_requires_confirmation(client):
    alerts = client.get("/v1/alerts?status=open&limit=1000").json()["alerts"]
    body = {"user": "tester", "confirm": True, "decision": "approve"}
    def has_recommendation(alert):
        return any(o.get("is_recommended") and o.get("estimated_cost") is not None
                   and o.get("feasibility") != "unavailable" for o in alert["prescriptive_action_options"] or [])
    unpriced = next((a for a in alerts if not has_recommendation(a)), None)
    if unpriced:
        assert client.post(f"/v1/alerts/{unpriced['alert_id']}/approve-action", json=body).status_code == 422
    alert = next(a for a in alerts if has_recommendation(a))
    aid = alert["alert_id"]
    evidence = client.get(f"/v1/alerts/{aid}/evidence", params={"include_current": True})
    assert evidence.status_code == 200
    alert = evidence.json()["alert"]
    if alert.get("estimate_id"):
        body["estimate_id"] = alert["estimate_id"]
    selected = next(o for o in alert["prescriptive_action_options"] if o.get("is_recommended")
                    and o.get("estimated_cost") is not None and o.get("feasibility") != "unavailable")
    assert client.post(f"/v1/alerts/{aid}/acknowledge", json={"user": "tester", "confirm": False}).status_code == 400
    response = client.post(f"/v1/alerts/{aid}/approve-action", json=body)
    if (selected.get("quote_id") or "").startswith("SIMQ-") and selected["action_type"] in {
        "switch_backup_supplier", "transfer_buffer_stock"
    }:
        assert response.status_code == 409
        assert "planner proposal" in response.json()["detail"]
    else:
        assert response.status_code == 200, response.text
        assert response.json()["executed_by_system"] is False


def test_simulate_input_validation(client):
    assert client.post("/v1/simulate", json={"scope": "supplier"}).status_code == 422
    assert client.post("/v1/simulate", json={"scope": "supplier", "supplier_id": "S001", "delay_days": 500}).status_code == 422
