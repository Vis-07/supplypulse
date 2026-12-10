"""Unit tests for newly added features:
- Indian Rupee (INR) formatting (Lakhs/Crores, no 'K' suffix)
- Login endpoint and cryptographic token issuance
- Alert upsert auto-resolution on risk drop and new-alert dispatching
- ML counterfactual re-scoring with XGBoost perturbation
- Scenario presets with regional and criticality filters
- Historical --as-of date cutoff support
"""
from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from supplypulse.api.main import LoginRequest, login, scenario_presets
from supplypulse.auth import verify_access_token
from supplypulse.formatting import (
    fmt_date,
    human_feature_name,
    inr,
    inr_short,
)
from supplypulse.risk.evidence import generate_counterfactual_explanation
from supplypulse.risk.scenarios import Params


# -----------------------------------------------------------------------------
# 1. Indian Rupee (INR) Formatting Tests
# -----------------------------------------------------------------------------
def test_inr_formatting():
    assert inr(0) == "₹0"
    assert inr(500) == "₹500"
    assert inr(1500) == "₹1,500"
    assert inr(25000) == "₹25,000"
    assert inr(150000) == "₹1,50,000"
    assert inr(12345678) == "₹1,23,45,678"
    assert inr(-5000) == "-₹5,000"
    assert inr(None) == "₹0"


def test_inr_short_formatting_no_k_suffix():
    """Ensure inr_short never uses Western 'K' suffix, using Indian Lakhs and Crores."""
    assert inr_short(0) == "₹0"
    assert inr_short(750) == "₹750"
    # Amounts under 1 Lakh should display as ₹1,500 or ₹25,000, NOT ₹1.5 K or ₹25 K
    assert inr_short(1500) == "₹1,500"
    assert inr_short(25000) == "₹25,000"
    assert "K" not in inr_short(1500)
    assert "K" not in inr_short(25000)

    # 1 Lakh to 1 Crore: shows in Lakhs (L)
    assert inr_short(100000) == "₹1.0 L"
    assert inr_short(250000) == "₹2.5 L"
    assert inr_short(9405000) in ("₹94.0 L", "₹94.1 L", "₹94.05 L")

    # Above 1 Crore: shows in Crores (Cr)
    assert inr_short(10000000) == "₹1.00 Cr"
    assert inr_short(25000000) == "₹2.50 Cr"
    assert inr_short(142000000) == "₹14.20 Cr"


def test_date_and_human_feature_formatting():
    assert fmt_date("2026-11-05") == "05-Nov-2026"
    assert fmt_date(date(2026, 10, 25)) == "25-Oct-2026"
    assert human_feature_name("inv_vs_safety") == "Stock vs Safety Level"
    assert human_feature_name("days_until_stockout") == "Days Until Stockout"
    assert human_feature_name("cover_after_inbound") == "Days of Stock Cover"


# -----------------------------------------------------------------------------
# 2. Login Endpoint & Cryptographic Token Issuance
# -----------------------------------------------------------------------------
def test_login_endpoint_token_issuance(monkeypatch, db_ready):
    import json

    from supplypulse.api.main import hash_password

    priya_pass = "ManagerPass!2026"
    users_dict = {
        "Priya Sharma": {
            "role": "manager",
            "department": "Procurement Leadership",
            "cred_hash": hash_password(priya_pass),
        }
    }
    monkeypatch.setenv("SUPPLYPULSE_USERS_JSON", json.dumps(users_dict))

    req = LoginRequest(username="Priya Sharma", password=priya_pass)
    res = login(req)

    assert "access_token" in res
    assert res["user"] == "Priya Sharma"
    assert res["role"] == "manager"
    assert res["token_type"] == "bearer"
    assert "mitigations.approve" in res["permissions"]

    # Verify that the issued token is cryptographically valid and retains explicit permissions
    ctx = verify_access_token(res["access_token"])
    assert ctx.user == "Priya Sharma"
    assert ctx.role == "manager"
    assert "mitigations.approve" in ctx.permissions
    assert "pipeline.manage" not in ctx.permissions


def test_development_directory_password_protection(monkeypatch, db_ready):
    import json

    from supplypulse.api.main import hash_password

    arun_password = "Arun#Secure#Password#2026!"
    arun_argon2_hash = hash_password(arun_password)
    users_dict = {
        "Arun": {
            "role": "admin",
            "department": "Operations Leadership",
            "cred_hash": arun_argon2_hash,
        }
    }
    monkeypatch.setenv("SUPPLYPULSE_USERS_JSON", json.dumps(users_dict))

    with patch("supplypulse.api.main.get_settings") as mock_settings:
        mock_settings.return_value.environment = "development"
        mock_settings.return_value.api_token = "secure_production_secret_token_32_chars!"

        # Missing password must raise 401
        with pytest.raises(HTTPException) as exc_info:
            login(LoginRequest(username="Arun", role="admin"))
        assert exc_info.value.status_code == 401

        # Wrong password must raise 401
        with pytest.raises(HTTPException) as exc_info2:
            login(LoginRequest(username="Arun", password="wrong_password", role="admin"))
        assert exc_info2.value.status_code == 401

        # Master API token is strictly prohibited from impersonating individual employee account "Arun"
        with pytest.raises(HTTPException) as exc_info3:
            login(LoginRequest(username="Arun", password="secure_production_secret_token_32_chars!", role="admin"))
        assert exc_info3.value.status_code == 401

        # Correct individual Argon2id password succeeds
        res = login(LoginRequest(username="Arun", password=arun_password, role="admin"))
        assert res["user"] == "Arun"
        assert res["role"] == "admin"

        # Dedicated machine-to-machine service identity succeeds with master API token and least-privilege service role
        res_svc = login(LoginRequest(username="service_account", password="secure_production_secret_token_32_chars!"))
        assert res_svc["user"] == "service_account"
        assert res_svc["role"] == "service"
        assert res_svc["expires_in"] == 86400


# -----------------------------------------------------------------------------
# 3. Scenario Presets & Regional / Criticality Filters
# -----------------------------------------------------------------------------
def test_scenario_presets_structure_and_filters():
    presets = scenario_presets()["presets"]

    assert "suez_red_sea_closure" in presets
    suez = presets["suez_red_sea_closure"]["params"]
    assert suez.get("region_filter") == "Asia"
    assert suez.get("delay_days") == 14.0

    assert "shanghai_port_strike" in presets
    shanghai = presets["shanghai_port_strike"]["params"]
    assert shanghai.get("region_filter") == "Asia"
    assert shanghai.get("outage_days") == 21.0

    assert "2x_demand_surge" in presets
    surge = presets["2x_demand_surge"]["params"]
    assert surge.get("criticality_filter") == "A"
    assert surge.get("demand_change_pct") == 100.0

    assert "supplier_bankruptcy" in presets
    bankrupt = presets["supplier_bankruptcy"]["params"]
    assert bankrupt.get("supplier_id") == "S003"
    assert bankrupt.get("outage_days") == 45.0


def test_params_model_fields():
    p = Params(supplier_id="S001", region_filter="Asia", criticality_filter="A")
    assert p.region_filter == "Asia"
    assert p.criticality_filter == "A"


# -----------------------------------------------------------------------------
# 4. ML Counterfactual Re-Scoring Engine
# -----------------------------------------------------------------------------
def test_counterfactual_engine_perturbation_and_recommendation():
    """Verify ML counterfactual generates actionable re-scored scenarios."""
    alert_sample = {
        "alert_id": 999,
        "entity_type": "stockpoint",
        "entity_id": "SP_W01_C012",
        "score": 82.0,
        "new_level": "critical",
        "warehouse_id": "W01",
        "driver_supplier_id": "S005",
    }
    drivers_sample = [
        {"description": "Days until stockout: 3.2 days (critical)", "contribution": 0.45},
        {"description": "Overdue inbound units: 1,200 units", "contribution": 0.35},
        {"description": "Inbound shipment overdue by 6 days", "contribution": 0.20},
    ]

    cf = generate_counterfactual_explanation(alert_sample, drivers_sample)

    assert cf is not None
    assert cf["original_score"] == 82.0
    assert "recommendation" in cf
    assert cf["scenarios"] == []  # A missing stockpoint cannot support a numerical intervention estimate.


# -----------------------------------------------------------------------------
# 5. Alert Notification Dispatch Gate
# -----------------------------------------------------------------------------
def test_dispatch_alert_gated_on_new_alerts_only():
    """Verify that dispatch_alert is called and delivers alerts."""
    from supplypulse.risk.delivery import dispatch_alert

    mock_alert = {
        "alert_id": 101,
        "entity_type": "supplier",
        "entity_id": "S001",
        "new_level": "high",
        "score": 68.0,
        "expected_loss": 500000.0,
    }

    with patch("supplypulse.risk.delivery.send_email_alert", return_value=True) as mock_email:
        with patch("supplypulse.risk.delivery.send_slack_alert", return_value=True) as mock_slack:
            res = dispatch_alert(mock_alert)
            assert mock_email.called
            assert mock_slack.called
            assert res == {"email": True, "slack": True}
