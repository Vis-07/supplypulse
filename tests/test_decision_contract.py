"""The HTTP evidence response is the input to the dashboard's decision table."""
import json

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from supplypulse.api import main
from supplypulse.dashboard.decision_view import compare_actions, drivers_figure


@pytest.mark.parametrize("kind", ["component", "supplier"])
def test_historical_options_reach_planner_table(monkeypatch, kind):
    # Historical options came from the old estimator. Keep its persisted shape
    # and negative-benefit example independent of the current generator.
    actions = [
        dict(action_type="air_expedite", title="Air expedite", description="Historical quote",
             estimated_cost=1200, estimated_saving=858, net_savings=-342, roi_pct=-28.5, p_after=.071,
             is_recommended=True),
        dict(action_type="accept_risk", title="Accept risk", description="Monitor daily",
             estimated_cost=0, estimated_saving=0, net_savings=-1000, roi_pct=0, p_after=.5,
             is_recommended=False),
    ]
    snapshot = {"alert_id": 4, "entity_id": "C1" if kind == "component" else "S1", "entity_type": kind,
                "prescriptive_action_options": json.dumps(actions) if kind == "component" else None}
    driver = {"signal_type": "model_driver", "description": "Model driver: Stock coverage = 4.00",
              "value": 4., "contribution": .36, "raw_shap": None, "explanation_scale": None}
    def query(sql, **kwargs):
        return pd.DataFrame([driver]) if "alert_evidence" in sql else pd.DataFrame([snapshot])
    monkeypatch.setattr(main, "q", query)
    monkeypatch.setattr("supplypulse.risk.evidence.generate_counterfactual_explanation", lambda *_: None)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user,
                        lambda: main.UserContext(user="test planner", role="planner"))
    response = TestClient(main.app).get("/v1/alerts/4/evidence")
    assert response.status_code == 200, response.text
    evidence = response.json()
    assert evidence["drivers"][0]["raw_shap"] is None
    assert drivers_figure(evidence).layout.title.text == "Relative evidence weight"
    alert = evidence["alert"]
    rendered = str(compare_actions(alert, can_approve=True))
    if kind == "component":
        assert len(alert["prescriptive_action_options"]) == len(actions)
        for option in actions:
            assert option["title"] in rendered
        assert next(o for o in alert["prescriptive_action_options"] if o["is_recommended"])["action_type"] == "accept_risk"
        assert "-₹342" in rendered and "-28.5%" in rendered and "7.1%" in rendered
    else:
        assert alert["prescriptive_action_options"] == []
        assert alert["options_unavailable_reason"] in rendered


def test_signed_shap_is_never_displayed_as_a_normalized_weight():
    driver = {"text": "Model driver: Cover = 4", "raw_shap": -1.37, "feature_value": 4,
              "explanation_scale": "raw_margin_log_odds", "evidence_weight": .36}
    figure = drivers_figure({"drivers": [driver]})
    assert figure.data[0].x[0] == -1.37
    assert "log-odds" in figure.layout.xaxis.title.text


def test_dated_actions_show_real_movement_and_exclude_unpriced_choices():
    from supplypulse.dashboard.decision_view import alert_header

    option = dict(action_type="air_expedite", title="Air freight", description="Quoted air capacity",
                  feasibility="conditional", estimation_method="dated_shortage_exposure_v3",
                  quantity=4, source_id="Carrier1", order_id="PO123", shipment_id="SH123", quote_id="Q1",
                  original_eta="2026-11-10", revised_eta="2026-11-01", estimated_cost=20, estimated_saving=45,
                  net_savings=25, roi_pct=125, p_after=.35, is_recommended=True)
    missing = {**option, "action_type": "transfer_buffer_stock", "title": "Transfer", "feasibility": "unavailable",
               "quantity": 0, "estimated_cost": None, "net_savings": None, "p_after": None, "is_recommended": False}
    baseline = {**option, "action_type": "accept_risk", "title": "Monitor", "feasibility": "baseline", "is_recommended": False,
                "estimated_cost": 0, "estimated_saving": 0, "net_savings": 0, "p_after": None}
    alert = dict(alert_id=17, entity_type="component", entity_id="C1", prescriptive_action_options=[option, missing, baseline])
    view = compare_actions(alert, can_approve=True)
    choice = view.children[-1]
    assert choice.value == "air_expedite" and [o["value"] for o in choice.options] == ["air_expedite", "accept_risk"]
    assert all(t in str(view) for t in ("4 units", "2026-11-10", "2026-11-01", "₹25", "PO123", "SH123", "Q1",
                                       "feasibility pending", "Served 14d probability", "Unavailable"))
    assert "Archived 14-day stockout probability" not in str(alert_header(alert))


def test_probability_labels_distinguish_stored_options_from_served_stockpoint():
    from supplypulse.dashboard.decision_view import alert_header
    from supplypulse.dashboard.planning import stock_panel
    day = "2026-10-31"
    alert = {"entity_type": "component", "entity_id": "C246", "warehouse_id": "W01", "alert_id": 1355,
             "as_of_date": day, "prescriptive_action_options": [{"action_type": "accept_risk", "p_after": .554}]}
    archived = str(alert_header(alert))
    assert "Archived 14-day stockout probability 55.4%" in archived and day in archived
    risk = {"component_id": "C246", "as_of_date": day, "stockpoints": [
        {"warehouse_id": "W01", "p_stockout_14d": .5736842, "model_version": "snapshot-model", "scored_at": None}]}
    served = str(stock_panel(lambda _: {}, "C246", "W01", risk))
    assert "Served 14-day stockout probability" in served and "57.4%" in served
    assert day in served and "snapshot-model" in served and "timestamp unavailable" in served
    risk["stockpoints"][0]["scored_at"] = "2026-11-10T09:30:00Z"
    assert "2026-11-10T09:30:00Z" in str(stock_panel(lambda _: {}, "C246", "W01", risk))


def test_unpriced_v3_monitoring_gives_an_operational_next_step():
    from dataclasses import asdict

    from supplypulse.dashboard.decision_view import alert_header
    from supplypulse.risk.prescriptive import generate_prescriptive_actions

    options = generate_prescriptive_actions(703988.85, 53.98, 2010.86, "S2", "A", .5736842)
    alert = dict(alert_id=12, entity_type="component", entity_id="C246", warehouse_id="W01",
                 prescriptive_action_options=[asdict(o) for o in options])
    view = compare_actions(alert, can_approve=True)
    baseline_row = next(row for row in view._traverse() if row.__class__.__name__ == "Tr"
                        and "No costed intervention available" in str(row))
    assert "Confirm receipt dates and obtain quotes" in str(baseline_row)
    assert "Every option uses the same served 14-day stockout probability" in str(view)
    assert view.children[-1].options == [{"label": "Monitor stock and verify receipts", "value": "accept_risk"}]
    assert "Served 14-day stockout probability 57.4%" in str(alert_header(alert))


def test_planner_can_read_own_decisions_on_one_alert(monkeypatch):
    calls = []
    def query(sql, **params):
        calls.append((sql, params))
        return pd.DataFrame([{"user_name": "planner (planner)", "action": "acknowledge", "details": {}}])
    monkeypatch.setattr(main, "_get_alert_or_404", lambda aid: {})
    monkeypatch.setattr(main, "q", query)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user,
                        lambda: main.UserContext(user="planner", role="planner"))
    client = TestClient(main.app)
    result = client.get("/v1/alerts/1355/history")
    assert result.status_code == 200
    assert result.json()["scope"] == "my_decisions"
    sql, params = calls[-1]
    assert "WHERE alert_id=:aid" in sql and "user_name IN" in sql
    assert params == {"aid": 1355, "actor": "planner", "actor_with_role": "planner (planner)"}
    assert client.get("/v1/audit").status_code == 403


def test_scenario_page_preserves_linked_stockpoint_and_shows_three_states(monkeypatch):
    from supplypulse.dashboard import app as dashboard
    metrics = {"max_p_stockout_30d": .35, "expected_units_short_30d": 10, "shortage_value_inr_30d": 1234}
    requests = []
    def api(path, method="get", **kwargs):
        if method == "get":
            return {}
        requests.append(kwargs["json"])
        return {"summary": {"stockpoints_simulated": 1}, "params": {"n_sims": 800, "seed": 7},
                "receipt_coverage": {"scheduled_records": 5, "omitted_records": 3, "known_omitted_units": 42, "unknown_quantity_records": 2},
                "as_of_date": "2026-01-01", "comparison": dict.fromkeys(["baseline", "disruption", "mitigation"], metrics)}
    monkeypatch.setattr(dashboard, "api", api)
    page = dashboard.page_scenario({"permissions": ["scenarios.run"], "selection": {"component_id": "C246", "warehouse_id": "W01"}})
    widgets = {c.id: c for c in page._traverse() if isinstance(getattr(c, "id", None), str)}
    assert widgets["sc-scope"].value == "component" and widgets["sc-comp"].value == "C246"
    assert widgets["sc-wh"].value == "W01" and widgets["sc-bridge"].value == 0
    result = dashboard.run_interactive_simulation(1, "component", None, None, None, "C246", 7, 0, 0, 0, 7, 1, 0, "W01")
    assert requests[0]["include_comparison"] and requests[0]["warehouse_id"] == "W01"
    assert all(x in str(result) for x in ("Baseline", "Disruption", "Mitigation", "Seed 7", "₹1,234"))
    assert all(x in str(result) for x in ("Scheduled records 5", "Omitted records 3", "Known outstanding units omitted 42",
                                          "Records with unknown quantity 2"))
