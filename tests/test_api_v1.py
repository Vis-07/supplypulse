"""Unit tests for FastAPI v1 routes, response models, RBAC, and error status codes."""
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from supplypulse.api.main import (
    HumanAction,
    ScenarioRequest,
    UserContext,
    VersionResponse,
    get_current_user,
    require_role,
    scenario_presets,
    version,
)


def test_version_endpoint():
    res = version()
    assert isinstance(res, VersionResponse)
    assert res.api_version == "v1"
    assert res.version == "1.0.0"


def test_scenario_presets_endpoint():
    res = scenario_presets()
    assert "presets" in res
    presets = res["presets"]
    assert "suez_red_sea_closure" in presets
    assert "shanghai_port_strike" in presets
    assert "2x_demand_surge" in presets
    assert "supplier_bankruptcy" in presets
    assert presets["suez_red_sea_closure"]["params"]["delay_days"] == 14.0


def test_rbac_role_hierarchy_enforcement():
    # 1. Viewer context
    viewer = UserContext(user="alice", role="viewer")
    planner = UserContext(user="bob", role="planner")
    manager = UserContext(user="carol", role="manager")
    admin = UserContext(user="dan", role="admin")

    # Viewer cannot access planner-level endpoint
    with pytest.raises(HTTPException) as exc_info:
        require_role("planner")(viewer)
    assert exc_info.value.status_code == 403
    assert "Role 'planner' or higher required" in exc_info.value.detail

    # Planner cannot access manager-level endpoint
    with pytest.raises(HTTPException) as exc_info:
        require_role("manager")(planner)
    assert exc_info.value.status_code == 403
    assert "Role 'manager' or higher required" in exc_info.value.detail

    # Planner can access planner-level endpoint
    assert require_role("planner")(planner).user == "bob"

    # Manager can access planner-level and manager-level endpoints
    assert require_role("planner")(manager).user == "carol"
    assert require_role("manager")(manager).user == "carol"

    # Admin can access all levels
    assert require_role("manager")(admin).user == "dan"


def test_hmac_token_authentication_and_verification():
    from supplypulse.auth import create_access_token, get_demo_tokens, verify_access_token

    # Generate valid signed token for a planner
    token = create_access_token("jane_planner", "planner")
    ctx = verify_access_token(token)
    assert ctx.user == "jane_planner"
    assert ctx.role == "planner"

    # Test get_current_user with valid token
    user = get_current_user(x_api_token=token)
    assert user.user == "jane_planner"
    assert user.role == "planner"

    # Tampered token payload should fail signature verification
    parts = token.split(".")
    tampered_token = parts[0] + "tampered." + parts[1]
    with pytest.raises(HTTPException) as exc:
        verify_access_token(tampered_token)
    assert exc.value.status_code == 401

    # Forged signature should fail
    forged_token = parts[0] + ".bad_signature_deadbeef"
    with pytest.raises(HTTPException) as exc:
        verify_access_token(forged_token)
    assert exc.value.status_code == 401

    # Demo tokens test
    demo = get_demo_tokens()
    assert "viewer" in demo
    assert "planner" in demo
    assert "manager" in demo
    assert "admin" in demo
    assert verify_access_token(demo["admin"]).role == "admin"


def test_q_raises_http_500_on_db_failure(monkeypatch):
    import pandas as pd

    from supplypulse.api.main import q

    def mock_read_sql(*args, **kwargs):
        raise RuntimeError("Connection terminated unexpectedly")

    monkeypatch.setattr(pd, "read_sql", mock_read_sql)

    with pytest.raises(HTTPException) as exc_info:
        q("SELECT * FROM invalid_table")
    assert exc_info.value.status_code == 500
    assert "Database query failed" in exc_info.value.detail


def test_login_trusted_user_privilege_escalation(monkeypatch, db_ready):
    import json
    from dataclasses import replace

    import supplypulse.api.main as api_main
    from supplypulse.api.main import LoginRequest, login
    from supplypulse.config import get_settings

    orig_settings = get_settings()
    prod_settings = replace(
        orig_settings,
        environment="development",
        postgres_password="Super#Secure#Prod#Password#98765!",
        api_token="super_secret_production_token_123",
    )
    monkeypatch.setattr(api_main, "get_settings", lambda: prod_settings)

    viewer_pass = "Viewer#Password#2026!"
    manager_pass = "Manager#Password#2026!"
    trusted_users = {
        "viewer": {"role": "viewer", "department": "Logistics Analyst", "cred_hash": api_main.hash_password(viewer_pass)},
        "manager": {"role": "manager", "department": "Procurement Management", "cred_hash": api_main.hash_password(manager_pass)},
    }
    monkeypatch.setenv("SUPPLYPULSE_USERS_JSON", json.dumps(trusted_users))

    # 1. Unknown user and wrong password must raise identical 401 message (zero user enumeration)
    with pytest.raises(HTTPException) as exc_info_unknown:
        login(LoginRequest(username="hacker_bob", password="super_secret_production_token_123", role="admin"))
    assert exc_info_unknown.value.status_code == 401
    assert exc_info_unknown.value.detail == "Invalid credentials."

    # 2. Master token cannot impersonate employee account
    with pytest.raises(HTTPException) as exc_info:
        login(LoginRequest(username="manager", password="super_secret_production_token_123", role="manager"))
    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == exc_info_unknown.value.detail

    # 3. Viewer attempting privilege escalation to admin in production should raise 403
    with pytest.raises(HTTPException) as exc_info:
        login(LoginRequest(username="viewer", password=viewer_pass, role="admin"))
    assert exc_info.value.status_code == 403
    assert "exceeds authorized role" in exc_info.value.detail

    # 4. Manager logging in with valid Argon2id password and authorized role succeeds
    res = login(LoginRequest(username="manager", password=manager_pass, role="manager"))
    assert res["role"] == "manager"
    assert res["user"] == "manager"
    assert "access_token" in res


def test_production_uses_database_identity_without_json(monkeypatch):
    from dataclasses import replace

    from supplypulse.config import get_settings, validate_security
    settings = replace(get_settings(), environment="production", postgres_password="A-strong-private-password!",
                       api_token="a-long-random-test-signing-secret")
    monkeypatch.delenv("SUPPLYPULSE_USERS_JSON", raising=False)
    validate_security(settings)
    # Development directory cannot become the production identity authority.
    monkeypatch.setenv("SUPPLYPULSE_USERS_JSON", "not-json")
    validate_security(settings)


def test_argon2id_password_hashing_and_verification(monkeypatch, db_ready):
    import json
    from dataclasses import replace

    import supplypulse.api.main as api_main
    from supplypulse.api.main import LoginRequest, hash_password, login, verify_password

    # 1. Verify Argon2id hash generation & verification
    raw_secret = "SecurePlannerPass!2026"
    argon2_hash = hash_password(raw_secret)
    assert argon2_hash.startswith("$argon2id$")
    assert verify_password(argon2_hash, raw_secret) is True
    assert verify_password(argon2_hash, "WrongPassword") is False

    # 2. Login in production mode with an Argon2id-hashed user record in SUPPLYPULSE_USERS_JSON
    prod_users = {
        "charlie_planner": {
            "role": "planner",
            "department": "Supply Chain Planning",
            "cred_hash": argon2_hash,
        }
    }
    orig_settings = api_main.get_settings()
    prod_settings = replace(
        orig_settings,
        environment="development",
        postgres_password="Super#Secure#Prod#Password#98765!",
        api_token="super_secret_production_token_123",
    )
    monkeypatch.setattr(api_main, "get_settings", lambda: prod_settings)
    monkeypatch.setenv("SUPPLYPULSE_USERS_JSON", json.dumps(prod_users))

    # Correct password succeeds
    auth_res = login(LoginRequest(username="charlie_planner", password=raw_secret, role="planner"))
    assert auth_res["user"] == "charlie_planner"
    assert auth_res["role"] == "planner"
    assert "access_token" in auth_res

    # Wrong password rejected with uniform 401
    with pytest.raises(HTTPException) as exc_info:
        login(LoginRequest(username="charlie_planner", password="InvalidPassword123", role="planner"))
    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Invalid credentials."


def test_pydantic_input_validation():
    # HumanAction requires confirm: bool
    with pytest.raises(ValidationError):
        HumanAction()  # Missing required confirm

    action = HumanAction(confirm=True, user="ops_lead", note="Expedited via DHL")
    assert action.confirm is True
    assert action.user == "ops_lead"

    # ScenarioRequest bounds check
    req = ScenarioRequest(scope="supplier", delay_days=14.0, expedite_days=5.0)
    assert req.delay_days == 14.0
    assert req.expedite_days == 5.0


def test_suppliers_query_validation():
    from fastapi.testclient import TestClient

    from supplypulse.api.main import app

    client = TestClient(app)
    assert client.get("/v1/suppliers?page=0").status_code == 422
    assert client.get("/v1/suppliers?page_size=100000").status_code == 422
    assert client.get("/v1/suppliers?limit=99999").status_code == 422


def test_unauthenticated_request_rejected_in_production(monkeypatch):
    import json
    from dataclasses import replace

    from fastapi.testclient import TestClient

    import supplypulse.api.main as api_main
    from supplypulse.api.main import app, hash_password
    from supplypulse.config import get_settings

    dummy_hash = hash_password("ValidPassword!2026")
    monkeypatch.setenv("SUPPLYPULSE_USERS_JSON", json.dumps({"admin": {"role": "admin", "cred_hash": dummy_hash}}))

    orig_settings = get_settings()
    prod_settings = replace(
        orig_settings,
        environment="production",
        postgres_password="Super#Secure#Prod#Password#98765!",
        api_token="super_secret_production_token_123",
    )
    monkeypatch.setattr(api_main, "get_settings", lambda: prod_settings)

    client = TestClient(app)
    # Unauthenticated request to /v1/overview must return 401
    resp = client.get("/v1/overview")
    assert resp.status_code == 401
    assert "Missing authentication token" in resp.json()["detail"]


def test_erp_ingestion_webhook_rbac_and_execution(db_ready):
    from fastapi.testclient import TestClient

    from supplypulse.api.main import app
    from supplypulse.auth import create_access_token

    client = TestClient(app)
    viewer_token = create_access_token("alice_viewer", "viewer")
    planner_token = create_access_token("bob_planner", "planner")

    # 1. Viewer cannot trigger ingestion (requires planner)
    resp = client.post(
        "/v1/ingest/erp/suppliers",
        json=[{"supplier_id": "SUP-TEST-WH", "supplier_name": "Test Webhook Supplier"}],
        headers={"Authorization": f"Bearer {viewer_token}"},
    )
    assert resp.status_code == 403
    assert "Permission 'erp.ingest' required" in resp.json()["detail"]

    # 2. Planner can trigger ingestion
    resp_planner = client.post(
        "/v1/ingest/erp/suppliers",
        json=[{
            "supplier_id": "SUP-TEST-WH",
            "supplier_name": "Test Webhook Supplier",
            "country_iso3": "IND",
            "tier": 1,
            "category": "Mechanical",
            "lat": 19.07,
            "lon": 72.87,
        }],
        headers={"Authorization": f"Bearer {planner_token}"},
    )
    assert resp_planner.status_code == 200
    data = resp_planner.json()
    assert data["entity_type"] == "suppliers"
    assert data["total_received"] == 1
    assert "batch_id" in data

    # Verify webhook batch recorded into dwh.erp_ingestion_registry
    from supplypulse.db import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT entity_type, status, row_count, file_name
                FROM dwh.erp_ingestion_registry
                WHERE batch_id = %s
            """, (data["batch_id"],))
            reg_row = cur.fetchone()
            assert reg_row is not None
            assert reg_row[0] == "suppliers"
            assert reg_row[1] == "SUCCESS"
            assert reg_row[2] == 1
            assert "webhook_suppliers" in reg_row[3]
    finally:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM dwh.erp_ingestion_registry WHERE batch_id = %s", (data["batch_id"],))
            cur.execute("DELETE FROM dwh.dim_supplier WHERE supplier_id = 'SUP-TEST-WH'")
        conn.commit()
        conn.close()


@pytest.fixture
def batch_webhook(monkeypatch):
    """Exercise the batch loader whose registry and in-flight guard these tests instrument."""
    monkeypatch.setenv("CONTINUOUS_ENABLED", "false")


@pytest.mark.parametrize("status,code", [("invalid", 422), ("duplicate", 200), ("imported", 200)])
def test_continuous_webhook_uses_warehouse_import(monkeypatch, status, code):
    from fastapi.testclient import TestClient

    from supplypulse.api import main, warehouse_files
    from supplypulse.streaming import erp

    calls = []

    def warehouse_import(entity, mode, file, user, invalidate):
        calls.append((entity, mode, user.role))
        return dict(status=status, errors=["invalid row"], added=int(status == "imported"),
                    updated=0, duplicates=int(status == "duplicate"), batch_id="test-batch")

    monkeypatch.setattr(erp, "active", lambda: True)
    monkeypatch.setattr(warehouse_files, "import_batch", warehouse_import)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user,
                        lambda: main.UserContext(user="webhook-test", role="planner"))
    response = TestClient(main.app).post("/v1/ingest/erp/suppliers", json=[{"supplier_id": "S1"}])
    assert response.status_code == code
    assert calls == [("suppliers", "save", "planner")]
    if code == 200:
        assert response.json()["status"] == ("success" if status == "imported" else "duplicate")
        assert response.json()["duplicate_count"] == int(status == "duplicate")


def test_webhook_audit_failure_blocks_acknowledgment(db_ready, batch_webhook):
    """Verify that if recording into erp_ingestion_registry fails, webhook does NOT acknowledge success."""
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    from supplypulse.api.main import app
    from supplypulse.auth import create_access_token

    client = TestClient(app)
    planner_token = create_access_token("bob_planner", "planner")

    with patch("supplypulse.ingestion.erp_loader.record_registry_entry", return_value=False):
        resp = client.post(
            "/v1/ingest/erp/suppliers",
            json=[{
                "supplier_id": "SUP-TEST-AUDIT-FAIL",
                "supplier_name": "Audit Fail Supplier",
                "country_iso3": "USA",
            }],
            headers={"Authorization": f"Bearer {planner_token}"},
        )
        assert resp.status_code == 500
        assert "Ingestion audit error" in resp.json()["detail"]


def test_webhook_database_write_error_records_failed_status(db_ready, batch_webhook):
    """Verify that a database write exception records FAILED in erp_ingestion_registry using an independent transaction."""
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    from supplypulse.api.main import app
    from supplypulse.auth import create_access_token
    from supplypulse.db import get_connection

    client = TestClient(app)
    planner_token = create_access_token("bob_planner", "planner")

    with patch("supplypulse.ingestion.erp_loader.ERPLoader.ingest_records", side_effect=RuntimeError("Simulated DB Connection Reset")):
        resp = client.post(
            "/v1/ingest/erp/suppliers",
            json=[{
                "supplier_id": "SUP-TEST-DB-FAIL",
                "supplier_name": "DB Fail Supplier",
                "country_iso3": "USA",
            }],
            headers={"Authorization": f"Bearer {planner_token}"},
        )
        assert resp.status_code == 500
        assert "ERP ingestion failed" in resp.json()["detail"]
    assert "Simulated DB Connection Reset" not in resp.json()["detail"]

    # Verify that registry recorded FAILED status
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT status, error_message
                FROM dwh.erp_ingestion_registry
                WHERE entity_type = 'suppliers' AND status = 'FAILED'
                ORDER BY ingested_at DESC LIMIT 1
            """)
            row = cur.fetchone()
            assert row is not None
            assert row[0] == "FAILED"
            assert "Simulated DB Connection Reset" in row[1]
    finally:
        conn.close()


def test_argon2id_minimum_parameter_enforcement():
    """Verify that Argon2id password hashes with parameters below RFC 9106 security minimums are rejected."""
    # 1. Standard strong hash passes
    from supplypulse.api.main import hash_password
    from supplypulse.auth import validate_argon2id_hash
    valid_hash = hash_password("ValidPassword!2026")
    validate_argon2id_hash(valid_hash)  # Must not raise

    # 2. Weak memory cost (e.g. 1024 KiB < 19456 KiB) is rejected
    weak_mem_hash = "$argon2id$v=19$m=1024,t=3,p=4$c29tZXNhbHQxNmJ5dGVz$MTIzNDU2Nzg5MDEyMzQ1Ng"
    with pytest.raises(ValueError) as exc_info:
        validate_argon2id_hash(weak_mem_hash)
    assert "memory cost" in str(exc_info.value).lower()

    # 3. Weak time cost (e.g. t=1 < 2) is rejected
    weak_time_hash = "$argon2id$v=19$m=65536,t=1,p=4$c29tZXNhbHQxNmJ5dGVz$MTIzNDU2Nzg5MDEyMzQ1Ng"
    with pytest.raises(ValueError) as exc_info:
        validate_argon2id_hash(weak_time_hash)
    assert "time cost" in str(exc_info.value).lower()


def test_webhook_deterministic_checksum_and_idempotency(db_ready, batch_webhook):
    """Verify that identical webhook payloads generate identical checksums and return already_ingested on resubmission."""
    import uuid

    from fastapi.testclient import TestClient

    from supplypulse.api.main import app
    from supplypulse.auth import create_access_token

    client = TestClient(app)
    planner_token = create_access_token("bob_planner", "planner")
    sup_id = f"SUP-IDEM-{uuid.uuid4().hex[:6]}"

    payload1 = [{
        "supplier_id": sup_id,
        "supplier_name": "Idempotent Supplier",
        "country_iso3": "IND",
        "tier": 1,
        "category": "Raw Material",
        "lat": 18.52,
        "lon": 73.85,
    }]

    # Payload 2 has same content but keys in different dictionary order
    payload2 = [{
        "lon": 73.85,
        "lat": 18.52,
        "category": "Raw Material",
        "tier": 1,
        "country_iso3": "IND",
        "supplier_name": "Idempotent Supplier",
        "supplier_id": sup_id,
    }]

    # First submission -> success
    resp1 = client.post(
        "/v1/ingest/erp/suppliers",
        json=payload1,
        headers={"Authorization": f"Bearer {planner_token}"},
    )
    assert resp1.status_code == 200
    data1 = resp1.json()
    assert data1["status"] == "success"
    batch_id_1 = data1["batch_id"]
    checksum_1 = data1["checksum"]

    # Second submission with reordered keys -> already_ingested with identical batch_id and checksum
    resp2 = client.post(
        "/v1/ingest/erp/suppliers",
        json=payload2,
        headers={"Authorization": f"Bearer {planner_token}"},
    )
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["status"] == "already_ingested"
    assert data2["batch_id"] == batch_id_1
    assert data2["checksum"] == checksum_1
    assert "already been ingested" in data2["message"]

    from supplypulse.db import get_connection
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM dwh.erp_ingestion_registry WHERE batch_id = %s", (batch_id_1,))
            cur.execute("DELETE FROM dwh.dim_supplier WHERE supplier_id = %s", (sup_id,))
        conn.commit()
    finally:
        conn.close()


def test_webhook_concurrent_inflight_conflict(batch_webhook):
    """Verify that concurrent duplicate requests for the same payload are rejected with 409 Conflict."""
    import hashlib
    import json

    from fastapi.testclient import TestClient

    import supplypulse.api.main as api_main
    from supplypulse.api.main import app
    from supplypulse.auth import create_access_token

    client = TestClient(app)
    planner_token = create_access_token("bob_planner", "planner")

    payload = [{"supplier_id": "SUP-CONFLICT-1", "supplier_name": "Conflict Supplier"}]
    canonical_payload = {
        "entity_type": "suppliers",
        "records": payload,
    }
    payload_bytes = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    checksum = hashlib.sha256(payload_bytes).hexdigest()

    inflight_key = ("suppliers", checksum)
    # Simulate an active in-flight processing for this (entity_type, checksum)
    with api_main._inflight_lock:
        api_main._inflight_webhooks.add(inflight_key)

    try:
        resp = client.post(
            "/v1/ingest/erp/suppliers",
            json=payload,
            headers={"Authorization": f"Bearer {planner_token}"},
        )
        assert resp.status_code == 409
        assert "Concurrent ingestion" in resp.json()["detail"]
    finally:
        with api_main._inflight_lock:
            api_main._inflight_webhooks.discard(inflight_key)


def test_webhook_cross_entity_idempotency_isolation(db_ready, batch_webhook):
    """Verify that identical record payloads across different entity types are isolated and not blocked by cross-entity idempotency."""
    import uuid

    from fastapi.testclient import TestClient

    from supplypulse.api.main import app
    from supplypulse.auth import create_access_token
    from supplypulse.db import get_connection

    # Seed required reference dimensions so order insertion succeeds
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO dwh.dim_component (component_id, component_name, category, criticality, unit_cost)
                VALUES ('CMP_TEST_DUAL', 'Dual Test Component', 'Electronics', 'A', 10.0)
                ON CONFLICT (component_id) DO NOTHING;
                INSERT INTO dwh.dim_warehouse (warehouse_id, warehouse_name, country_iso3)
                VALUES ('WH_TEST_DUAL', 'Dual Test Warehouse', 'IND')
                ON CONFLICT (warehouse_id) DO NOTHING;
            """)
        conn.commit()
    finally:
        conn.close()

    client = TestClient(app)
    planner_token = create_access_token("bob_planner", "planner")

    uid = uuid.uuid4().hex[:6]
    # Payload A contains attributes valid for both SupplierEntity and OrderEntity
    payload_a = [{
        "supplier_id": f"SUP_DUAL_{uid}",
        "supplier_name": "Dual Entity Supplier",
        "country_iso3": "IND",
        "order_id": f"ORD_DUAL_{uid}",
        "component_id": "CMP_TEST_DUAL",
        "warehouse_id": "WH_TEST_DUAL",
        "po_date": "2026-11-01",
        "qty_ordered": 50,
        "unit_price": 10.0,
    }]

    # 1. Submit payload A as suppliers -> Success
    resp1 = client.post(
        "/v1/ingest/erp/suppliers",
        json=payload_a,
        headers={"Authorization": f"Bearer {planner_token}"},
    )
    assert resp1.status_code == 200
    data1 = resp1.json()
    assert data1["status"] == "success"
    assert data1["entity_type"] == "suppliers"
    sup_batch_id = data1["batch_id"]

    # 2. Submit identical payload A as suppliers again -> Already ingested
    resp2 = client.post(
        "/v1/ingest/erp/suppliers",
        json=payload_a,
        headers={"Authorization": f"Bearer {planner_token}"},
    )
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["status"] == "already_ingested"
    assert data2["entity_type"] == "suppliers"
    assert data2["batch_id"] == sup_batch_id

    # 3. Submit identical payload A as orders -> Independently processed (NOT blocked as already_ingested by suppliers!)
    resp3 = client.post(
        "/v1/ingest/erp/orders",
        json=payload_a,
        headers={"Authorization": f"Bearer {planner_token}"},
    )
    assert resp3.status_code == 200
    data3 = resp3.json()
    assert data3["status"] == "success"
    assert data3["entity_type"] == "orders"
    ord_batch_id = data3["batch_id"]
    assert ord_batch_id != sup_batch_id

    # 4. Submit payload A as orders again -> Already ingested
    resp4 = client.post(
        "/v1/ingest/erp/orders",
        json=payload_a,
        headers={"Authorization": f"Bearer {planner_token}"},
    )
    assert resp4.status_code == 200
    data4 = resp4.json()
    assert data4["status"] == "already_ingested"
    assert data4["entity_type"] == "orders"
    assert data4["batch_id"] == ord_batch_id


def test_webhook_idempotency_lookup_failure_fails_closed(db_ready, batch_webhook):
    """Verify that if querying the idempotency registry fails, the webhook fails closed (HTTP 500) rather than processing duplicates."""
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    from supplypulse.api.main import app
    from supplypulse.auth import create_access_token

    client = TestClient(app)
    planner_token = create_access_token("bob_planner", "planner")

    with patch("supplypulse.api.main.get_connection", side_effect=RuntimeError("Registry connection pool exhausted")):
        resp = client.post(
            "/v1/ingest/erp/suppliers",
            json=[{"supplier_id": "SUP-FAIL-CLOSED", "supplier_name": "Fail Closed"}],
            headers={"Authorization": f"Bearer {planner_token}"},
        )
        assert resp.status_code == 500
        assert "Database error during idempotency verification" in resp.json()["detail"]




