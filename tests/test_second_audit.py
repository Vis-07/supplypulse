import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.engine import make_url

from supplypulse.config import get_settings
from supplypulse.ingestion.health import DEFAULT_POLICY, assess
from supplypulse.models import bundles
from supplypulse.models.provenance import stockpoint_version
from supplypulse.scheduler import due_slot
from supplypulse.users_db import _utc


@pytest.mark.parametrize("password", ["my@secure/password:2026", "a#b%c/d:e@f", "ordinary123"])
def test_database_secret_roundtrip(password):
    settings = replace(get_settings(), postgres_password=password)
    url = make_url(settings.database_url.render_as_string(hide_password=False))
    assert url.password == password
    assert url.host == settings.postgres_host
    assert url.database == settings.postgres_db


@pytest.mark.parametrize("offset", [0, 5.5, -7])
def test_expiry_timezone_preserves_instant(offset):
    stamp = datetime(2026, 11, 14, 12, tzinfo=timezone.utc)
    assert _utc(stamp.astimezone(timezone(timedelta(hours=offset)))) == stamp
    assert _utc(stamp.replace(tzinfo=None)) == stamp


def test_empty_orders_ingest_healthy_and_optional_feed_degraded():
    now = datetime.now(timezone.utc)
    rows = [{"source": name, "status": "success", "last_success_at": now, "received": 0,
             "event_max_date": "2025-01-01"} for name, policy in DEFAULT_POLICY.items() if policy[0]]
    result = assess(rows, now)
    assert result["orders"]["healthy"]
    assert not result["portwatch"]["healthy"] and not result["portwatch"]["required"]
    rows[3]["last_success_at"] = now - timedelta(days=3)
    assert not assess(rows, now)["inventory"]["healthy"]


def test_schedule_uses_latest_due_utc_slot():
    now = datetime(2026, 11, 14, 4, tzinfo=timezone.utc)
    assert due_slot(now).isoformat() == "2026-11-13T05:00:00+00:00"
    assert due_slot(now + timedelta(hours=1)).isoformat() == "2026-11-14T05:00:00+00:00"


def fixture_bundle(path, metric):
    path.mkdir()
    for name in bundles.REQUIRED | {"supplier_xgb.json", "supplier_calibrator.joblib",
                                    "shipment_xgb.json", "shipment_calibrator.joblib"}:
        (path / name).write_text("test-only-artifact")
    (path / "monitoring_baseline.json").write_text(json.dumps({"model_version": stockpoint_version(path), "features": {"x": [1, 2]}}))
    (path / "training_metadata.json").write_text(json.dumps({"training_id": "fixture"}))
    (path / "evaluation.json").write_text(json.dumps({"brier": metric}))
    return bundles.seal(path)


def test_bundle_tamper_bad_candidate_and_rollback(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_REGISTRY_DIR", str(tmp_path / "registry"))
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"acceptance_reference": "TEST-ONLY", "metrics": {"brier": {"max": .2}}}))
    versions = []
    for i, metric in enumerate([.1, .15, .8]):
        source = tmp_path / str(i)
        fixture_bundle(source, metric)
        versions.append(bundles.import_bundle(source))
    bundles.approve(versions[0], "test approval", policy)
    bundles.approve(versions[1], "test approval", policy)
    with pytest.raises(ValueError, match="fails promotion"):
        bundles.approve(versions[2], "test approval", policy)
    assert bundles.active_directory(tmp_path).name == versions[1]
    bundles.approve(versions[0], "test rollback", policy)
    assert bundles.active_directory(tmp_path).name == versions[0]
    (tmp_path / "0" / "stockpoint_xgb.json").write_text("tampered")
    with pytest.raises(ValueError, match="integrity"):
        bundles.verify(tmp_path / "0")


def test_missing_baseline_rejected(tmp_path):
    source = tmp_path / "source"
    fixture_bundle(source, .1)
    (source / "monitoring_baseline.json").unlink()
    with pytest.raises((FileNotFoundError, ValueError)):
        bundles.verify(source)


def test_current_feed_with_failed_critical_dq_is_blocked(monkeypatch):
    from supplypulse.dashboard import app
    dq = {"freshness": [{"status": "CURRENT"}],
          "checks": [{"passed": False, "check_name": "inventory reconciliation", "details": "negative stock"}]}
    monkeypatch.setattr(app, "api", lambda path, **kwargs: dq if path == "/v1/dq/status" else {})
    rendered = str(app.page_overview({"user": "v", "permissions": []}))
    assert "BLOCKED: critical data-quality checks failed" in rendered


def test_production_delivery_fails_configuration_gate(monkeypatch):
    from supplypulse.risk.outbox import deliver_pending
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ALERT_DELIVERY_ENABLED", "true")
    monkeypatch.delenv("DELIVERY_APPROVAL_REFERENCE", raising=False)
    with pytest.raises(ValueError):
        deliver_pending()


@pytest.mark.parametrize("key,value", [("ALERT_CHANNELS", "unknown"), ("SMTP_HOST", ""),
                                      ("SMTP_FROM", "invalid"), ("SMTP_STARTTLS", "false"),
                                      ("ALERT_CHANNELS", "slack")])
def test_invalid_production_channel_settings(monkeypatch, key, value):
    from supplypulse.risk.outbox import validate_delivery_settings
    settings = {"ENVIRONMENT": "production", "ALERT_CHANNELS": "email", "PUBLIC_BASE_URL": "https://test.example",
                "DELIVERY_APPROVAL_REFERENCE": "TEST-CONFIG-ONLY", "SMTP_HOST": "smtp.example",
                "SMTP_FROM": "alerts@example.com", "ALERT_RECIPIENT_EMAIL": "planner@example.com",
                "CRITICAL_ALERT_EMAIL": "oncall@example.com", "SMTP_STARTTLS": "true", "SLACK_WEBHOOK_URL": ""}
    for name, setting in settings.items():
        monkeypatch.setenv(name, setting)
    validate_delivery_settings()
    monkeypatch.setenv(key, value)
    with pytest.raises(ValueError):
        validate_delivery_settings()
