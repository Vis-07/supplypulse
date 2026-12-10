"""Audit regressions: unknown state must never grant access or claim correctness."""
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pandas as pd
import pytest
from fastapi import HTTPException


@pytest.mark.parametrize("row", [None,
    (None, datetime.now(timezone.utc)-timedelta(seconds=1), None, None, None, "viewer"),
    (datetime.now(timezone.utc), datetime.now(timezone.utc)+timedelta(days=1), None, None, None, "viewer"),
    (None, datetime.now(timezone.utc)+timedelta(days=1), 1, "disabled", "viewer", "viewer"),
    (None, datetime.now(timezone.utc)+timedelta(days=1), 1, "active", "viewer", "admin")])
def test_invalid_sessions_deny_access(monkeypatch, row):
    from supplypulse import users_db
    conn = MagicMock()
    conn.cursor.return_value.__enter__.return_value.fetchone.return_value = row
    monkeypatch.setattr(users_db, "get_connection", lambda: conn)
    assert not users_db.is_session_active("test-session")
    assert not users_db.is_session_active("")


def test_session_outage_is_503_not_authorized(monkeypatch):
    from supplypulse import users_db
    from supplypulse.api import main
    from supplypulse.auth import create_access_token
    def fail():
        raise RuntimeError("private database details")
    monkeypatch.setattr(users_db, "get_connection", fail)
    with pytest.raises(HTTPException) as exc:
        main.get_current_user(x_api_token=create_access_token("u", "viewer", session_id="sid"))
    assert exc.value.status_code == 503
    assert "private" not in exc.value.detail
    with pytest.raises(users_db.SessionStoreUnavailable):
        users_db.revoke_session("sid")


@pytest.mark.parametrize("stage", ["checks_pre_features", "checks_post_model"])
def test_dq_query_errors_are_failed_checks(monkeypatch, stage):
    from supplypulse.transform import dq_checks
    def fail(*args, **kwargs):
        raise PermissionError("permission denied")
    monkeypatch.setattr(dq_checks.pd, "read_sql", fail)
    checks = getattr(dq_checks, stage)(object())
    assert any(c.name == "ERROR" and not c.passed and c.severity == "CRITICAL" for c in checks)
    assert not any(c.passed for c in checks)


@pytest.mark.parametrize("dq", [{"_error": "offline"}, {}, {"freshness": []},
                               {"freshness": [{"status": "UNKNOWN"}]}])
def test_unknown_freshness_is_not_green(monkeypatch, dq):
    from supplypulse.dashboard import app
    monkeypatch.setattr(app, "api", lambda path, **kwargs: dq if path == "/v1/dq/status" else {})
    rendered = str(app.page_overview({"user": "v", "permissions": []}))
    assert "freshness unknown" in rendered
    assert "Data feeds current" not in rendered


def test_counterfactual_fallback_is_explicit(monkeypatch):
    from supplypulse.risk import evidence
    monkeypatch.setattr(evidence, "_get_ml_stockpoint_scorer", lambda: None)
    result = evidence.generate_counterfactual_explanation({"score": 80, "entity_id": "missing"})
    assert "verified risk reduction" not in result["recommendation"]
    assert all(s["method"] == "heuristic" and s["feasibility"] == "unverified" for s in result["scenarios"])
    assert all(s["confidence_range"] is None for s in result["scenarios"])


def test_calibration_uses_issued_probabilities():
    from supplypulse.models.monitoring import calibration_metrics
    rows = pd.DataFrame({"probability": [0.1, 0.9]*30, "y_stockout_14d": [0, 1]*30})
    result = calibration_metrics(rows)
    assert result["brier"] == pytest.approx(.01)
    assert result["n"] == 60
    assert calibration_metrics(rows.iloc[:5])["status"] == "insufficient_matured_outcomes"


def test_notification_deep_link_and_disabled_worker(monkeypatch):
    from supplypulse.risk.delivery import alert_url
    from supplypulse.risk.outbox import deliver_pending
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://supply.example")
    assert alert_url({"alert_id": 12}) == "https://supply.example/app/alerts?alert_id=12"
    monkeypatch.setenv("ALERT_DELIVERY_ENABLED", "false")
    assert deliver_pending()["status"] == "disabled"
