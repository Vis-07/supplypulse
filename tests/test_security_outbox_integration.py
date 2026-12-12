"""Database-backed audit acceptance with isolated test records and mocked delivery."""
import uuid
from dataclasses import replace

import pytest

from supplypulse.db import get_connection

pytestmark = pytest.mark.usefixtures("db_ready")


def test_scheduler_deduplicates_restart_slot():
    from datetime import datetime, timezone

    from supplypulse.scheduler import tick
    # Isolated far-future test slot; never execute this queued job.
    now = datetime(2099, 1, 1, 6, tzinfo=timezone.utc)
    conn = get_connection()
    try:
        first = tick(now)
        second = tick(now)
        assert first["enqueued"] and not second["enqueued"]
        with conn.cursor() as cur:
            cur.execute("SELECT requested_by,steps FROM serving.pipeline_jobs WHERE job_id=%s", (first["job_id"],))
            user, steps = cur.fetchone()
            assert user == "scheduler" and "erp_ingest" in steps and "alerts" in steps
    finally:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM serving.pipeline_jobs WHERE schedule_key='daily:2099-01-01T05:00:00+00:00'")
        conn.commit()
        conn.close()


def test_notification_escalation_and_expired_lease(monkeypatch, test_alert):
    from supplypulse.risk import outbox
    monkeypatch.setenv("ALERT_CHANNELS", "email")
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            outbox.enqueue(cur, test_alert)
            outbox.enqueue(cur, test_alert)
            outbox.enqueue(cur, {**test_alert, "new_level": "critical"})
            outbox.enqueue(cur, {**test_alert, "new_level": "critical"})
        conn.commit()
        with conn.cursor() as cur:
            cur.execute("SELECT notification_id FROM serving.notification_outbox WHERE alert_id<>%s FOR UPDATE", (test_alert["alert_id"],))
            cur.execute("SELECT count(*) FROM serving.notification_outbox WHERE alert_id=%s", (test_alert["alert_id"],))
            assert cur.fetchone()[0] == 2
        token, row = outbox.claim()
        nid, _, _, attempts = row
        # Claim committed before network send: another connection can immediately lock this row.
        with conn.cursor() as cur:
            cur.execute("SELECT notification_id FROM serving.notification_outbox WHERE notification_id=%s FOR UPDATE NOWAIT", (nid,))
            cur.execute("UPDATE serving.notification_outbox SET lease_until=now()-interval '1 second' WHERE notification_id=%s", (nid,))
        conn.commit()
        with conn.cursor() as cur:
            cur.execute("SELECT notification_id FROM serving.notification_outbox WHERE notification_id<>%s FOR UPDATE", (nid,))
        new_token, reclaimed = outbox.claim()
        assert reclaimed[0] == nid and new_token != token
        outbox.finalize(token, nid, attempts, True)  # stale worker cannot overwrite new lease
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM serving.notification_outbox WHERE notification_id=%s", (nid,))
            assert cur.fetchone()[0] == "pending"
        outbox.finalize(new_token, nid, reclaimed[3], True)
        with conn.cursor() as cur:
            cur.execute("SELECT status FROM serving.notification_outbox WHERE notification_id=%s", (nid,))
            assert cur.fetchone()[0] == "delivered"
    finally:
        conn.rollback()
        conn.close()


def test_database_timezone_returns_same_expiry_instant():
    from datetime import datetime, timezone

    from supplypulse.users_db import _utc
    conn = get_connection()
    try:
        expected = datetime(2026, 11, 14, 12, tzinfo=timezone.utc)
        with conn.cursor() as cur:
            for zone in ("UTC", "Asia/Kolkata"):
                cur.execute("SET TIME ZONE %s", (zone,))
                cur.execute("SELECT %s::timestamptz", (expected,))
                assert _utc(cur.fetchone()[0]) == expected
    finally:
        conn.close()


def test_real_connection_with_reserved_password_characters():
    import secrets

    from psycopg2 import sql
    from sqlalchemy import create_engine, text

    from supplypulse.config import get_settings
    role = "audit_password_" + uuid.uuid4().hex[:16]
    password = secrets.token_hex(16) + "@/:#%"
    conn = get_connection()
    engine = None
    try:
        with conn.cursor() as cur:
            cur.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s").format(sql.Identifier(role)), (password,))
        conn.commit()
        settings = replace(get_settings(), postgres_user=role, postgres_password=password)
        engine = create_engine(settings.database_url)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT current_user")).scalar_one() == role
    finally:
        if engine is not None:
            engine.dispose()
        with conn.cursor() as cur:
            cur.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
        conn.commit()
        conn.close()


def test_proposal_revisions_and_role_boundaries(test_alert, monkeypatch):
    import json
    from contextlib import closing

    from fastapi.testclient import TestClient

    from supplypulse.api import main

    aid = test_alert["alert_id"]
    option = dict(action_type="accept_risk", title="Monitor", description="Review daily", estimated_cost=0,
                  estimated_saving=0, net_savings=0, roi_pct=None, is_recommended=True)
    with closing(get_connection()) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE serving.alerts SET prescriptive_action_options=%s WHERE alert_id=%s",
                    (json.dumps([option]), aid))
    user = main.UserContext(user="test-planner", role="planner")
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user, lambda: user)
    client = TestClient(main.app)
    path = f"/v1/alerts/{aid}/proposals"
    proposal = dict(action_type="accept_risk", rationale="Monitor until Friday", previous_revision=0)
    decision = dict(decision="rejected", revision=1, note="Add review frequency", confirm=True)
    assert client.post(path, json={**proposal, "action_type": "missing"}).status_code == 422
    assert client.post(path, json=proposal).status_code == 200
    assert client.post(path, json=proposal).status_code == 409
    assert client.post(path + "/decision", json=decision).status_code == 403
    user = main.UserContext(user="test-manager", role="manager")
    assert aid in [p["alert_id"] for p in client.get("/v1/proposals").json()["proposals"]]
    assert client.post(f"/v1/alerts/{aid}/approve-action", json={"confirm": True, "decision": "approve",
                                                                "action_type": "accept_risk"}).status_code == 409
    assert client.post(path + "/decision", json={**decision, "note": ""}).status_code == 422
    assert client.post(path + "/decision", json=decision).status_code == 200
    user = main.UserContext(user="other-planner", role="planner")
    assert aid not in [p["alert_id"] for p in client.get("/v1/proposals").json()["proposals"]]
    proposal.update(previous_revision=1, rationale="Monitor twice daily")
    assert client.post(path, json=proposal).status_code == 409
    user = main.UserContext(user="test-planner", role="planner")
    assert client.post(path, json=proposal).json()["revision"] == 2
    user = main.UserContext(user="test-manager", role="manager")
    assert client.post(path + "/decision", json=decision).status_code == 409
    decision.update(revision=2, decision="approved", note="Agreed")
    assert client.post(path + "/decision", json=decision).status_code == 200
    assert client.post(path + "/decision", json=decision).status_code == 409
    assert aid not in [p["alert_id"] for p in client.get("/v1/proposals").json()["proposals"]]
    result = client.get(f"/v1/alerts/{aid}/action").json()
    assert result["state"] == "approved"
    assert [r["decision"] for r in result["revisions"]] == ["approved", "rejected"]
    assert "assigned" in result["next_states"]


def test_mitigation_requires_details_and_manager_verification(test_alert):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from supplypulse.api.actions import build_router
    from supplypulse.api.main import _audit
    user = SimpleNamespace(user="audit-lifecycle", role="planner")
    app = FastAPI()
    app.include_router(build_router(lambda permission: lambda: user, lambda aid: test_alert, _audit))
    client = TestClient(app)
    path = f"/alerts/{test_alert['alert_id']}/action"
    assert client.get(path).json()["next_states"] == []
    assert client.patch(path, json={"state": "assigned", "confirm": False}).status_code == 400
    assert client.patch(path, json={"state": "assigned", "confirm": True, "realized_savings": 50}).status_code == 422
    assert client.get(f"/alerts/{test_alert['alert_id']}/deliveries").json() == {"deliveries": []}
    assert client.patch(path, json={"state": "assigned", "confirm": True}).status_code == 409
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO serving.mitigation_actions(alert_id,state) VALUES (%s,'approved')", (test_alert["alert_id"],))
        conn.commit()
        assert client.get(path).json()["next_states"] == ["assigned", "cancelled"]
        assert client.patch(path, json={"state": "assigned", "confirm": True}).status_code == 422
        assert client.patch(path, json={"state": "assigned", "owner": "audit-planner", "due_date": "2026-12-01", "confirm": True}).status_code == 200
        assert client.patch(path, json={"state": "executing", "confirm": True}).status_code == 422
        assert client.patch(path, json={"state": "executing", "workflow_reference": "TEST-ERP-1", "confirm": True}).status_code == 200
        assert client.get(path).json()["next_states"] == ["cancelled"]
        result = {"state": "verified_complete", "observed_result": "Test delivery received", "realized_savings": 50, "confirm": True}
        assert client.patch(path, json=result).status_code == 403
        user.role = "manager"
        assert client.get(path).json()["next_states"] == ["verified_complete", "cancelled"]
        assert client.patch(path, json=result).status_code == 200
        assert client.get(path).json()["next_states"] == []
        assert client.patch(path, json=result).status_code == 409
        assert client.get(path).json()["realized_savings"] == 50
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM serving.audit_log WHERE alert_id=%s", (test_alert["alert_id"],))
            assert cur.fetchone()[0] == 3
    finally:
        conn.close()


@pytest.fixture
def test_alert():
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO serving.alerts(entity_type,entity_id,as_of_date,new_level,score,recommended_action)
                VALUES ('supplier',%s,CURRENT_DATE,'high',70,'Test only') RETURNING alert_id""",
                        ("audit-test-" + uuid.uuid4().hex,))
            aid = cur.fetchone()[0]
        conn.commit()
        yield {"alert_id": aid, "entity_id": "test", "new_level": "high"}
    finally:
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("DELETE FROM serving.mitigation_actions WHERE alert_id=%s", (aid,))
            cur.execute("DELETE FROM serving.audit_log WHERE alert_id=%s", (aid,))
            cur.execute("DELETE FROM serving.alerts WHERE alert_id=%s", (aid,))
        conn.commit()
        conn.close()


def test_outbox_rollback_duplicate_retry_and_receipt(monkeypatch, test_alert):
    from supplypulse.risk import delivery, outbox
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    monkeypatch.setenv("ALERT_DELIVERY_ENABLED", "true")
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            outbox.enqueue(cur, test_alert)
        conn.rollback()
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM serving.notification_outbox WHERE alert_id=%s", (test_alert["alert_id"],))
            assert cur.fetchone()[0] == 0
            outbox.enqueue(cur, test_alert)
            outbox.enqueue(cur, test_alert)
        conn.commit()
        monkeypatch.setattr(delivery, "send_email_alert", lambda _: False)
        # Restrict worker to this fixture so existing operational jobs are never sent.
        # Other pending notifications are locked by this separate test transaction.
        with conn.cursor() as cur:
            cur.execute("SELECT notification_id FROM serving.notification_outbox WHERE alert_id<>%s FOR UPDATE", (test_alert["alert_id"],))
        assert outbox.deliver_pending(limit=1)["processed"] == 1
        with conn.cursor() as cur:
            cur.execute("SELECT attempts,status,delivered_at FROM serving.notification_outbox WHERE alert_id=%s", (test_alert["alert_id"],))
            assert cur.fetchone() == (1, "pending", None)
            cur.execute("UPDATE serving.notification_outbox SET next_retry_at=now() WHERE alert_id=%s", (test_alert["alert_id"],))
        conn.commit()
        sent = []
        monkeypatch.setattr(delivery, "send_email_alert", lambda payload: sent.append(payload["notification_id"]) or True)
        with conn.cursor() as cur:
            cur.execute("SELECT notification_id FROM serving.notification_outbox WHERE alert_id<>%s FOR UPDATE", (test_alert["alert_id"],))
        outbox.deliver_pending(limit=1)
        outbox.deliver_pending(limit=1)
        assert len(sent) == 1
        with conn.cursor() as cur:
            cur.execute("SELECT attempts,status,delivered_at IS NOT NULL FROM serving.notification_outbox WHERE alert_id=%s", (test_alert["alert_id"],))
            assert cur.fetchone() == (2, "delivered", True)
    finally:
        conn.rollback()
        conn.close()


def test_production_onboarding_login_and_revocation(monkeypatch):
    from fastapi import HTTPException

    from supplypulse import users_db
    from supplypulse.api import main
    from supplypulse.auth import verify_access_token
    from supplypulse.config import get_settings
    settings = replace(get_settings(), environment="production", postgres_password="test-strong-password",
                       api_token="test-signing-key-longer-than-32-characters")
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(users_db, "get_settings", lambda: settings)
    monkeypatch.setattr(users_db, "_try_send_smtp_email", lambda *args: False)
    monkeypatch.setenv("SUPPLYPULSE_USERS_JSON", '{"wrong-directory": {}}')
    email = "hardening-" + uuid.uuid4().hex + "@example.invalid"
    uid = rid = None
    try:
        req = users_db.submit_access_request("Test Planner", email, "Test", "Ops", "planner", "Regression test")
        rid = req["request_id"]
        approval = users_db.approve_access_request(rid, "planner", "audit-test")
        uid = approval["user_id"]
        users_db.activate_user_account(email, approval["activation_token"], "LongPassword!2026")
        result = main.login(main.LoginRequest(username=email, password="LongPassword!2026"))
        ctx = verify_access_token(result["access_token"])
        assert ctx.session_id and result["expires_in"] == 86400
        assert main.get_current_user(x_api_token=result["access_token"]).role == "planner"
        users_db.update_user(uid, role="viewer")
        with pytest.raises(HTTPException) as exc:
            main.get_current_user(x_api_token=result["access_token"])
        assert exc.value.status_code == 401
        result = main.login(main.LoginRequest(username=email, password="LongPassword!2026"))
        main.logout(x_api_token=result["access_token"])
        with pytest.raises(HTTPException):
            main.get_current_user(x_api_token=result["access_token"])
        result = main.login(main.LoginRequest(username=email, password="LongPassword!2026"))
        # A password reset must invalidate every previously issued session.
        reset_token = "private-test-reset-token"
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute("UPDATE dwh.users SET reset_token_hash=%s,reset_expires_at=now()+interval '1 hour' WHERE user_id=%s",
                        (users_db._hash_token(reset_token), uid))
        conn.commit()
        conn.close()
        users_db.complete_password_reset(email, reset_token, "NewLongPassword!2026")
        with pytest.raises(HTTPException):
            main.get_current_user(x_api_token=result["access_token"])
        result = main.login(main.LoginRequest(username=email, password="NewLongPassword!2026"))
        users_db.update_user(uid, status="disabled")
        with pytest.raises(HTTPException):
            main.get_current_user(x_api_token=result["access_token"])
    finally:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                if uid:
                    cur.execute("DELETE FROM dwh.users WHERE user_id=%s", (uid,))
                if rid:
                    cur.execute("DELETE FROM dwh.access_requests WHERE request_id=%s", (rid,))
            conn.commit()
        finally:
            conn.close()


def test_concurrent_alert_reruns_share_one_id_and_notification(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    import pandas as pd

    from supplypulse.risk.generate import persist_alert_batch
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    entity = "concurrency-test-" + uuid.uuid4().hex
    template = dict(alert_id=0, entity_type="supplier", entity_id=entity, warehouse_id=None,
                    driver_supplier_id=None, as_of_date=pd.Timestamp("2026-11-14"),
                    created_at=pd.Timestamp("2026-11-14"), prev_level="medium", new_level="high", score=70.,
                    priority=1., expected_loss=0., tti_days=None, status="open", assigned_owner="test",
                    confirmed_signals="test", recommended_action="Test only", prescriptive_action_options=None,
                    backup_supplier_id=None, resolved_at=None)
    def persist():
        rows = [template.copy()]
        persist_alert_batch(rows, pd.DataFrame())
        return rows[0]["alert_id"]
    conn = get_connection()
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(lambda _: persist(), range(2)))
        assert ids[0] == ids[1]
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM serving.notification_outbox WHERE alert_id=%s", (ids[0],))
            assert cur.fetchone()[0] == 1
    finally:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM serving.alerts WHERE entity_id=%s", (entity,))
        conn.commit()
        conn.close()


def test_alert_failure_rolls_back_notification(monkeypatch):
    import pandas as pd

    from supplypulse.risk import outbox
    from supplypulse.risk.generate import persist_alert_batch
    entity = "rollback-test-" + uuid.uuid4().hex
    row = dict(alert_id=0, entity_type="supplier", entity_id=entity, warehouse_id=None,
               driver_supplier_id=None, as_of_date=pd.Timestamp("2026-11-14"), created_at=pd.Timestamp("2026-11-14"),
               prev_level="medium", new_level="high", score=70., priority=1., expected_loss=0.,
               tti_days=None, status="open", assigned_owner="test", confirmed_signals="test",
               recommended_action="Test", prescriptive_action_options=None, backup_supplier_id=None, resolved_at=None)
    original = outbox.enqueue
    def fail_after_enqueue(cur, alert):
        original(cur, alert)
        raise RuntimeError("Simulated transaction failure")
    monkeypatch.setattr(outbox, "enqueue", fail_after_enqueue)
    with pytest.raises(RuntimeError):
        persist_alert_batch([row], pd.DataFrame())
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM serving.alerts WHERE entity_id=%s", (entity,))
            assert cur.fetchone()[0] == 0
            cur.execute("SELECT count(*) FROM serving.notification_outbox WHERE payload->>'entity_id'=%s", (entity,))
            assert cur.fetchone()[0] == 0
    finally:
        conn.close()
