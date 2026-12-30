"""Planner entry points, scope labels and inbox contracts."""

from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from supplypulse.api import main
from supplypulse.dashboard import app, inbox, planning


def test_export_matches_filters_and_walks_every_page():
    calls = []
    selected = inbox.filters("open", "critical", "W1", "C17", "component")

    def api(path):
        params = parse_qs(urlsplit(path).query)
        calls.append(params)
        page = int(params["page"][0])
        return {"total": 1001, "alerts": [{"alert_id": i} for i in (range(1000) if page == 1 else [1000])]}

    assert len(inbox.export_all(api, selected)) == 1001
    assert len(calls) == 2 and all(p[k] == [v] for p in calls for k, v in selected.items())


def test_export_refuses_partial_page_or_failed_request():
    with pytest.raises(ValueError):
        inbox.export_all(lambda _: {"total": 2, "alerts": [{"alert_id": 1}]}, {})
    with pytest.raises(ValueError):
        inbox.export_all(lambda _: {"_error": "unavailable"}, {})


def test_grouped_age_uses_snapshot_even_for_single_alert():
    frame = pd.DataFrame([{"entity_id": "S17", "status": "open", "created_at": "2026-01-02", "new_level": "high"}])
    assert app._group_alerts_by_supplier(frame, "2026-02-01").max_age_days.iloc[0] == 30
    assert pd.isna(app._group_alerts_by_supplier(frame, None).max_age_days.iloc[0])


@pytest.mark.parametrize("trigger,expected_pages", [("alert-filter-kind", [1]), ("alert-server-page", [5, 1])])
def test_inbox_filter_and_invalid_page_reset_selection(monkeypatch, trigger, expected_pages):
    pages = []

    def api(path):
        query = parse_qs(urlsplit(path).query)
        assert query["entity_type"] == ["component"]
        pages.append(int(query["page"][0]))
        return {"alerts": [], "total": 0, "age_reference": "2026-02-01"}

    monkeypatch.setattr(app, "callback_context", SimpleNamespace(triggered_id=trigger))
    monkeypatch.setattr(app, "api", api)
    result = app.filter_and_refresh_alerts("ALL", "ALL", "", "", "component", 5, 0, None, None)
    assert pages == expected_pages and result[-1] == 1
    assert result[-2] == {"rows": [], "filters": {"entity_type": "component"}, "total": 0}


def test_leadtime_keeps_delivery_pct_in_original_units():
    fig = app.fig_leadtime([{"as_of_date": "2026-01-02", "delay_mean_14d": 3, "delay_mean_90d": 2, "late_pct_30d": 40}])
    assert fig.data[-1].yaxis == "y2"
    assert list(fig.data[-1].y) == [40]


def test_linked_supplier_keeps_directory_identity_with_no_current_score(monkeypatch):
    queries = []

    def query(sql, **params):
        queries.append(sql)
        if "FROM dwh.dim_supplier s" in sql:
            assert params["s"] == "S055"
            return pd.DataFrame([{"supplier_id": "S055", "supplier_name": "Cold Chain Ltd", "score": None}])
        return pd.DataFrame()

    monkeypatch.setattr(main, "q", query)
    client = TestClient(main.app)
    supplier = client.get("/v1/suppliers/S055")
    assert supplier.status_code == 200 and supplier.json()["score"] is None
    assert client.get("/v1/suppliers/S055/score").status_code == 404
    assert any("LEFT JOIN serving.risk_scores_supplier" in sql for sql in queries)

    def api(path):
        if path.startswith("/v1/suppliers?"):
            return {"suppliers": [], "total": 0}
        if path == "/v1/suppliers/S055":
            return supplier.json()
        return {}

    monkeypatch.setattr(app, "api", api)
    page = app.page_suppliers({"selection": {"supplier_id": "S055"}})
    assert page["sup-pick"].value == "S055"
    detail = str(app.supplier_detail("S055"))
    assert "Cold Chain Ltd (S055)" in detail and "No current score" in detail
    assert "/app/orders?supplier_id=S055" in detail


def test_warehouse_deep_link_never_shows_another_stockpoint():
    from dash import Dash

    dashboard = Dash(__name__)
    risk = {"component_id": "C17", "stockpoints": [{"warehouse_id": "W01"}]}
    planning.register_callbacks(dashboard, lambda _: risk)
    callback = next(c for key, c in dashboard.callback_map.items() if "stock-warehouse.options" in key)["callback"].__wrapped__
    initial = {"component_id": "C17", "warehouse_id": "W02"}
    _, options, selected = callback("C17", initial, None)
    assert selected == "W02" and any(o["value"] == selected for o in options)
    assert "C17 at W02" in str(planning.stock_panel(lambda _: {}, "C17", selected, risk))
    assert callback("C18", initial, "W02")[2] == "W01"


def test_scenario_preset_uses_the_catalog_that_supplied_the_button(monkeypatch):
    catalog = {"local_test": {"scope": "component", "component_id": "C17", "warehouse_id": "W02", "delay_days": 9}}
    monkeypatch.setattr(app, "callback_context", SimpleNamespace(triggered_id={"type": "scenario-preset", "key": "local_test"}))
    values = app.load_scenario_preset([1], catalog)
    assert (values[0], values[4], values[5], values[-2], values[-1]) == ("component", "C17", 9, "W02", None)
    for preset in main.scenario_presets()["presets"].values():
        values = preset["params"]
        if values.get("region_filter"):
            assert values["scope"] == "region"


def test_component_scenario_applies_warehouse_and_criticality_together(monkeypatch):
    from supplypulse.risk import scenarios

    stock = pd.DataFrame([("C17", "W01", "A"), ("C17", "W02", "A"), ("C22", "W02", "B")],
                         columns=["component_id", "warehouse_id", "criticality"]).set_index(["component_id", "warehouse_id"])
    context = SimpleNamespace(inv=stock)
    def simulate(params, sd, **kwargs):
        return {"points": scenarios._stockpoints(sd, params)}

    monkeypatch.setattr(main, "scenario_data", lambda: context)
    monkeypatch.setattr(scenarios, "run_scenario", simulate)
    req = main.ScenarioRequest(scope="component", warehouse_id="W02")
    user = SimpleNamespace(user="planner")
    assert main.simulate(req, user)["points"] == [["C17", "W02"], ["C22", "W02"]]
    assert not main.simulate(req.model_copy(update={"component_id": "C22", "criticality_filter": "A"}), user)["points"]


def test_forecast_discloses_all_warehouse_scope_and_baseline():
    def forecast(path):
        return {
            "forecast": [{"forecast_date": "2026-02-02", "yhat": 6, "yhat_lower": 3, "yhat_upper": 8}],
            "actual": [{"date": "2026-02-01", "demand": 5}],
            "baseline_quality": {"WAPE": 0.18},
            "model_quality": {"WAPE": 0.17},
        }

    rendered = str(planning.forecast_panel(forecast, "C01", "W01"))
    assert "across all warehouses" in rendered and "18.0%" in rendered and "17.0%" in rendered
    assert "W01 selection applies to inventory" in rendered


def test_inventory_prefers_next_future_receipt_and_discloses_overdue_eta():
    risk = {"component_id": "C01", "as_of_date": "2026-10-31", "stockpoints": [{"warehouse_id": "W01"}],
            "planned_receipts": [
                {"warehouse_id": "W01", "promised_date": "2026-10-28", "outstanding_qty": 90},
                {"warehouse_id": "W01", "promised_date": "2026-11-17", "outstanding_qty": 84},
                {"warehouse_id": "W01", "promised_date": "2026-11-17", "outstanding_qty": 10},
                {"warehouse_id": "W01", "promised_date": None, "outstanding_qty": None},
                {"warehouse_id": "W02", "promised_date": "2026-11-01", "outstanding_qty": 20},
            ]}
    view = planning.stock_panel(lambda _: {}, "C01", "W01", risk)
    schedule = view["stock-receipt-schedule"]
    assert schedule.children[1].children == "17 Nov 2026" and schedule.children[1].dateTime == "2026-11-17"
    assert schedule.children[2].children == "94 units"
    assert "90 units · revised ETA needed" in str(schedule) and "Quantity unconfirmed" in str(schedule)
    assert len(view["stock-metrics"].children.children) == 6 and "Model details" in str(view)


def test_viewer_alerts_only_request_readable_sections(monkeypatch):
    profile = {"role": "viewer", "permissions": ["dashboard.read", "evidence.read"]}
    calls = []

    def api(path):
        calls.append(path)
        return {"alert": {"alert_id": 1355, "entity_type": "component", "entity_id": "C246", "warehouse_id": "W01"}}

    monkeypatch.setattr(app, "api", api)
    monkeypatch.setattr(app, "_get_session_user", lambda: profile)
    shell = str(app.page_alerts(profile))
    detail = str(app.alert_detail(1355))
    assert "alerts-refresh-trigger" in shell and "alert-evidence" in detail
    for label in ("Decision history", "Record a decision", "Implementation tracking", "op-note",
                  "#record-decision", "#decision-history"):
        assert label not in shell + detail
    assert not any(path.endswith(("/deliveries", "/history", "/action")) for path in calls)


def test_decision_history_entry_contains_persisted_context(monkeypatch):
    def api(path):
        if path.endswith("/history"):
            return {"scope": "my_decisions", "history": [{"action": "acknowledge", "user_name": "rehearsal planner",
                    "zoned_event_time": "2026-11-30T15:00:00Z", "details": {"note": "Confirm backup capacity."}}]}
        if path.split("?")[0].endswith("/evidence"):
            return {"alert": {"alert_id": 1355, "entity_type": "component", "entity_id": "C246", "warehouse_id": "W01"}}
        return {}

    monkeypatch.setattr(app, "api", api)
    monkeypatch.setattr(app, "_get_session_user", lambda: {"permissions": []})
    history = app.alert_detail(1355)["decision-history"]
    entry = next(node for node in history._traverse() if getattr(node, "className", None) == "decision-entry")
    assert all(value in str(entry) for value in ("Alert #1355 · C246 · W01", "rehearsal planner",
                                                   "Acknowledge", "Confirm backup capacity."))
    assert any(getattr(node, "dateTime", None) == "2026-11-30T15:00:00Z" for node in entry._traverse())


def test_decision_refresh_keeps_case_after_it_leaves_open_inbox(monkeypatch):
    def api(path):
        if "?" in path:
            return {"alerts": [], "total": 0}
        assert path == "/v1/alerts/1355"
        return {"alert_id": 1355, "entity_id": "C246"}

    monkeypatch.setattr(app, "api", api)
    monkeypatch.setattr(app, "callback_context", SimpleNamespace(triggered_id="alerts-refresh-trigger"))
    result = app.filter_and_refresh_alerts("open", "ALL", "W01", "", "", 1, 1, 1355, None)
    assert result[5] == 1355 and "outside this inbox page" in result[2][0]["label"]
    assert result[3] == [] and result[6]["total"] == 0


def test_implementation_saves_only_to_displayed_case_and_refreshes(monkeypatch):
    from supplypulse.dashboard.action_panel import action_panel

    def api(path, method, json):
        assert (path, method, json["owner"], json["confirm"]) == ("/v1/alerts/1355/action", "patch", "Marie", True)
        return {"state": "assigned", "alert_id": 1355}

    panel = action_panel({"alert_id": 1355, "state": "approved", "next_states": ["assigned", "cancelled"]}, {}, True)
    assert panel["action-alert"].data == 1355 and panel["action-next-state"].value == "assigned"
    monkeypatch.setattr(app, "api", api)
    _, refreshed = app.record_action(1, 1355, "assigned", "Marie", "2026-12-05", None, None, None, ["yes"], 3)
    assert refreshed == 4


def test_briefing_handles_empty_snapshot_and_displays_generated_text(monkeypatch):
    monkeypatch.setattr(app, "api", lambda path: {"_error": "404: summary not found"} if path == "/v1/summary/latest" else {})
    overview = app.page_overview({"permissions": ["summary.generate"]})
    assert "No briefing has been generated yet" in str(overview["briefing-content"])
    assert "summary not found" not in str(overview)
    monkeypatch.setattr(app, "api", lambda path, method: {"summary": "Two open alerts", "as_of_date": "2026-10-31", "engine": "template"})
    content, feedback = app.regenerate_summary(1)
    assert "Two open alerts" in str(content) and feedback == "Briefing updated."


def test_daily_score_history_uses_only_scored_days_for_the_selected_warehouse():
    risk = {"component_id": "C01", "stockpoints": [{"warehouse_id": "W01"}]}
    common = {"warehouse_id": "W01", "on_hand": 10, "safety_stock": 12}
    history = [
        dict(common, date="2026-10-28", score=None, level=None),
        dict(common, date="2026-10-29", score=44.25, level="medium"),
        dict(common, date="2026-10-30", score=58.75, level="high", sm_lt_pct_change=12.5),
        dict(common, warehouse_id="W02", date="2026-10-30", score=92, level="critical"),
    ]
    panel = planning.stock_panel(lambda _: {"inventory": history}, "C01", "W01", risk)
    details = str(panel["stock-score-history"])
    assert "44.25" in details and "58.75" in details and "12.5%" in details
    assert details.index("2026-10-30") < details.index("2026-10-29")
    assert "Critical" not in details and "2026-10-28" not in details


def test_planner_pages_and_stockpoint_links(db_ready):
    client = TestClient(main.app)
    # Exercise endpoints as the normal read-only demo role.
    options = client.get("/v1/inventory/components").json()["components"]
    assert options
    cid = options[0]["component_id"]
    risks = client.get(f"/v1/components/{cid}/risk").json()
    assert risks.get("as_of_date") and risks["stockpoints"]
    wid = risks["stockpoints"][0]["warehouse_id"]

    def api(path):
        response = client.get(path)
        response.raise_for_status()
        return response.json()

    view = str(planning.stock_panel(api, cid, wid, risks, can_simulate=True))
    assert "14-day stockout probability" in view and wid in view and "/app/shipments?" in view
    filters = {"selection": {"warehouse_id": wid, "component_id": cid}}
    assert "Shipment Monitor" in str(planning.shipments(filters, api))
    assert "Open quantity" in str(planning.orders(filters, api))
    assert "/app/scenarios?" in view and "/app/scenarios?" not in str(planning.stock_panel(api, cid, wid, risks))

    shipment = api("/v1/shipments/in-transit?limit=1")
    if shipment["shipments"]:
        assert {"po_overdue_days", "route_crossings", "as_of_date"} <= shipment["shipments"][0].keys()
        assert "Inspect inputs" in str(planning.shipments({}, api))
