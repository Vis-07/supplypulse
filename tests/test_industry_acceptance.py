"""Industry-brief acceptance checks that run without PostgreSQL or trained models."""
import pandas as pd
import pytest
from fastapi import HTTPException

from supplypulse.risk.scenarios import Params, ScenarioData, run_scenario, simulate_deterministic, simulate_mc
from supplypulse.risk.scoring import level_of, stockpoint_rule_score, stockpoint_score


def scenario_fixture():
    inv = pd.DataFrame([{"component_id": "C1", "warehouse_id": "W1", "on_hand": 20.,
                         "avg_daily_usage": 10., "unit_cost": 100.}]).set_index(
                             ["component_id", "warehouse_id"])
    sd = ScenarioData.__new__(ScenarioData)
    sd.inv = inv
    sd.asof = pd.Timestamp("2026-01-01")
    sd.fc, sd.hist = {}, {}
    sd.delay14 = pd.Series(dtype=float)
    sd.orders = pd.DataFrame([{"component_id": "C1", "warehouse_id": "W1", "supplier_id": "S1",
                               "outstanding_qty": 500., "overdue": 0., "promised_date": pd.Timestamp("2026-01-03")}])
    return sd


@pytest.mark.parametrize("changes", [{}, {"delay_days": 40}, {"buffer_days": 2},
                                     {"delay_days": 40, "bridge_days": 5, "bridge_lead_days": 3,
                                      "buffer_days": 2, "demand_change_pct": 20}])
def test_twin_reconciles_every_day_and_summary(changes):
    sd = scenario_fixture()
    sd.inv["criticality"] = "B"
    sd.transfers = {("C1", "W1"): [(1, 12)]}
    params = Params(scope="component", component_id="C1", warehouse_id="W1", n_sims=200, **changes)
    result = run_scenario(params, sd, include_comparison=True)
    assert "inventory_twin" not in run_scenario(params, sd)
    for state, days in result["inventory_twin"]["states"].items():
        assert len(days) == 30
        assert days[0]["date"] == "2026-01-02" and days[-1]["date"] == "2026-01-31"
        assert days[0]["receipts"] == 12
        opening = 20 + (10 * params.buffer_days if state == "mitigation" else 0)
        total, risk = 0, 0
        for point in days:
            assert point["opening"] == pytest.approx(opening)
            assert point["demand"] == pytest.approx(point["fulfilled"] + point["shortage"])
            opening += point["receipts"] - point["fulfilled"]
            total += point["shortage"]
            assert point["closing"] == pytest.approx(opening)
            assert point["cumulative_shortage"] == pytest.approx(total)
            assert 0 <= point["closing_p10"] <= point["closing_p90"]
            assert risk <= point["stockout_by_day"] <= 1
            risk = point["stockout_by_day"]
        summary = result["comparison"][state]
        assert total == pytest.approx(summary["expected_units_short_30d"], abs=0.00051)
        assert round(risk, 3) == summary["max_p_stockout_30d"]
    if params.bridge_days:
        assert result["inventory_twin"]["states"]["mitigation"][2]["receipts"] == 50


def test_brief_component_risk_escalates_with_falling_stock_and_supplier_delays():
    # Same model probability isolates the effect of observable business signals.
    states = pd.DataFrame([
        dict(inv_vs_safety=1.0, cover_after_inbound=14., lead_time_planned=20.,
             max_overdue=0., sm_lt_pct_change=10., sm_late_pct_30d=10.),
        dict(inv_vs_safety=0.4, cover_after_inbound=4., lead_time_planned=28.,
             max_overdue=10., sm_lt_pct_change=50., sm_late_pct_30d=60.),
    ])
    scores = stockpoint_score([0.2, 0.2], stockpoint_rule_score(states))
    assert list(level_of(scores)) == ["medium", "high"]
    assert scores.iloc[1] > scores.iloc[0]


@pytest.mark.parametrize("simulate", [simulate_deterministic, simulate_mc])
def test_late_bridge_cannot_improve_current_horizon(simulate):
    sd = scenario_fixture()
    baseline = simulate(sd, "C1", "W1", Params(supplier_id="S1", delay_days=60, n_sims=100))
    late = simulate(sd, "C1", "W1", Params(supplier_id="S1", delay_days=60, n_sims=100,
                                           bridge_days=20, bridge_lead_days=60))
    assert late == baseline
    timely = simulate(sd, "C1", "W1", Params(supplier_id="S1", delay_days=60, n_sims=100,
                                             bridge_days=20, bridge_lead_days=2))
    key = "units_short" if simulate is simulate_deterministic else "expected_units_short"
    assert timely[key] < baseline[key]


def test_supplier_delay_increases_shortage_and_mc_is_reproducible():
    sd = scenario_fixture()
    baseline = simulate_deterministic(sd, "C1", "W1", Params(supplier_id="S1"))
    delayed = simulate_deterministic(sd, "C1", "W1", Params(supplier_id="S1", delay_days=14))
    assert delayed["units_short"] > baseline["units_short"]
    p = Params(supplier_id="S1", delay_days=14, n_sims=200)
    result = simulate_mc(sd, "C1", "W1", p)
    assert result == simulate_mc(sd, "C1", "W1", p)
    assert 0 <= result["p_stockout_14d"] <= result["p_stockout_30d"] <= 1
    assert "day 30-45" in result["first_stockout_histogram"]
    assert sum(result["first_stockout_histogram"].values()) <= 200


def test_same_stockpoint_three_state_comparison_has_one_horizon():
    sd = scenario_fixture()
    sd.inv["criticality"] = "B"
    def compare(bridge, arrival):
        params = Params(scope="component", component_id="C1", warehouse_id="W1", delay_days=40,
                        bridge_days=bridge, bridge_lead_days=arrival, n_sims=100)
        return run_scenario(params, sd, include_comparison=True)
    baseline = compare(0, 10)
    assert baseline["as_of_date"] == "2026-01-01"
    assert baseline["comparison"]["disruption"] == baseline["comparison"]["mitigation"]
    timely = compare(25, 2)["comparison"]
    late = compare(25, 31)["comparison"]
    assert late["disruption"] == late["mitigation"]
    assert timely["baseline"] == late["baseline"] == baseline["comparison"]["baseline"]
    for measure in ("expected_units_short_30d", "shortage_value_inr_30d"):
        assert timely["baseline"][measure] < timely["disruption"][measure]
        assert timely["mitigation"][measure] < timely["disruption"][measure]
    assert timely["mitigation"]["shortage_value_inr_30d"] == pytest.approx(
        timely["mitigation"]["expected_units_short_30d"] * 100)


def test_scenario_reports_missing_supply_once_for_selected_stockpoints(monkeypatch):
    from fastapi.testclient import TestClient

    from supplypulse.api import main

    sd = scenario_fixture()
    sd.inv["criticality"] = "B"
    sd.sup = pd.DataFrame({"supplier_id": ["S2"], "backup_supplier_id": [None]}).set_index("supplier_id")
    other = sd.inv.reset_index().assign(warehouse_id="W2").set_index(["component_id", "warehouse_id"])
    sd.inv = pd.concat([sd.inv, other])
    # S2 has outstanding supply but no usable schedule. The modeled stockpoint
    # also relies on S1. W2 is outside this simulation.
    sd.orders = pd.concat([sd.orders, pd.DataFrame([
        {"component_id": "C1", "warehouse_id": "W1", "supplier_id": "S2", "promised_date": pd.NaT, "outstanding_qty": 35},
        {"component_id": "C1", "warehouse_id": "W1", "supplier_id": "S2", "promised_date": pd.NaT, "outstanding_qty": None},
        {"component_id": "C1", "warehouse_id": "W2", "supplier_id": "S3", "promised_date": pd.NaT, "outstanding_qty": 999},
    ])], ignore_index=True)
    monkeypatch.setattr(main, "scenario_data", lambda: sd)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user,
                        lambda: main.UserContext(user="test-planner", role="planner"))
    client = TestClient(main.app)
    request = {"scope": "supplier", "supplier_id": "S2", "delay_days": 10, "include_comparison": True, "n_sims": 100}
    response = client.post("/v1/simulate", json=request)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["summary"]["stockpoints_simulated"] == 1
    assert result["receipt_coverage"] == {"scheduled_records": 1, "omitted_records": 2,
                                           "known_omitted_units": 35, "unknown_quantity_records": 1}
    assert result["comparison"]["baseline"] == result["comparison"]["disruption"]
    assert result["comparison"]["baseline"] == result["comparison"]["mitigation"]
    usable_only = sd.orders.iloc[:1].copy()
    sd.orders = usable_only
    scheduled = client.post("/v1/simulate", json={**request, "scope": "component", "component_id": "C1",
                                                  "warehouse_id": "W1", "supplier_id": None}).json()
    assert scheduled["comparison"]["baseline"] == result["comparison"]["baseline"]
    assert scheduled["receipt_coverage"]["omitted_records"] == 0
    empty = client.post("/v1/simulate", json=request).json()
    assert empty["summary"]["stockpoints_simulated"] == 0
    assert empty["receipt_coverage"] == dict.fromkeys(result["receipt_coverage"], 0)


@pytest.mark.parametrize("cost,expected", [(None, None), (0, 200), (200, 0), (201.25, -1.25)])
def test_response_margin_uses_disruption_and_distinguishes_missing_spend(cost, expected):
    from supplypulse.risk.scenarios import response_economics
    states = {k: dict(shortage_value_inr_30d=v, expected_units_short_30d=v / 100)
              for k, v in (("baseline", 50), ("disruption", 350), ("mitigation", 150))}
    result = response_economics(states, cost)
    assert result["expected_units_avoided"] == 2
    assert result["shortage_value_avoided_inr"] == 200
    assert result["modeled_margin_inr"] == expected
    states["mitigation"] = states["disruption"]
    assert response_economics(states, 20)["modeled_margin_inr"] == -20


def test_response_cost_through_dashboard_and_api(monkeypatch):
    from fastapi.testclient import TestClient

    from supplypulse.api import main
    from supplypulse.dashboard import app as dashboard

    sd = scenario_fixture()
    sd.inv["criticality"] = "B"
    sd.offers = []
    monkeypatch.setattr(main, "scenario_data", lambda point: sd)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user,
                        lambda: main.UserContext(user="test-planner", role="planner"))
    client = TestClient(main.app)
    inputs = dict(scope="component", component_id="C1", warehouse_id="W1", delay_days=40, bridge_days=5)
    assert client.post("/v1/simulate", json=dict(inputs, response_cost_inr=-1)).status_code == 422
    assert client.post("/v1/simulate", json=dict(inputs, budget_inr=-1)).status_code == 422
    assert client.post("/v1/simulate", json=dict(inputs, budget_inr=0, warehouse_id=None)).status_code == 422

    def post(path, method, json):
        assert method == "post" and json["response_cost_inr"] == 125.25
        response = client.post(path, json=json)
        assert response.status_code == 200, response.text
        data = response.json()
        econ = data["response_economics"]
        assert data["offer_comparison"]["budget_inr"] == 100
        assert len(data["inventory_twin"]["states"]["mitigation"]) == 30
        assert data["offer_comparison"]["expected_units_short"] == data["comparison"]["disruption"]["expected_units_short_30d"]
        assert econ["shortage_value_avoided_inr"] > 0
        assert econ["modeled_margin_inr"] == pytest.approx(econ["shortage_value_avoided_inr"] - 125.25)
        return data

    monkeypatch.setattr(dashboard, "api", post)
    result = dashboard.run_interactive_simulation(1, "component", None, None, None, "C1", 40, 0, 0,
                                                  0, 5, 2, 0, "W1", 125.25, 100)
    assert "₹125.25" in str(result) and "Modeled reduction exceeds spending" in str(result)
    assert "Quote budget ₹100.00" in str(result)
    assert "Inventory twin · C1 at W1" in str(result)


def test_demo_loopback_page_uses_configured_origin_without_relaxing_post_checks(monkeypatch):
    from supplypulse.dashboard.app import app

    monkeypatch.setenv("ENVIRONMENT", "demo")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:8050")
    client = app.server.test_client()
    alias = "http://127.0.0.1:8050"
    path = "/app/scenarios?component_id=C1&warehouse_id=W1"
    response = client.get(path, base_url=alias, headers={"Accept": "text/html"})
    assert response.status_code == 302
    assert response.location == "http://localhost:8050" + path
    assert client.post("/_dash-update-component", base_url=alias, headers={"Origin": alias}).status_code == 403
    monkeypatch.setenv("ENVIRONMENT", "production")
    assert client.get(path, base_url=alias, headers={"Accept": "text/html"}).status_code != 302


def test_readiness_requires_both_pipeline_outputs(monkeypatch):
    from supplypulse.api import main
    for suppliers, stockpoints in [(False, False), (True, False), (False, True)]:
        monkeypatch.setattr(main, "q", lambda *_, suppliers=suppliers, stockpoints=stockpoints, **__: pd.DataFrame([
            {"suppliers": suppliers, "stockpoints": stockpoints}]))
        with pytest.raises(HTTPException) as exc:
            main.readiness()
        assert exc.value.status_code == 503
    monkeypatch.setattr(main, "q", lambda *_, **__: pd.DataFrame([
        {"suppliers": True, "stockpoints": True}]))
    assert main.readiness()["status"] == "ready"


def test_database_errors_do_not_disclose_connection_details(monkeypatch):
    from supplypulse.api import main
    def fail(*args, **kwargs):
        raise RuntimeError("postgresql://private-user:private-password@internal-host/db")
    monkeypatch.setattr(main.pd, "read_sql", fail)
    for call, code in [(lambda: main.q("SELECT 1"), 500), (main.health, 503), (main.readiness, 503)]:
        with pytest.raises(HTTPException) as exc:
            call()
        assert exc.value.status_code == code
        assert "private" not in exc.value.detail
        assert "internal-host" not in exc.value.detail
    assert main.liveness()["status"] == "ok"
