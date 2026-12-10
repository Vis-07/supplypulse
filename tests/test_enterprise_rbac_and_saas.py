"""Comprehensive verification of Enterprise SaaS Auth, Explicit RBAC, Onboarding, and Section-2 Fixes."""
from __future__ import annotations

import uuid
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

from supplypulse.auth import ROLE_PERMISSIONS, create_access_token, get_permissions_for_role
from supplypulse.dashboard.app import (
    NAV_PAGES,
    build_workspace_shell,
    page_activate,
    page_landing,
    page_login,
    page_request_access,
    route_request,
)
from supplypulse.models.forecast import _one, global_gradient_boosted_forecast
from supplypulse.risk.scenarios import PRESETS, is_all_regions


def test_explicit_permissions_no_manager_service_leakage():
    """Verify explicit ROLE_PERMISSIONS prevent Manager from inheriting Service-only capabilities."""
    assert "mitigations.approve" in ROLE_PERMISSIONS["manager"]
    assert "audit.read" in ROLE_PERMISSIONS["manager"]
    assert "pipeline.manage" not in ROLE_PERMISSIONS["manager"]
    assert "erp.ingest" not in ROLE_PERMISSIONS["manager"]
    assert "users.manage" not in ROLE_PERMISSIONS["manager"]

    # Viewer is strictly read-only
    for perm in ("alerts.acknowledge", "alerts.resolve", "scenarios.run", "mitigations.approve", "audit.read", "users.manage", "pipeline.manage"):
        assert perm not in ROLE_PERMISSIONS["viewer"]

    # Service is strictly machine-to-machine automation
    assert "pipeline.manage" in ROLE_PERMISSIONS["service"]
    assert "erp.ingest" in ROLE_PERMISSIONS["service"]
    assert "mitigations.approve" not in ROLE_PERMISSIONS["service"]
    assert "users.manage" not in ROLE_PERMISSIONS["service"]

    assert get_permissions_for_role("unknown_role") == sorted(ROLE_PERMISSIONS["viewer"])


def test_forecast_zero_series_no_nan_and_backtest_tsb_routing():
    """Verify all-zero/single-spike demand does not emit NaN bounds and backtest mirrors TSB routing."""
    dates = pd.date_range("2026-01-01", periods=60, freq="D")
    df_piv = pd.DataFrame({
        "C_ALL_ZERO": np.zeros(60),
        "C_ONE_SPIKE": [0.0] * 50 + [12.0] + [0.0] * 9,
    }, index=dates)

    fc = global_gradient_boosted_forecast(df_piv, periods=14)
    for cid in ("C_ALL_ZERO", "C_ONE_SPIKE"):
        res = fc[cid]
        assert not res["yhat"].isna().any()
        assert not res["yhat_lower"].isna().any()
        assert not res["yhat_upper"].isna().any()
        assert (res["yhat_lower"] <= res["yhat"]).all()
        assert (res["yhat"] <= res["yhat_upper"]).all()

    # Verify backtest mode routes sparse series (zero_share > 35%) to tsb_intermittent
    sparse_series = pd.Series([0.0] * 45 + [10.0, 0.0, 0.0, 8.0, 0.0] + [0.0] * 40, index=pd.date_range("2026-01-01", periods=90, freq="D"))
    _, bt_out = _one("C_SPARSE", sparse_series, "backtest")
    assert bt_out["serving_method"].iloc[0] == "tsb_intermittent"


def test_scenario_presets_jnpt_india_and_all_regions():
    """Verify JNPT targets India specifically and All Regions does not silently map to Asia."""
    assert "jnpt_cyclone_monsoon_disruption" in PRESETS
    jnpt = PRESETS["jnpt_cyclone_monsoon_disruption"]["params"]
    assert jnpt["scope"] == "region"
    assert jnpt["region_filter"] == "India"
    assert is_all_regions("ALL")
    assert is_all_regions("")
    assert not is_all_regions("India")
    assert not is_all_regions("Asia")


def test_dashboard_public_pages_and_no_role_selector(monkeypatch):
    """Verify public landing/login/request/activate pages render cleanly with no Active Role dropdown."""
    import pathlib

    import supplypulse.dashboard.app as dash_app

    app_src = (pathlib.Path(__file__).resolve().parents[1] / "src" / "supplypulse" / "dashboard" / "app.py").read_text(encoding="utf-8")
    assert "role-selector" not in app_src
    assert "Active Role:" not in app_src
    assert "Power BI BI Export" not in app_src

    assert page_landing() is not None
    assert page_login() is not None
    assert page_request_access() is not None
    assert page_activate("?email=test@supplypulse.io&token=abc") is not None

    # Unauthenticated visit to /app/overview renders login page (never dashboard!)
    view, _ = route_request("/app/overview", "")
    assert "Sign in to your account" in str(view)

    # Mock fast offline API responses for pure unit test of role-based sidebar & scorecard edge case
    def fake_api(path, method="get", **kw):
        if "/scorecard" in path:
            return {
                "portfolio_kpis": {
                    "annual_spend_inr": 0.0,
                    "historical_total_spend_inr": 5000000.0,
                    "total_spend_inr": 5000000.0,
                    "spend_at_risk_inr": 0.0,
                    "spend_at_risk_pct": 0.0,
                    "portfolio_hhi": 1200.0,
                    "high_risk_supplier_count": 0,
                    "total_supplier_count": 10,
                    "portfolio_avg_otif_pct": 92.0,
                },
                "country_exposure_pct": {"IND": 100.0},
                "scorecard": [],
            }
        return {"_error": "offline_mock"}

    monkeypatch.setattr(dash_app, "api", fake_api)

    # Verify annual_spend_inr == 0.0 shows ₹0 (NOT ₹50.0 L historical spend!)
    sc_view = str(dash_app.page_scorecard({"user": "v", "role": "viewer", "permissions": get_permissions_for_role("viewer")}))
    assert "Trailing 365 days from latest PO date" in sc_view
    assert "₹0" in sc_view

    # Sidebar dynamically hides restricted routes per role
    viewer_shell = str(build_workspace_shell({"user": "v", "role": "viewer", "permissions": get_permissions_for_role("viewer")}, "overview"))
    assert "/app/overview" in viewer_shell
    assert "/app/scenarios" not in viewer_shell
    assert "/app/audit" not in viewer_shell
    assert "/app/admin" not in viewer_shell

    admin_shell = str(build_workspace_shell({"user": "a", "role": "admin", "permissions": get_permissions_for_role("admin")}, "overview"))
    for key, _, _, _, _ in NAV_PAGES:
        assert f"/app/{key}" in admin_shell


def test_login_returns_to_requested_workspace(monkeypatch):
    import supplypulse.dashboard.app as ui

    monkeypatch.setattr(ui, "api_public", lambda *args, **kwargs: {"role": "planner"})
    def login(path, search):
        return ui.handle_login(1, None, "employee", "password", path, search, "")[1]

    assert login("/app/alerts", "?alert_id=1355") == "/app/alerts?alert_id=1355"
    assert login("/login", "?token=old") == "/app/overview"
    assert login("//other.test", "") == "/app/overview"
    assert "Page not found" in str(ui.route_request("/app/typo", "")[0])


def test_admin_selection_tracks_request_and_user_records():
    import supplypulse.dashboard.app as ui

    records = {"requests": [
        {"request_id": 8, "requested_role": "viewer", "status": "pending", "work_email": "v@example.test", "full_name": "V"},
        {"request_id": 7, "requested_role": "planner", "status": "approved", "work_email": "p@example.test", "full_name": "P"},
    ]}
    options, selected, _ = ui.show_admin_requests(records, 7)
    assert [o["value"] for o in options] == [8]
    assert ui.select_admin_request(selected, records) == ("viewer", "")
    employee = {"users": [{"user_id": 3, "role": "manager", "status": "pending_activation",
                           "work_email": "m@example.test", "full_name": "M"}]}
    assert ui.show_admin_users(employee, 3)[1] == 3
    assert ui.select_admin_user(3, employee) == ("manager", "pending_activation")


def test_full_onboarding_activation_rbac_and_session_lifecycle(db_ready, monkeypatch):
    """End-to-end DB & API check: access request -> admin approval -> activation -> login -> role enforcement -> logout."""
    from supplypulse.api.main import app
    from supplypulse.db import get_connection
    from supplypulse.users_db import seed_demo_employees_if_dev

    mail = []
    monkeypatch.setattr("supplypulse.users_db._try_send_smtp_email", lambda to, subject, body: mail.append(body) or True)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://workspace.example.test")
    seed_demo_employees_if_dev()
    client = TestClient(app)

    # 1. Admin login with seeded individual employee credentials
    r_adm_login = client.post("/v1/auth/login", json={"username": "admin@supplypulse.io", "password": "AdminPass!2026"})
    assert r_adm_login.status_code == 200
    adm_data = r_adm_login.json()
    assert adm_data["role"] == "admin"
    assert "users.manage" in adm_data["permissions"]
    adm_headers = {"Authorization": f"Bearer {adm_data['access_token']}"}
    assert "sp_session" in r_adm_login.cookies

    # 2. Public employee submits access request asking for planner
    unique_email = f"kavita+{uuid.uuid4().hex[:8]}@supplypulse-test.io"
    r_req = client.post("/v1/auth/request-access", json={
        "full_name": "Kavita Nair",
        "work_email": unique_email,
        "company": "Test Corp",
        "department": "Logistics",
        "requested_role": "planner",
        "reason": "Need monitoring access for regional warehouse coordination.",
    })
    assert r_req.status_code == 200
    req_id = r_req.json()["request_id"]
    assert r_req.json()["status"] == "pending"

    # 3. Non-admin (Manager) cannot list or approve access requests
    mgr_headers = {"Authorization": f"Bearer {create_access_token('priya_manager', 'manager')}"}
    assert client.get("/v1/admin/access-requests", headers=mgr_headers).status_code == 403
    assert client.post(f"/v1/admin/access-requests/{req_id}/approve", json={"assigned_role": "viewer"}, headers=mgr_headers).status_code == 403
    # Manager also cannot trigger pipeline (Service/Admin only)
    assert client.post("/v1/pipeline/trigger", json={"steps": ["score"]}, headers=mgr_headers).status_code == 403

    # 4. Admin approves request assigning ONLY 'viewer' role despite 'planner' request
    r_appr = client.post(
        f"/v1/admin/access-requests/{req_id}/approve",
        json={"assigned_role": "viewer", "review_note": "Start with read-only access"},
        headers=adm_headers,
    )
    assert r_appr.status_code == 200
    act_token = r_appr.json()["activation_token"]
    emp_uid = r_appr.json()["user_id"]
    activation_path = r_appr.json()["activation_path"]
    assert urlsplit(activation_path).path == "/activate"
    assert parse_qs(urlsplit(activation_path).query) == {"email": [unique_email], "token": [act_token]}
    assert "https://workspace.example.test" + activation_path in mail[-1]

    # 5. Account cannot sign in prior to activation
    r_pre_act = client.post("/v1/auth/login", json={"username": unique_email, "password": "MySecretPass!2026"})
    assert r_pre_act.status_code == 403
    assert "pending activation" in r_pre_act.json()["detail"].lower()

    # 6. Activate account with one-time token and personal password
    r_act = client.post("/v1/auth/activate", json={
        "work_email": unique_email,
        "activation_token": act_token,
        "new_password": "MySecretPass!2026",
    })
    assert r_act.status_code == 200
    assert r_act.json()["status"] == "active"

    # 7. Employee logs in; backend assigns admin-approved 'viewer' role & rejects privilege elevation
    assert client.post("/v1/auth/login", json={"username": unique_email, "password": "MySecretPass!2026", "role": "admin"}).status_code == 403
    r_emp_login = client.post("/v1/auth/login", json={"username": unique_email, "password": "MySecretPass!2026"})
    assert r_emp_login.status_code == 200
    emp_tok = r_emp_login.json()["access_token"]
    assert r_emp_login.json()["role"] == "viewer"
    emp_headers = {"Authorization": f"Bearer {emp_tok}"}

    # 8. Viewer can read overview/scorecard, but gets 403 on scenarios/audit/alerts write/powerbi export
    assert client.get("/v1/overview", headers=emp_headers).status_code == 200
    assert client.get("/v1/powerbi/export", headers=emp_headers).status_code == 403
    assert client.post("/v1/simulate", json={"scope": "region", "region_filter": "ALL", "delay_days": 5}, headers=emp_headers).status_code == 403
    assert client.get("/v1/audit", headers=emp_headers).status_code == 403

    # 9. Admin promotes user to 'planner'; after fresh login they can run scenarios & Power BI export, still not audit
    assert client.patch(f"/v1/admin/users/{emp_uid}", json={"role": "planner"}, headers=adm_headers).status_code == 200
    r_emp2 = client.post("/v1/auth/login", json={"username": unique_email, "password": "MySecretPass!2026"})
    assert r_emp2.json()["role"] == "planner"
    emp2_headers = {"Authorization": f"Bearer {r_emp2.json()['access_token']}"}
    assert client.get("/v1/powerbi/export", headers=emp2_headers).status_code == 200
    assert client.post("/v1/simulate", json={"scope": "region", "region_filter": "India", "delay_days": 7, "n_sims": 100}, headers=emp2_headers).status_code == 200
    assert client.get("/v1/audit", headers=emp2_headers).status_code == 403

    # 10. Logout revokes session server-side immediately
    assert client.post("/v1/auth/logout", headers=emp2_headers).status_code == 200
    assert client.get("/v1/auth/me", headers=emp2_headers).status_code == 401

    # Cleanup synthetic test records
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM dwh.user_sessions WHERE user_id = %s", (emp_uid,))
            cur.execute("DELETE FROM dwh.access_requests WHERE request_id = %s", (req_id,))
            cur.execute("DELETE FROM dwh.users WHERE user_id = %s", (emp_uid,))
        conn.commit()
    finally:
        conn.close()


def test_dq_freshness_non_negative_and_powerbi_export_ok(db_ready):
    """Verify Power BI export succeeds without SQL error and DQ freshness lags are non-negative."""
    from supplypulse.api.main import app

    client = TestClient(app)
    r_pbi = client.get("/v1/powerbi/export")
    assert r_pbi.status_code == 200
    data = r_pbi.json()
    assert "tables" in data and "supplier_risk" in data["tables"]

    r_dq = client.get("/v1/dq/status")
    assert r_dq.status_code == 200
    for item in r_dq.json().get("freshness", []):
        lag = item.get("days_behind_erp")
        if lag is not None:
            assert lag >= 0

    # All Regions vs India scenario scope check
    r_all = client.post("/v1/simulate", json={"scope": "region", "region_filter": "", "delay_days": 10, "n_sims": 100})
    r_ind = client.post("/v1/simulate", json={"scope": "region", "region_filter": "India", "delay_days": 10, "n_sims": 100})
    assert r_all.status_code == 200
    assert r_ind.status_code == 200
    assert r_all.json()["summary"]["stockpoints_simulated"] >= r_ind.json()["summary"]["stockpoints_simulated"]


def test_service_role_least_privilege_endpoints(db_ready):
    """Service account tokens are scoped to monitoring/lineage/ingestion/pipeline, not business endpoints."""
    from supplypulse.api.main import app

    client = TestClient(app)
    svc_headers = {"Authorization": f"Bearer {create_access_token('etl_runner', 'service')}"}

    for allowed in ("/v1/dq/status", "/v1/models/monitoring", "/v1/pipeline/runs"):
        assert client.get(allowed, headers=svc_headers).status_code == 200, allowed

    for forbidden in (
        "/v1/overview",
        "/v1/suppliers",
        "/v1/components",
        "/v1/shipments/in-transit",
        "/v1/orders/analytics",
        "/v1/alerts",
        "/v1/powerbi/export",
        "/v1/scorecard",
        "/v1/graph/dependencies",
    ):
        assert client.get(forbidden, headers=svc_headers).status_code == 403, forbidden


def test_demo_auth_disabled_outside_test(monkeypatch):
    """Outside pytest, unauthenticated /v1 requests fail with 401 and /v1/auth/tokens returns 403 unless ALLOW_DEMO_AUTH=true."""
    from supplypulse.api.main import app

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("ALLOW_DEMO_AUTH", "false")
    client = TestClient(app)

    assert client.get("/v1/overview").status_code == 401
    assert client.get("/v1/auth/tokens").status_code == 403


def test_unrelated_shipment_id_preserved_through_scoring_and_api(db_ready, monkeypatch):
    """Verify non-order-derived ERP shipment IDs (e.g. SHIP-7781 for PO-10482) are preserved end-to-end."""
    monkeypatch.delenv("PIPELINE_AS_OF_DATE", raising=False)
    from supplypulse.api.main import app
    from supplypulse.db import get_connection
    from supplypulse.models.score import score_all

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT max(as_of_date) FROM serving.risk_scores_supplier")
            as_of = cur.fetchone()[0]
            cur.execute("SELECT supplier_id FROM dwh.dim_supplier ORDER BY supplier_id LIMIT 1")
            sid = cur.fetchone()[0]
            cur.execute("SELECT component_id FROM dwh.dim_component ORDER BY component_id LIMIT 1")
            cid = cur.fetchone()[0]
            cur.execute("SELECT warehouse_id FROM dwh.dim_warehouse ORDER BY warehouse_id LIMIT 1")
            wid = cur.fetchone()[0]
            cur.execute("SELECT carrier_id FROM dwh.dim_carrier ORDER BY carrier_id LIMIT 1")
            car = cur.fetchone()[0]

            po_date = as_of - pd.Timedelta(days=6)
            ship_date = as_of - pd.Timedelta(days=5)
            promised = as_of + pd.Timedelta(days=2)

            cur.execute(
                """INSERT INTO dwh.fact_orders
                   (order_id, po_date, supplier_id, component_id, warehouse_id, qty_ordered, qty_received, unit_price, promised_date, status, source)
                   VALUES (%s, %s, %s, %s, %s, 100, 0, 250.0, %s, 'in_transit', 'test_erp')
                   ON CONFLICT (order_id) DO NOTHING""",
                ("PO-10482", po_date, sid, cid, wid, promised),
            )
            cur.execute(
                """INSERT INTO dwh.fact_shipments
                   (shipment_id, order_id, carrier_id, mode, origin_port, destination_port, route_chokepoints, ship_date, promised_arrival, actual_arrival, delay_days, status, source)
                   VALUES (%s, %s, %s, 'sea', 'Mumbai', 'Chennai', ARRAY[]::TEXT[], %s, %s, NULL, NULL, 'in_transit', 'test_erp')
                   ON CONFLICT (shipment_id) DO NOTHING""",
                ("SHIP-7781", "PO-10482", car, ship_date, promised),
            )
        conn.commit()

        score_all()

        client = TestClient(app)
        r_list = client.get("/v1/shipments/in-transit?limit=1000")
        assert r_list.status_code == 200
        items = r_list.json()["shipments"]
        matched = [row for row in items if row["shipment_id"] == "SHIP-7781"]
        assert len(matched) == 1
        assert matched[0]["order_id"] == "PO-10482"
        assert all(row["shipment_id"] != "SH-10482" for row in items)

        r_one = client.get("/v1/shipments/SHIP-7781/risk")
        assert r_one.status_code == 200
        body = r_one.json()
        assert body["shipment_id"] == "SHIP-7781"
        assert body["order_id"] == "PO-10482"
    finally:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM serving.risk_scores_shipment WHERE shipment_id IN ('SHIP-7781', 'SH-10482')")
            cur.execute("DELETE FROM dwh.fact_shipments WHERE shipment_id IN ('SHIP-7781', 'SH-10482')")
            cur.execute("DELETE FROM dwh.fact_orders WHERE order_id = 'PO-10482'")
        conn.commit()
        conn.close()
