"""SupplyPulse REST API (FastAPI v1).
Docs at /docs (or /v1/docs).

Read endpoints serve scores, alerts, evidence, forecasts, scenarios, model monitoring,
and real-event backtests computed by the pipeline. Human-in-the-loop write endpoints
(acknowledge, resolve, approve-action) require role-based permissions (viewer, planner,
manager, admin) and audit logs are attributed directly to the authenticated user.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from typing import Any, Generic, Literal, TypeVar

import numpy as np
import pandas as pd
from fastapi import APIRouter, BackgroundTasks, Cookie, Depends, FastAPI, Header, HTTPException, Query, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from supplypulse import __version__
from supplypulse.api.actions import build_router
from supplypulse.api.continuous import router as continuous_router
from supplypulse.api.operations import build_router as build_operations_router
from supplypulse.api.overview import CURRENT_RISK_JOIN
from supplypulse.api.planner_work import build_router as build_planner_work_router
from supplypulse.api.planning import build_router as build_planning_router
from supplypulse.api.proposals import build_router as proposal_router
from supplypulse.api.warehouse_files import build_router as build_warehouse_files_router
from supplypulse.auth import (
    ROLE_HIERARCHY,
    ROLE_PERMISSIONS,
    RoleType,
    UserContext,
    create_access_token,
    get_demo_tokens,
    get_permissions_for_role,
    validate_argon2id_hash,
    verify_access_token,
)
from supplypulse.config import allow_demo_auth, get_settings, validate_security
from supplypulse.db import get_connection, get_engine
from supplypulse.ownership import lock_cases
from supplypulse.risk.prescriptive import PrescriptiveAction, canonical_alert
from supplypulse.streaming import api as stream_api
from supplypulse.users_db import (
    SessionStoreUnavailable,
    activate_user_account,
    approve_access_request,
    complete_password_reset,
    create_session,
    get_user_by_identifier,
    hash_password,  # noqa: F401
    initiate_password_reset,
    is_session_active,
    list_access_requests,
    list_users,
    record_successful_login,
    reject_access_request,
    revoke_session,
    submit_access_request,
    update_user,
    verify_password,
)

log = logging.getLogger("supplypulse.api")
ENG = get_engine()

_inflight_webhooks: set[tuple[str, str]] = set()
_inflight_lock = threading.Lock()

# Thread-safe short-TTL response cache (keyed per engine instance & test isolation)
_api_cache: dict[str, tuple[float, Any]] = {}
_api_cache_lock = threading.Lock()
_report_locks = {"orders": threading.Lock(), "scorecard": threading.Lock()}
_live_reports = {}


def _live_report(key, loader):
    """Share identical portfolio reports only while their committed database revision matches."""
    with _report_locks[key.split("-", 1)[0]]:
        with ENG.connect().execution_options(isolation_level="REPEATABLE READ") as conn, conn.begin():
            revision = conn.execute(text("SELECT count(*), max(transaction_id) FROM serving.live_changes")).one()
            saved = _live_reports.get(key)
            if saved is None or saved[:2] != (id(ENG), tuple(revision)):
                payload = JSONResponse(loader(conn)).body
                saved = (id(ENG), tuple(revision), payload)
                _live_reports[key] = saved
        return Response(content=saved[2], media_type="application/json")


def invalidate_api_cache() -> None:
    """Clear cached read responses after state mutations or pipeline runs."""
    with _api_cache_lock:
        _api_cache.clear()


def _cache_get_or_set(key: str, ttl_seconds: float, loader):
    if get_settings().environment == "production" or stream_api.enabled():
        return loader()  # No replica-local stale cache for operational reads.
    import os
    cache_key = f"{key}:{id(ENG)}:{os.getenv('PYTEST_CURRENT_TEST', '')}"
    now = time.monotonic()
    with _api_cache_lock:
        entry = _api_cache.get(cache_key)
        if entry is not None and (now - entry[0]) < ttl_seconds:
            return entry[1]
    val = loader()
    with _api_cache_lock:
        _api_cache[cache_key] = (time.monotonic(), val)
    return val


# Thread-safe sliding-window login rate limiter & lockout
LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 900.0
LOGIN_LOCKOUT_SECONDS = 300.0
_login_failures: dict[str, list[float]] = {}
_login_lockout_until: dict[str, float] = {}
_login_lock = threading.Lock()


def reset_login_rate_limiter() -> None:
    """Clear in-memory failed login counters (used in isolated tests)."""
    with _login_lock:
        _login_failures.clear()
        _login_lockout_until.clear()


def _audit_auth_event(username: str, action: str, details: dict) -> None:
    """Best-effort security audit logging to serving.audit_log."""
    try:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO serving.audit_log (user_name, action, alert_id, details) VALUES (%s, %s, NULL, %s)",
                    (username or "anonymous", action, json.dumps(details)),
                )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        log.debug("Could not write auth audit event: %s", exc)


def _check_login_rate_limit(username: str) -> str:
    key = (username or "").strip().lower() or "_empty_"
    if get_settings().environment == "production":
        from supplypulse.identity_throttle import throttle
        throttle(key, "check")
        return key
    now = time.monotonic()
    with _login_lock:
        lock_until = _login_lockout_until.get(key, 0.0)
        if now < lock_until:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many failed login attempts. Account temporarily locked; try again later.",
            )
    return key


def _record_login_failure(key: str, reason: str) -> None:
    if get_settings().environment == "production":
        from supplypulse.identity_throttle import throttle
        throttle(key, "fail")
        return
    now = time.monotonic()
    tripped = False
    failures_in_win = 0
    with _login_lock:
        win = [t for t in _login_failures.get(key, []) if (now - t) <= LOGIN_WINDOW_SECONDS]
        win.append(now)
        _login_failures[key] = win
        failures_in_win = len(win)
        if failures_in_win >= LOGIN_MAX_ATTEMPTS:
            _login_lockout_until[key] = now + LOGIN_LOCKOUT_SECONDS
            _login_failures[key] = []
            tripped = True
    if tripped:
        _audit_auth_event(
            key,
            "login_lockout",
            {
                "username": key,
                "failures_in_window": failures_in_win,
                "lockout_seconds": int(LOGIN_LOCKOUT_SECONDS),
                "reason": reason,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Account temporarily locked; try again later.",
        )


def _clear_login_failures(key: str) -> None:
    if get_settings().environment == "production":
        from supplypulse.identity_throttle import throttle
        throttle(key, "clear")
        return
    with _login_lock:
        _login_failures.pop(key, None)
        _login_lockout_until.pop(key, None)


def get_current_user(
    x_api_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    sp_session: str | None = Cookie(default=None),
) -> UserContext:
    """Validate cryptographically signed token or HttpOnly session cookie and extract user identity."""
    import os
    s = get_settings()

    token = x_api_token if isinstance(x_api_token, str) and x_api_token.strip() else None
    if not token and isinstance(authorization, str):
        parts = authorization.split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            token = parts[1]
    if not token and isinstance(sp_session, str) and sp_session.strip():
        token = sp_session.strip()

    if not token:
        if s.environment == "production":
            validate_security(s)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing authentication token. Sign in or pass Authorization: Bearer <token>.",
            )
        # Safe default: fail closed (401) unless running under pytest OR explicitly enabled via ALLOW_DEMO_AUTH=true
        default_demo_auth = "true" if (os.getenv("PYTEST_CURRENT_TEST") or s.environment == "test") else "false"
        allow_demo_auth = os.getenv("ALLOW_DEMO_AUTH", default_demo_auth).lower() in ("true", "1", "yes")
        is_demo_mode = (s.environment in ("demo", "development", "test")) and allow_demo_auth
        if is_demo_mode:
            return verify_access_token(get_demo_tokens()["manager"])

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication token. Authentication is required.",
        )

    ctx = verify_access_token(token)
    if s.environment == "production" and not ctx.session_id:
        raise HTTPException(401, "A revocable login session is required")
    try:
        if ctx.session_id and not is_session_active(ctx.session_id):
            raise HTTPException(401, "Session has been signed out or expired. Please sign in again.")
    except SessionStoreUnavailable as exc:
        raise HTTPException(503, "Identity service unavailable") from exc
    return ctx


def require_role(min_role: RoleType):
    """Legacy coarse role-hierarchy RBAC check."""
    min_level = ROLE_HIERARCHY[min_role]

    def _role_checker(user: UserContext = Depends(get_current_user)) -> UserContext:
        user_level = ROLE_HIERARCHY.get(user.role, 1)
        if user_level < min_level:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Action forbidden: Role '{min_role}' or higher required (current role: '{user.role}').",
            )
        return user

    return _role_checker


def require_permission(permission: str):
    """Explicit granular permission-based RBAC dependency (prevents numeric role leakage)."""
    def _perm_checker(user: UserContext = Depends(get_current_user)) -> UserContext:
        allowed = ROLE_PERMISSIONS.get(user.role, set())
        if permission not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{permission}' required (current role: '{user.role}').",
            )
        return user

    return _perm_checker


# ------------------------------------------------------------------ helpers
def q(sql: str, **params) -> pd.DataFrame:
    try:
        return pd.read_sql(text(sql), ENG, params=params)
    except Exception as exc:
        log.error("Database query failed (%s): %s", sql[:60], exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Database query failed. Contact the operator if the problem persists.",
        ) from exc


def rec(df: pd.DataFrame) -> list[dict]:
    if df.empty:
        return []
    return json.loads(df.to_json(orient="records", date_format="iso"))


def safe(obj):
    """Make any result JSON-safe: numpy types to python, NaN/inf to null, dates to strings."""
    if isinstance(obj, dict):
        return {str(k): safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [safe(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        return None if not np.isfinite(obj) else float(obj)
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if obj is pd.NaT:
        return None
    return str(obj)


def one(df: pd.DataFrame, what: str) -> dict:
    if df.empty:
        raise HTTPException(404, f"{what} not found")
    return rec(df.head(1))[0]


def latest(table: str, col: str = "as_of_date"):
    df = q(f"SELECT max({col}) AS d FROM {table}")
    if df.empty or df.d[0] is None or pd.isna(df.d[0]):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"No pipeline data available in {table}. Run the data pipeline first.",
        )
    return df.d[0]


def scenario_data(offer_point=None):
    from supplypulse.risk.response_options import current_offers
    from supplypulse.risk.scenarios import ScenarioData
    # Even the packaged sample accepts deliveries and warehouse imports.
    # Read one consistent snapshot per run, including changes from other workers.
    with ENG.connect().execution_options(isolation_level="REPEATABLE READ") as tx:
        sd = ScenarioData(tx)
        if offer_point:
            sd.offers = current_offers(tx, sd.asof.date(), *offer_point)
        return sd


# ------------------------------------------------------------------ Pydantic Response Models
T = TypeVar("T")


class HealthResponse(BaseModel):
    status: str = "ok"
    database: str = "up"
    version: str = __version__


class VersionResponse(BaseModel):
    version: str = __version__
    api_version: str = "v1"


class PaginatedResponse(BaseModel, Generic[T]):
    total: int
    page: int
    page_size: int
    count: int
    items: list[T]


class OverviewResponse(BaseModel):
    as_of_date: str
    demo_scope: dict[str, Any] | None = None
    alerts_by_level: list[dict[str, Any]]
    actionable_alerts: int
    stockpoints_with_open_alerts: int
    actionable_supplier_alerts: int
    open_alerts: int = 0
    acknowledged_alerts: int = 0
    snoozed_alerts: int = 0
    active_unresolved_alerts: int = 0
    warehouse_id: str | None = None
    warehouses: list[dict[str, str]]
    avg_supplier_score: float | None
    high_risk_suppliers: int | None
    high_risk_suppliers_among_scored: int | None = None
    suppliers_scored: int
    suppliers_total: int
    supplier_directory_total: int
    stockpoints_scored: int
    stockpoints_below_safety_stock: int | None
    stockpoints_total: int
    high_risk_stockpoints: int | None = None
    otif_30d_pct: float | None = None
    fill_rate_30d_pct: float | None = None
    demand_value_14d_at_high_risk_stockpoints: float | None


class AlertDetailResponse(BaseModel):
    alert_id: int
    entity_type: str
    entity_id: str
    created_at: str
    prev_level: str | None = None
    new_level: str
    score: float
    priority: float
    tti_days: float | None = None
    status: str
    recommended_action: str | None = None
    backup_supplier_id: str | None = None
    warehouse_id: str | None = None
    driver_supplier_id: str | None = None
    confirmed_signals: list[str] | None = None
    resolved_at: str | None = None
    expected_loss: float | None = None
    prescriptive_action_options: list[PrescriptiveAction] | None = None
    assigned_owner: str | None = None


class EvidenceAlert(BaseModel):
    alert_id: int
    entity_type: str
    entity_id: str
    options_unavailable_reason: str | None = None
    prescriptive_action_options: list[PrescriptiveAction]
    model_config = {"extra": "allow"}


class ModelDriver(BaseModel):
    text: str
    feature_value: float | None
    raw_shap: float | None
    explanation_scale: str | None
    evidence_weight: float | None
    contribution: float | None


class EvidenceResponse(BaseModel):
    alert: EvidenceAlert
    summary: str | None
    events: list[dict[str, Any]]
    drivers: list[ModelDriver]
    counterfactual: dict[str, Any] | None
    order_observation: dict[str, Any] | None = None


class HumanAction(BaseModel):
    confirm: bool = Field(description="must be true: operator confirmation in the UI")
    user: str | None = Field(default=None, description="optional operator name (defaults to authenticated user)")
    note: str | None = None


class ApproveAction(HumanAction):
    estimate_id: str | None = None
    decision: Literal["approve", "reject"]
    action_type: str | None = None


class SnoozeAction(HumanAction):
    snooze_days: int = Field(7, ge=1, le=30, description="Number of days to snooze alert")


class BulkAcknowledgeAction(HumanAction):
    alert_ids: list[int] = Field(..., min_length=1, max_length=500)


class ScenarioRequest(BaseModel):
    scope: Literal["supplier", "component", "region"] = "supplier"
    supplier_id: str | None = None
    component_id: str | None = None
    warehouse_id: str | None = None
    region_filter: str | None = None
    criticality_filter: str | None = None
    delay_days: float = Field(0, ge=0, le=90)
    outage_days: float = Field(0, ge=0, le=90)
    demand_change_pct: float = Field(0, ge=-80, le=300)
    expedite_days: float = Field(0, ge=0, le=60)
    buffer_days: float = Field(0, ge=0, le=60)
    bridge_days: float = Field(0, ge=0, le=60)
    bridge_lead_days: float = Field(12, ge=1, le=60)
    n_sims: int = Field(800, ge=100, le=5000)
    include_comparison: bool = False
    save: bool = False
    user: str = "api"


class NetworkDelayRequest(BaseModel):
    supplier_id: str = Field(min_length=1, max_length=128)
    delay_days: int = Field(default=14, ge=0, le=90)


class PortfolioRequest(BaseModel):
    budget_inr: Decimal = Field(ge=0, le=10**12, decimal_places=2, allow_inf_nan=False)
    delay_days: int = Field(default=14, ge=0, le=90)


class ComparisonRequest(ScenarioRequest):
    compare_offers: bool = False
    budget_inr: float | None = Field(None, ge=0, le=1e15, allow_inf_nan=False)
    response_cost_inr: float | None = Field(
        None, ge=0, le=1e15, allow_inf_nan=False, description="Incremental cost in INR for the entire response."
    )


class MCRequest(ScenarioRequest):
    component_id: str
    warehouse_id: str


class CompareScenariosRequest(BaseModel):
    scenario_names: list[str] = Field(
        default=["suez_red_sea_closure", "shanghai_port_strike", "2x_demand_surge", "supplier_bankruptcy"]
    )
    supplier_id: str | None = None
    component_id: str | None = None


class PipelineTrigger(BaseModel):
    steps: list[str] = ["score", "alerts", "summary"]


# ------------------------------------------------------------------ Create Routers & App
system_router = APIRouter()
public_router = APIRouter()
v1_router = APIRouter(dependencies=[Depends(get_current_user)])


# ------------------------------------------------------------------ System Endpoints (Public)
@system_router.get("/health", response_model=HealthResponse)
def health():
    try:
        q("SELECT 1")
        return HealthResponse(status="ok", database="up", version=__version__)
    except Exception as exc:
        raise HTTPException(503, "Database unavailable") from exc


@system_router.get("/live")
def liveness():
    """Process liveness is independent of database and pipeline availability."""
    return {"status": "ok", "version": __version__}


@system_router.get("/ready")
def readiness():
    """Require usable pipeline outputs before routing analytical traffic."""
    import os
    strict = os.getenv("READINESS_STRICT", "true" if get_settings().environment == "production" else "false")
    if strict.lower() == "true":
        from supplypulse.readiness import operational_readiness
        result = operational_readiness(ENG)
        return JSONResponse(result, status_code=200 if result["status"] == "ready" else 503)
    try:
        result = q("SELECT EXISTS (SELECT 1 FROM serving.risk_scores_supplier) AS suppliers, "
                   "EXISTS (SELECT 1 FROM serving.risk_scores_stockpoint) AS stockpoints")
        if result.empty or not bool(result.iloc[0].suppliers) or not bool(result.iloc[0].stockpoints):
            raise HTTPException(503, "Pipeline outputs are not ready")
    except HTTPException as exc:
        if exc.detail == "Pipeline outputs are not ready":
            raise
        raise HTTPException(503, "Pipeline outputs are unavailable") from exc
    return {"status": "ready", "version": __version__,
            "mode": "simulated_factory" if stream_api.factory_mode() else "historical_demo_outputs"}


@system_router.get("/version", response_model=VersionResponse)
def version():
    return VersionResponse(version=__version__, api_version="v1")


class LoginRequest(BaseModel):
    username: str
    password: str | None = None
    role: RoleType | None = None


class AccessRequestCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    work_email: str = Field(min_length=5, max_length=160)
    company: str = Field(default="SupplyPulse Enterprise", min_length=2, max_length=120)
    department: str = Field(min_length=2, max_length=120)
    requested_role: Literal["viewer", "planner", "manager"] = "planner"
    reason: str = Field(min_length=5, max_length=1000)


class AccessRequestApprove(BaseModel):
    assigned_role: Literal["viewer", "planner", "manager", "admin"]
    review_note: str | None = None


class AccessRequestReject(BaseModel):
    review_note: str | None = "Declined by administrator"


class ActivateAccountRequest(BaseModel):
    work_email: str
    activation_token: str
    new_password: str = Field(min_length=8, max_length=128)


class ForgotPasswordRequest(BaseModel):
    work_email: str


class ResetPasswordRequest(BaseModel):
    work_email: str
    reset_token: str
    new_password: str = Field(min_length=8, max_length=128)


class AdminUserUpdate(BaseModel):
    role: Literal["viewer", "planner", "manager", "admin"] | None = None
    status: Literal["active", "disabled", "pending_activation"] | None = None


def _cred_hash(username: str, secret: str) -> str:
    import hashlib
    return hashlib.sha256(f"sp_identity_salt_{username}:{secret}".encode()).hexdigest()


DEFAULT_TRUSTED_USERS: dict[str, dict[str, Any]] = {
    "admin": {"role": "admin", "department": "Operations Leadership"},
    "manager": {"role": "manager", "department": "Procurement Management"},
    "planner": {"role": "planner", "department": "Supply Chain Planning"},
    "viewer": {"role": "viewer", "department": "Logistics Analyst"},
    "demo_planner": {"role": "planner", "department": "Planning"},
    "Arun": {"role": "admin", "department": "Operations Leadership"},
}


def load_trusted_users() -> dict[str, dict[str, Any]]:
    """Load user credentials and directory roles from external configuration or environment.

    In production: Never uses embedded plaintext credentials; strictly requires SUPPLYPULSE_USERS_JSON
    with explicit user directory and Argon2id salted password hashes.
    """
    import os
    s = get_settings()
    custom_users_json = os.getenv("SUPPLYPULSE_USERS_JSON")
    if s.environment != "production" and custom_users_json and custom_users_json.strip():
        try:
            parsed = json.loads(custom_users_json)
            if not isinstance(parsed, dict) or not parsed:
                raise ValueError("SUPPLYPULSE_USERS_JSON must be a non-empty dictionary.")
            authorized_roles = {"viewer", "planner", "service", "manager", "admin"}
            for uname, rec in parsed.items():
                if not isinstance(rec, dict):
                    raise ValueError(f"Malformed user profile for '{uname}': must be a JSON object.")
                role = rec.get("role")
                if role not in authorized_roles:
                    raise ValueError(f"Invalid role '{role}' for user '{uname}'. Must be one of {authorized_roles}.")
                cred_hash = rec.get("cred_hash")
                if not cred_hash or not isinstance(cred_hash, str):
                    raise ValueError(f"Missing Argon2id password hash for user '{uname}'.")
                validate_argon2id_hash(cred_hash)
            return parsed
        except Exception as exc:
            log.error("Failed to parse SUPPLYPULSE_USERS_JSON: %s", exc)
            if s.environment == "production":
                raise RuntimeError(f"Invalid SUPPLYPULSE_USERS_JSON configuration in production: {exc}") from exc

    if s.environment == "production":
        raise RuntimeError(
            "SUPPLYPULSE_USERS_JSON must be set in production environment with explicit user directory. "
            "Embedded default demo accounts are strictly prohibited in production."
        )

    return {k: v.copy() for k, v in DEFAULT_TRUSTED_USERS.items()}


@public_router.get("/auth/tokens", deprecated=True)
def list_demo_tokens():
    """List pre-signed demo tokens (disabled unless ALLOW_DEMO_AUTH=true in non-production)."""
    if not allow_demo_auth():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Demo token listing disabled. Authenticate individually via POST /v1/auth/login.",
        )
    return {
        "tokens": get_demo_tokens(),
        "warning": "Endpoint deprecated. Use POST /v1/auth/login to authenticate individual employee credentials.",
    }


@public_router.post("/auth/login")
def login(body: LoginRequest, response: Response = None):
    """Authenticate employee credentials or machine service identity with rate-limiting and uniform error responses."""
    import os
    s = get_settings()
    rate_key = _check_login_rate_limit(body.username)

    # 1. Machine-to-machine dedicated service identity
    if body.username in ("service_account", "service"):
        if s.environment == "production" or body.password:
            expected_secret = s.api_token or os.getenv("API_TOKEN", "")
            if not body.password or not expected_secret or not hmac.compare_digest(body.password, expected_secret):
                _record_login_failure(rate_key, "invalid_service_credentials")
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials.")
            _clear_login_failures(rate_key)
            sid = create_session(None, body.username, "service", ttl_seconds=86400)
            token = create_access_token(user=body.username, role="service", expires_in_seconds=86400, session_id=sid)
            return {
                "access_token": token,
                "token_type": "bearer",
                "user": body.username,
                "role": "service",
                "permissions": get_permissions_for_role("service"),
                "department": "Automated Service Worker",
                "expires_in": 86400,
            }

    # 2. Explicit SUPPLYPULSE_USERS_JSON directory (production & deterministic directory tests)
    custom_users_json = os.getenv("SUPPLYPULSE_USERS_JSON")
    if s.environment != "production" and custom_users_json and custom_users_json.strip():
        trusted_users = load_trusted_users()
        user_record = trusted_users.get(body.username)
        cred_hash = user_record.get("cred_hash") if user_record else None
        if not user_record or not body.password or not cred_hash or not verify_password(cred_hash, body.password):
            _record_login_failure(rate_key, "invalid_directory_credentials")
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials.")
        authorized_role = user_record.get("role", "viewer")
        if body.role and ROLE_HIERARCHY.get(body.role, 1) > ROLE_HIERARCHY.get(authorized_role, 1):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Requested role '{body.role}' exceeds authorized role '{authorized_role}' for '{body.username}'.",
            )
        _clear_login_failures(rate_key)
        token = create_access_token(
            user=body.username,
            role=authorized_role,
            expires_in_seconds=86400,
            session_id=create_session(None, body.username, authorized_role),
            department=user_record.get("department", "Supply Chain Operations"),
        )
        if response is not None:
            response.set_cookie(
                key="sp_session",
                value=token,
                httponly=True,
                samesite="lax",
                secure=(s.environment == "production"),
                max_age=86400,
            )
        return {
            "access_token": token,
            "token_type": "bearer",
            "user": body.username,
            "role": authorized_role,
            "permissions": get_permissions_for_role(authorized_role),
            "department": user_record.get("department", "Supply Chain Operations"),
            "expires_in": 86400,
        }

    # If production without SUPPLYPULSE_USERS_JSON configured, validate_security/load_trusted_users fails loudly
    if s.environment == "production":
        validate_security(s)

    # 3. Database-backed employee directory (dwh.users): strictly enforces password & admin-assigned role
    db_user = get_user_by_identifier(body.username)
    if not db_user:
        _record_login_failure(rate_key, "invalid_credentials")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials.",
        )
    if db_user["status"] == "pending_activation":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is pending activation. Complete account setup on /activate first.",
        )
    if db_user["status"] == "disabled":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account has been disabled by an administrator.",
        )
    if not body.password or not verify_password(db_user.get("password_hash") or "", body.password):
        _record_login_failure(rate_key, "invalid_credentials")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials.",
        )

    effective_role = db_user["role"]
    if body.role and body.role != effective_role:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Role selection is restricted; system-assigned role is '{effective_role}'.",
        )

    _clear_login_failures(rate_key)
    session_id = create_session(db_user["user_id"], db_user["username"], effective_role, ttl_seconds=86400)
    record_successful_login(db_user["user_id"])
    token = create_access_token(
        user=db_user["username"],
        role=effective_role,
        expires_in_seconds=86400,
        email=db_user["work_email"],
        full_name=db_user["full_name"],
        department=db_user["department"],
        session_id=session_id,
    )
    if response is not None:
        response.set_cookie(
            key="sp_session",
            value=token,
            httponly=True,
            samesite="lax",
            secure=(s.environment == "production"),
            max_age=86400,
        )
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": db_user["username"],
        "email": db_user["work_email"],
        "full_name": db_user["full_name"],
        "role": effective_role,
        "permissions": get_permissions_for_role(effective_role),
        "department": db_user["department"],
        "session_id": session_id,
        "expires_in": 86400,
    }


@public_router.post("/auth/logout")
def logout(
    response: Response = None,
    x_api_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
    sp_session: str | None = Cookie(default=None),
):
    """Revoke server-side session and clear HttpOnly session cookie."""
    token = x_api_token
    if not token and isinstance(authorization, str) and authorization.lower().startswith("bearer "):
        token = authorization.split(None, 1)[1]
    if not token:
        token = sp_session
    if token:
        try:
            ctx = verify_access_token(token)
            if ctx.session_id:
                revoke_session(ctx.session_id)
        except SessionStoreUnavailable as exc:
            raise HTTPException(503, "Logout could not be persisted; retry when identity service recovers") from exc
        except HTTPException:
            pass
    if response is not None:
        response.delete_cookie("sp_session")
    return {"status": "logged_out"}


@v1_router.get("/auth/me")
def auth_me(auth_user: UserContext = Depends(get_current_user)):
    """Return authenticated employee profile, assigned role, and explicit backend permissions."""
    return {
        "user": auth_user.user,
        "email": auth_user.email,
        "full_name": auth_user.full_name,
        "role": auth_user.role,
        "department": auth_user.department,
        "permissions": auth_user.permissions or get_permissions_for_role(auth_user.role),
        "session_id": auth_user.session_id,
    }


@public_router.post("/auth/request-access")
def request_access(body: AccessRequestCreate):
    """Submit an employee access request for administrator approval."""
    try:
        res = submit_access_request(
            full_name=body.full_name,
            work_email=body.work_email,
            company=body.company,
            department=body.department,
            requested_role=body.requested_role,
            reason=body.reason,
        )
        return res
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@public_router.post("/auth/activate")
def activate_account(body: ActivateAccountRequest):
    """Activate an approved employee account with one-time token and personal password."""
    try:
        return activate_user_account(body.work_email, body.activation_token, body.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@public_router.post("/auth/forgot-password")
def forgot_password(body: ForgotPasswordRequest):
    return initiate_password_reset(body.work_email)


@public_router.post("/auth/reset-password")
def reset_password(body: ResetPasswordRequest):
    try:
        return complete_password_reset(body.work_email, body.reset_token, body.new_password)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


# ------------------------------------------------------------------ Admin Access & Employee Management
@v1_router.get("/admin/access-requests")
def admin_list_requests(
    status_filter: str | None = Query(default=None, alias="status"),
    auth_user: UserContext = Depends(require_permission("users.manage")),
):
    return {"requests": list_access_requests(status_filter)}


@v1_router.post("/admin/access-requests/{request_id}/approve")
def admin_approve_request(
    request_id: int,
    body: AccessRequestApprove,
    auth_user: UserContext = Depends(require_permission("users.manage")),
):
    try:
        res = approve_access_request(
            request_id=request_id,
            assigned_role=body.assigned_role,
            reviewed_by=f"{auth_user.user} ({auth_user.role})",
            review_note=body.review_note,
        )
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                _audit(cur, f"{auth_user.user} ({auth_user.role})", "approve_access_request", None,
                       {"request_id": request_id, "work_email": res["work_email"], "assigned_role": body.assigned_role})
            conn.commit()
        finally:
            conn.close()
        return res
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@v1_router.post("/admin/access-requests/{request_id}/reject")
def admin_reject_request(
    request_id: int,
    body: AccessRequestReject,
    auth_user: UserContext = Depends(require_permission("users.manage")),
):
    try:
        res = reject_access_request(
            request_id=request_id,
            reviewed_by=f"{auth_user.user} ({auth_user.role})",
            review_note=body.review_note,
        )
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                _audit(cur, f"{auth_user.user} ({auth_user.role})", "reject_access_request", None,
                       {"request_id": request_id, "work_email": res["work_email"], "note": body.review_note})
            conn.commit()
        finally:
            conn.close()
        return res
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@v1_router.get("/admin/users")
def admin_list_users(auth_user: UserContext = Depends(require_permission("users.manage"))):
    return {"users": list_users()}


@v1_router.patch("/admin/users/{user_id}")
def admin_update_user(
    user_id: int,
    body: AdminUserUpdate,
    auth_user: UserContext = Depends(require_permission("users.manage")),
):
    try:
        res = update_user(user_id=user_id, role=body.role, status=body.status)
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                _audit(cur, f"{auth_user.user} ({auth_user.role})", "update_employee_access", None,
                       {"target_user_id": user_id, "new_role": res["role"], "new_status": res["status"]})
            conn.commit()
        finally:
            conn.close()
        return res
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ------------------------------------------------------------------ Operational ERP Ingestion Webhook
@v1_router.post("/ingest/erp/{entity_type}")
def ingest_erp_webhook(
    entity_type: Literal["suppliers", "orders", "shipments", "inventory", "demand"],
    records: list[dict[str, Any]],
    auth_user: UserContext = Depends(require_permission("erp.ingest")),
):
    """Operational ERP ingestion webhook connector accepting validated entity batches with idempotency and audit registry."""
    from supplypulse.ingestion.erp_loader import ERPLoader, record_registry_entry
    from supplypulse.streaming.erp import active

    if active():
        import csv
        import io

        from supplypulse.api.warehouse_files import CsvFile, import_batch
        if not records or len(records)>5000 or any(not r or any(isinstance(v,(dict,list)) for v in r.values()) for r in records):
            raise HTTPException(422,"Send 1–5,000 flat ERP records.")
        buf=io.StringIO()
        writer=csv.DictWriter(buf,fieldnames=sorted(set().union(*(r.keys() for r in records))),lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)
        content=buf.getvalue()
        if len(content)>2_000_000:
            raise HTTPException(413,"ERP batch exceeds the upload limit.")
        result=import_batch(entity_type,"save",CsvFile(name=f"webhook_{entity_type}.csv",content=content),
                            auth_user,invalidate_api_cache)
        if result["status"]=="invalid":
            raise HTTPException(422,result["errors"])
        return dict(status="success" if result["status"]=="imported" else "duplicate",entity_type=entity_type,
                    total_received=len(records),upserted_count=result["added"]+result["updated"],
                    duplicate_count=result["duplicates"],rejected_count=0,failed_db_writes=0,errors=[],
                    batch_id=result["batch_id"],checksum=hashlib.sha256((entity_type+"\n"+content).encode()).hexdigest())

    canonical_payload = {
        "entity_type": entity_type,
        "records": records,
    }
    raw_payload_bytes = json.dumps(
        canonical_payload,
        sort_keys=True,
        separators=(",", ":"),
        default=str
    ).encode("utf-8")
    checksum = hashlib.sha256(raw_payload_bytes).hexdigest()

    inflight_key = (entity_type, checksum)
    with _inflight_lock:
        if inflight_key in _inflight_webhooks:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Concurrent ingestion for {entity_type} payload with checksum '{checksum}' is already in progress.",
            )
        _inflight_webhooks.add(inflight_key)

    lock_conn = None
    try:
        if get_settings().environment == "production":
            lock_conn = get_connection()
            with lock_conn.cursor() as lock_cur:
                lock_cur.execute("SELECT pg_try_advisory_lock(%s)", (int(checksum[:16], 16) - 2**63,))
                if not lock_cur.fetchone()[0]:
                    raise HTTPException(409, "Identical ingestion is already in progress")
        # Check if identical payload has already been ingested successfully (deterministic idempotency)
        try:
            chk_conn = get_connection()
            try:
                with chk_conn.cursor() as cur:
                    cur.execute("""
                        SELECT batch_id, row_count, valid_count, rejected_count, ingested_at
                        FROM dwh.erp_ingestion_registry
                        WHERE file_checksum = %s
                          AND entity_type = %s
                          AND status = 'SUCCESS'
                        ORDER BY ingested_at DESC LIMIT 1
                    """, (checksum, entity_type))
                    row = cur.fetchone()
                    if row:
                        existing_batch_id, existing_total, existing_valid, existing_rejected, existing_time = row
                        return {
                            "status": "already_ingested",
                            "entity_type": entity_type,
                            "total_received": existing_total,
                            "upserted_count": existing_valid,
                            "duplicate_count": existing_total,
                            "rejected_count": existing_rejected,
                            "failed_db_writes": 0,
                            "errors": [],
                            "batch_id": existing_batch_id,
                            "checksum": checksum,
                            "ingested_at": existing_time.isoformat() if existing_time else None,
                            "message": "Payload with identical checksum has already been ingested successfully.",
                        }
            finally:
                chk_conn.close()
        except HTTPException:
            raise
        except Exception as chk_err:
            log.error("Failed to query duplicate registry for webhook (%s): %s", entity_type, chk_err)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Database error during idempotency verification for {entity_type}: {chk_err}",
            ) from chk_err

        loader = ERPLoader(source_system=f"api_webhook_{auth_user.user}")
        try:
            clean_df, result = loader.ingest_records(entity_type, records, upsert_to_db=True)
        except Exception as exc:
            err_str = str(exc)[:500]
            log.error("Webhook ingestion exception for %s: %s", entity_type, exc)
            # Record failure into erp_ingestion_registry using independent transaction
            reg_fail_ok = record_registry_entry(
                file_name=f"webhook_{entity_type}_{loader.batch_id}.json",
                file_checksum=checksum,
                entity_type=entity_type,
                source_system=f"api_webhook_{auth_user.user}",
                batch_id=loader.batch_id,
                row_count=len(records),
                valid_count=0,
                rejected_count=0,
                status="FAILED",
                error_message=f"Database write error: {err_str}",
            )
            if not reg_fail_ok:
                log.critical(
                    "CRITICAL UNRESOLVED AUDIT FAILURE: Failed to record FAILED status in registry for batch %s (checksum %s)",
                    loader.batch_id, checksum
                )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="ERP ingestion failed; contact the operator with the request timestamp",
            ) from exc

        # Determine status and error message
        ingest_status = "SUCCESS" if (result.failed_db_writes == 0 and result.is_valid) else "FAILED"
        err_msg = "; ".join(result.errors)[:500] if result.errors else None

        # Cryptographically record webhook ingestion batch in erp_ingestion_registry
        reg_ok = record_registry_entry(
            file_name=f"webhook_{entity_type}_{result.batch_id}.json",
            file_checksum=checksum,
            entity_type=entity_type,
            source_system=f"api_webhook_{auth_user.user}",
            batch_id=result.batch_id,
            row_count=result.total_received,
            valid_count=result.valid_count,
            rejected_count=result.rejected_count,
            status=ingest_status,
            error_message=err_msg,
        )

        if not reg_ok:
            log.critical(
                "CRITICAL UNRESOLVED AUDIT FAILURE: Could not record registry entry in dwh.erp_ingestion_registry for batch %s",
                result.batch_id
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Ingestion audit error: Failed to record cryptographic audit entry in dwh.erp_ingestion_registry for batch '{result.batch_id}'. Ingestion was not acknowledged.",
            )

        return {
            "status": "success" if result.is_valid else "warning",
            "entity_type": result.entity_type,
            "total_received": result.total_received,
            "upserted_count": result.upserted_count,
            "duplicate_count": result.duplicate_count,
            "rejected_count": result.rejected_count,
            "failed_db_writes": result.failed_db_writes,
            "errors": result.errors,
            "batch_id": result.batch_id,
            "checksum": checksum,
        }
    finally:
        if lock_conn is not None:
            lock_conn.close()
        with _inflight_lock:
            _inflight_webhooks.discard(inflight_key)


@v1_router.get("/methodology")
def methodology(auth_user: UserContext = Depends(require_permission("dashboard.read"))):
    from supplypulse.risk.scoring import get_supplier_rule_weights
    return {"supplier_rule_weights": get_supplier_rule_weights()}


@v1_router.get("/overview", response_model=OverviewResponse)
def overview(warehouse_id: str | None = None, refresh: bool = False,
             auth_user: UserContext = Depends(require_permission("dashboard.read"))):
    from supplypulse.api.overview import overview_metrics

    def compute():
        snapshot = latest("dwh.fact_inventory_daily", "date")
        return OverviewResponse(**overview_metrics(q, rec, snapshot, warehouse_id or None))

    return _cache_get_or_set(f"overview:{warehouse_id or ''}", 0 if refresh else 15.0, compute)


# ------------------------------------------------------------------ Suppliers
@v1_router.get("/overview/stockpoints")
def at_risk_stockpoints(warehouse_id: str | None = None, as_of: date | None = None,
                        auth_user: UserContext = Depends(require_permission("dashboard.read"))):
    day = as_of or latest("dwh.fact_inventory_daily", "date")
    rows = q("""SELECT r.component_id,c.component_name,r.warehouse_id,r.score,r.level,a.alert_id,a.status
        FROM dwh.fact_inventory_daily i JOIN serving.risk_scores_stockpoint r
          ON (i.component_id,i.warehouse_id,i.date)=(r.component_id,r.warehouse_id,r.as_of_date)
        LEFT JOIN dwh.dim_component c ON c.component_id=r.component_id
        LEFT JOIN LATERAL (SELECT alert_id,status FROM serving.alerts
            WHERE entity_type='component' AND entity_id=r.component_id AND warehouse_id=r.warehouse_id
            AND NOT is_shadow AND as_of_date<=:d ORDER BY (status='open') DESC,as_of_date DESC,alert_id DESC LIMIT 1) a ON true
        WHERE i.date=:d AND r.level IN ('high','critical') AND (CAST(:w AS text) IS NULL OR i.warehouse_id=:w)
        ORDER BY r.score DESC,r.component_id,r.warehouse_id""",
        d=day, w=warehouse_id)
    from supplypulse.risk.alerts import AlertParams
    return {"items":rec(rows),"threshold":AlertParams.from_settings().raise_score}


@v1_router.get("/suppliers")
def suppliers(
    response: Response,
    level: str | None = None,
    min_score: float = 0.0,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    limit: int | None = Query(None, le=500),
    offset: int | None = None,
    auth_user: UserContext = Depends(require_permission("suppliers.read")),
):
    actual_limit = limit if limit is not None else page_size
    actual_offset = offset if offset is not None else (page - 1) * actual_limit

    d = latest("serving.risk_scores_supplier")
    total_count_df = q(
        "SELECT count(*) as cnt FROM serving.risk_scores_supplier r "
        "WHERE r.as_of_date=:d AND r.score>=:m AND (CAST(:lv AS text) IS NULL OR r.level=:lv)",
        d=d, m=min_score, lv=level,
    )
    total_count = int(total_count_df.cnt[0]) if not total_count_df.empty else 0

    df = q("""SELECT r.supplier_id, s.supplier_name, s.country_iso3, s.region, s.tier, s.category, s.lat, s.lon,
                     r.score, r.level, r.reliability_sub, r.leadtime_sub, r.inventory_sub, r.financial_sub,
                     r.weather_sub, r.country_sub, r.event_sub, r.port_sub, r.dependency_sub,
                     r.ml_disruption_prob, r.anomaly_score,
                     r.score - coalesce(p.score, r.score) AS change_7d
              FROM serving.risk_scores_supplier r JOIN dwh.dim_supplier s USING (supplier_id)
              LEFT JOIN serving.risk_scores_supplier p ON p.supplier_id=r.supplier_id AND p.as_of_date=r.as_of_date-7
              WHERE r.as_of_date=:d AND r.score>=:m AND (CAST(:lv AS text) IS NULL OR r.level=:lv)
              ORDER BY r.score DESC, r.supplier_id LIMIT :n OFFSET :o""",
           d=d, m=min_score, lv=level, n=actual_limit, o=actual_offset)

    response.headers["X-Total-Count"] = str(total_count)
    response.headers["X-Page"] = str(page)
    response.headers["X-Page-Size"] = str(actual_limit)

    return {
        "as_of_date": str(pd.Timestamp(d).date()),
        "total": total_count,
        "page": page,
        "page_size": actual_limit,
        "suppliers": rec(df),
    }


@v1_router.get("/suppliers/{supplier_id}")
def supplier(supplier_id: str, auth_user: UserContext = Depends(require_permission("suppliers.read"))):
    df = q("""SELECT s.supplier_id, s.supplier_name, s.country_iso3, s.region, s.tier, s.category, s.lat, s.lon,
                     r.score, r.level, r.reliability_sub, r.leadtime_sub, r.inventory_sub, r.financial_sub,
                     r.weather_sub, r.country_sub, r.event_sub, r.port_sub, r.dependency_sub,
                     r.ml_disruption_prob, r.anomaly_score,
                     r.score - coalesce(p.score, r.score) AS change_7d
              FROM dwh.dim_supplier s
              LEFT JOIN serving.risk_scores_supplier r ON r.supplier_id=s.supplier_id
                AND r.as_of_date=(SELECT max(as_of_date) FROM serving.risk_scores_supplier)
              LEFT JOIN serving.risk_scores_supplier p ON p.supplier_id=r.supplier_id AND p.as_of_date=r.as_of_date-7
              WHERE s.supplier_id=:s""", s=supplier_id)
    if df.empty:
        raise HTTPException(404, "supplier not found")
    me = rec(df)[0]
    comps = q("""SELECT sc.component_id, c.component_name, c.criticality, sc.share_pct, sc.contract_lead_time_days
                 FROM dwh.supplier_components sc JOIN dwh.dim_component c USING (component_id)
                 WHERE sc.supplier_id=:s ORDER BY sc.share_pct DESC""", s=supplier_id)
    return {**me, "components": rec(comps)}


@v1_router.get("/suppliers/{supplier_id}/score")
def supplier_score(supplier_id: str, auth_user: UserContext = Depends(require_permission("suppliers.read"))):
    s = supplier(supplier_id, auth_user)
    if s["score"] is None:
        raise HTTPException(404, "supplier score unavailable in the current snapshot")
    return {k: v for k, v in s.items() if k != "components"}


@v1_router.get("/suppliers/{supplier_id}/history")
def supplier_history(supplier_id: str, days: int = Query(180, le=600), auth_user: UserContext = Depends(require_permission("suppliers.read"))):
    df = q("""SELECT as_of_date, score, level, reliability_sub, leadtime_sub, inventory_sub, ml_disruption_prob
              FROM serving.risk_scores_supplier WHERE supplier_id=:s ORDER BY as_of_date DESC LIMIT :n""", s=supplier_id, n=days)
    return {"supplier_id": supplier_id, "history": rec(df.sort_values("as_of_date"))}


@v1_router.get("/leadtime/{supplier_id}")
def leadtime(supplier_id: str, days: int = Query(180, le=600), auth_user: UserContext = Depends(require_permission("suppliers.read"))):
    df = q("""SELECT as_of_date, delay_mean_14d, delay_mean_90d, late_pct_30d, otif_30d, fill_rate_30d,
                     lt_pct_change, lt_slope_30d, lt_cv_30d, consecutive_late
              FROM features.supplier_daily WHERE supplier_id=:s ORDER BY as_of_date DESC LIMIT :n""", s=supplier_id, n=days)
    if df.empty:
        raise HTTPException(404, "supplier not found")
    return {"supplier_id": supplier_id, "series": rec(df.sort_values("as_of_date"))}


# ------------------------------------------------------------------ Components & Inventory
@v1_router.get("/components")
def components(
    response: Response,
    level: str | None = None,
    criticality: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
    limit: int | None = Query(None, le=500),
    offset: int | None = None,
    auth_user: UserContext = Depends(require_permission("components.read")),
):
    actual_limit = limit if limit is not None else page_size
    actual_offset = offset if offset is not None else (page - 1) * actual_limit

    d = latest("serving.risk_scores_component")
    df = q("""SELECT r.component_id, c.component_name, c.category, c.criticality, r.score, r.level, r.ml_disruption_prob,
                     r.tti_days, r.warehouse_id, r.primary_supplier_id
              FROM (SELECT DISTINCT ON (cr.component_id,cr.as_of_date) cr.*, s.warehouse_id, s.primary_supplier_id FROM serving.risk_scores_component cr
                    JOIN serving.risk_scores_stockpoint s ON s.component_id=cr.component_id AND s.as_of_date=cr.as_of_date
                    AND s.score=cr.score WHERE cr.as_of_date=:d
                    ORDER BY cr.component_id,cr.as_of_date,s.warehouse_id) r JOIN dwh.dim_component c USING (component_id)
              WHERE r.as_of_date=:d AND (CAST(:lv AS text) IS NULL OR r.level=:lv)
                AND (CAST(:cr AS text) IS NULL OR c.criticality=:cr)
              ORDER BY r.score DESC, r.component_id LIMIT :n OFFSET :o""",
           d=d, lv=level, cr=criticality, n=actual_limit, o=actual_offset)

    total_df = q("SELECT count(DISTINCT component_id) as cnt FROM serving.risk_scores_component WHERE as_of_date=:d", d=d)
    total_count = int(total_df.cnt[0]) if not total_df.empty else len(df)

    response.headers["X-Total-Count"] = str(total_count)
    return {
        "as_of_date": str(pd.Timestamp(d).date()),
        "total": total_count,
        "page": page,
        "page_size": actual_limit,
        "components": rec(df.drop_duplicates("component_id")),
    }


@v1_router.get("/components/{component_id}/risk")
def component_risk(component_id: str, auth_user: UserContext = Depends(require_permission("components.read"))):
    from supplypulse.risk.receipts import outstanding_receipts

    d = latest("serving.risk_scores_stockpoint")
    sp = q("""SELECT r.warehouse_id, w.warehouse_name, r.score, r.level, r.p_stockout_14d, r.rule_score, r.anomaly_score, r.cover_days,
                     r.primary_supplier_id, f.on_hand, f.safety_stock, f.inv_vs_safety, f.lead_time_planned,
                     f.max_overdue, f.open_qty, f.inbound_14d, r.model_version, r.scoring_run_id, sr.scored_at
              FROM serving.risk_scores_stockpoint r JOIN features.stockpoint_daily f
                ON f.component_id=r.component_id AND f.warehouse_id=r.warehouse_id AND f.as_of_date=r.as_of_date
              LEFT JOIN dwh.dim_warehouse w ON w.warehouse_id=r.warehouse_id
              LEFT JOIN serving.scoring_runs sr ON sr.run_id=r.scoring_run_id
              WHERE r.component_id=:c AND r.as_of_date=:d ORDER BY r.score DESC""", c=component_id, d=d)
    if sp.empty:
        raise HTTPException(404, "component not found")
    hist = q("SELECT as_of_date, score, level, tti_days FROM serving.risk_scores_component WHERE component_id=:c "
             "ORDER BY as_of_date DESC LIMIT 180", c=component_id)
    sources = q("SELECT sc.supplier_id, sc.share_pct, s.score AS supplier_score, s.level AS supplier_level "
                "FROM dwh.supplier_components sc LEFT JOIN serving.risk_scores_supplier s ON s.supplier_id=sc.supplier_id "
                "AND s.as_of_date=:d WHERE sc.component_id=:c", c=component_id, d=d)
    receipts = outstanding_receipts(ENG, d, component_id=component_id)
    return {"component_id": component_id, "as_of_date": str(d), "stockpoints": rec(sp),
            "warehouses": rec(q("SELECT warehouse_id, warehouse_name FROM dwh.dim_warehouse ORDER BY warehouse_name, warehouse_id")),
            "planned_receipts": rec(receipts[["warehouse_id", "order_id", "shipment_id", "promised_date", "outstanding_qty"]]),
            "history": rec(hist.sort_values("as_of_date")),
            "sources": rec(sources)}


@v1_router.get("/components/{component_id}/inventory")
def component_inventory(component_id: str, days: int = Query(120, le=600), auth_user: UserContext = Depends(require_permission("inventory.read"))):
    df = q("""SELECT i.date, i.warehouse_id, i.on_hand, i.on_order, i.safety_stock, i.reorder_point,
                     i.avg_daily_usage, r.score, r.level, f.sm_lt_pct_change
              FROM dwh.fact_inventory_daily i
              LEFT JOIN serving.risk_scores_stockpoint r
                ON (r.component_id,r.warehouse_id,r.as_of_date)=(i.component_id,i.warehouse_id,i.date)
              LEFT JOIN features.stockpoint_daily f
                ON (f.component_id,f.warehouse_id,f.as_of_date)=(i.component_id,i.warehouse_id,i.date)
              WHERE i.component_id=:c AND i.date > (SELECT max(date) FROM dwh.fact_inventory_daily) - :n
              ORDER BY i.warehouse_id, i.date""", c=component_id, n=days)
    if df.empty:
        raise HTTPException(404, "component not found")
    events = q("""SELECT s.shipment_id,o.warehouse_id,s.actual_arrival AS arrival_date
               FROM dwh.fact_shipments s JOIN dwh.fact_orders o USING(order_id)
               WHERE o.component_id=:c AND s.actual_arrival BETWEEN
               (SELECT max(date) FROM dwh.fact_inventory_daily)-:n AND (SELECT max(date) FROM dwh.fact_inventory_daily)
               ORDER BY s.actual_arrival,s.shipment_id""", c=component_id, n=days)
    return {"component_id": component_id, "inventory": rec(df), "arrivals": rec(events)}


@v1_router.get("/components/{component_id}/forecast")
def component_forecast(component_id: str, history_days: int = 90, auth_user: UserContext = Depends(require_permission("inventory.read"))):
    f = q("""SELECT generated_on,forecast_date, yhat, yhat_lower, yhat_upper, model_version FROM serving.forecasts WHERE component_id=:c
             AND generated_on=(SELECT max(generated_on) FROM serving.forecasts WHERE component_id=:c) ORDER BY forecast_date""", c=component_id)
    a = q("""SELECT date, sum(demand_qty) AS demand FROM dwh.fact_demand_daily WHERE component_id=:c
             AND date > (SELECT max(date) FROM dwh.fact_demand_daily) - :n GROUP BY 1 ORDER BY 1""", c=component_id, n=history_days)
    if f.empty:
        raise HTTPException(404, "no forecast for this component")
    m = q("SELECT metrics FROM serving.validation_results WHERE name='demand_forecast'")
    method = f.pop("model_version").iloc[0] if "model_version" in f else None
    return {"component_id": component_id, "forecast": rec(f), "actual": rec(a),
            "forecast_method": method,
            "model_quality": m.metrics[0].get("ensemble") if len(m) else None,
            "baseline_quality": m.metrics[0].get("seasonal_naive") if len(m) else None,
            "scope": "all_warehouses", "generated_on": str(f.generated_on.iloc[0])}


# ------------------------------------------------------------------ Shipments & Orders
@v1_router.get("/shipments/in-transit")
def in_transit(min_score: float = 0, limit: int = Query(100, ge=1, le=1000),
               page: int = Query(1, ge=1), component_id: str | None = None, warehouse_id: str | None = None,
               order_id: str | None = None, auth_user: UserContext = Depends(require_permission("shipments.read"))):
    date = latest("dwh.fact_inventory_daily", "date")
    base = """ FROM serving.risk_scores_shipment r JOIN dwh.fact_shipments s USING (shipment_id)
              JOIN dwh.fact_orders o USING (order_id)
              LEFT JOIN dwh.dim_component c USING(component_id)
              LEFT JOIN dwh.dim_supplier su USING(supplier_id)
              LEFT JOIN dwh.dim_warehouse w ON w.warehouse_id=o.warehouse_id
              LEFT JOIN dwh.dim_carrier ca USING(carrier_id)
              WHERE r.score>=:m AND r.as_of_date=:d AND (s.actual_arrival IS NULL OR s.actual_arrival>r.as_of_date)
              AND (CAST(:cid AS text) IS NULL OR o.component_id=:cid)
              AND (CAST(:wid AS text) IS NULL OR o.warehouse_id=:wid)
              AND (CAST(:oid AS text) IS NULL OR o.order_id=:oid) """
    binds = dict(m=min_score, d=date, cid=component_id, wid=warehouse_id, oid=order_id)
    total = int(q("SELECT count(*) AS n" + base, **binds).n.iloc[0])
    df = q("""SELECT r.shipment_id,o.order_id,o.supplier_id,su.supplier_name,o.component_id,c.component_name,
              o.warehouse_id,w.warehouse_name,s.mode,ca.carrier_name,s.origin_port,s.destination_port,
              s.route_chokepoints::text AS chokepoints,s.ship_date,o.promised_date,s.promised_arrival,s.status,
              o.qty_ordered,r.score,r.level,r.delay_prob,r.as_of_date,
              cardinality(s.route_chokepoints) AS route_crossings,
              CASE WHEN o.promised_date IS NOT NULL THEN greatest(0,r.as_of_date-o.promised_date) END AS po_overdue_days,
              CASE WHEN s.promised_arrival IS NOT NULL THEN greatest(0,r.as_of_date-s.promised_arrival) END AS overdue_days""" + base +
           " ORDER BY r.score DESC,r.shipment_id LIMIT :n OFFSET :off", n=limit, off=(page-1)*limit, **binds)
    return {"shipments": rec(df), "as_of_date": str(date), "total": total, "page": page}


@v1_router.get("/shipments/{shipment_id}/risk")
def shipment_risk(shipment_id: str, auth_user: UserContext = Depends(require_permission("shipments.read"))):
    return one(q("""SELECT r.shipment_id, r.score, r.level, r.delay_prob, o.order_id, o.supplier_id, o.component_id,
                           o.warehouse_id, o.promised_date, r.as_of_date, r.model_version
                    FROM serving.risk_scores_shipment r
                    JOIN dwh.fact_shipments s USING (shipment_id)
                    JOIN dwh.fact_orders o USING (order_id)
                    WHERE r.shipment_id=:s AND r.as_of_date=(SELECT max(date) FROM dwh.fact_inventory_daily)
                      AND (s.actual_arrival IS NULL OR s.actual_arrival>r.as_of_date)""", s=shipment_id),
               "shipment (only in-transit shipments are scored)")


@v1_router.get("/orders/analytics")
def orders_analytics(months: int = Query(12, le=24), auth_user: UserContext = Depends(require_permission("orders.read"))):
    from supplypulse.streaming.erp import active
    if active() and 1 <= months <= 24:
        return _live_report(f"orders-{months}", lambda conn: _orders_report(months, conn))
    return _orders_report(months)


def _orders_report(months, conn=None):
    # Each lot belongs to its receipt month. Legacy single-lot records store received units on the PO.
    receipts = """WITH lots AS (
        SELECT s.*, count(*) OVER (PARTITION BY s.order_id) AS lot_count FROM dwh.fact_shipments s
    ), receipts AS (
        SELECT o.order_id,o.supplier_id,o.component_id,o.qty_ordered,o.unit_price,s.actual_arrival,s.delay_days,
               coalesce(s.qty_received, CASE WHEN s.lot_count=1 THEN o.qty_received END) AS units
        FROM lots s JOIN dwh.fact_orders o USING(order_id)
        WHERE s.actual_arrival BETWEEN (SELECT max(date) FROM dwh.fact_inventory_daily)-:n+1
                                   AND (SELECT max(date) FROM dwh.fact_inventory_daily)
    )"""
    def aggregate(group_key, extra_join="", order_by="1"):
        sql = receipts + f""", orders AS (
            SELECT {group_key} AS bucket,r.order_id,max(r.qty_ordered) AS ordered,max(r.unit_price) AS price,
                   CASE WHEN count(r.units)=count(*) THEN sum(r.units) END AS received,
                   max(r.delay_days) AS delay FROM receipts r {extra_join} GROUP BY 1,2
        ) SELECT bucket,count(*) AS orders,
                 round(100*avg((delay<=1 AND received>=0.98*ordered)::int)::numeric,1) AS otif_pct,
                 round(100*avg((delay>1)::int)::numeric,1) AS late_pct,
                 round(100*sum(received)::numeric/nullif(sum(ordered) FILTER (WHERE received IS NOT NULL),0),1) AS fill_rate_pct,
                 round(avg(delay)::numeric,2) AS avg_delay_days,
                 CASE WHEN count(received)=count(*) THEN round(sum(received*price)::numeric,0) END AS spend
          FROM orders GROUP BY bucket ORDER BY {order_by}"""
        if conn is not None:
            return pd.read_sql(text(sql), conn, params={"n": months * 30})
        return q(sql, n=months * 30)
    monthly = aggregate("date_trunc('month',r.actual_arrival)::date").rename(columns={"bucket":"month"})
    by_sup = aggregate("r.supplier_id", order_by="late_pct DESC NULLS LAST LIMIT 15").rename(columns={"bucket":"supplier_id"})
    by_cat = aggregate("c.category", "JOIN dwh.dim_component c USING(component_id)",
                       order_by="spend DESC NULLS LAST").rename(columns={"bucket":"category"})
    return {"monthly": rec(monthly), "worst_suppliers": rec(by_sup), "spend_by_category": rec(by_cat)}


# ------------------------------------------------------------------ Alerts & Audit (RBAC Enforced)
_snooze_schema_checked = False
_snooze_schema_lock = threading.Lock()


def _ensure_alert_snooze_schema() -> None:
    if get_settings().environment == "production":
        return
    global _snooze_schema_checked
    if _snooze_schema_checked:
        return
    with _snooze_schema_lock:
        if _snooze_schema_checked:
            return
        try:
            conn = get_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute("ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS snoozed_until TIMESTAMP")
                    cur.execute(
                        "DO $$ BEGIN "
                        "ALTER TABLE serving.alerts DROP CONSTRAINT IF EXISTS alerts_status_check; "
                        "ALTER TABLE serving.alerts ADD CONSTRAINT alerts_status_check "
                        "CHECK (status IN ('open', 'acknowledged', 'snoozed', 'resolved')); "
                        "EXCEPTION WHEN OTHERS THEN NULL; END $$;"
                    )
                conn.commit()
            finally:
                conn.close()
        except Exception as exc:
            log.debug("Deferred snooze schema migration check: %s", exc)
        _snooze_schema_checked = True


def _get_alert_or_404(alert_id: int) -> dict:
    return canonical_alert(one(q("SELECT * FROM serving.alerts WHERE alert_id=:a", a=alert_id), "alert"))


@v1_router.get("/alerts")
def alerts(
    response: Response,
    current_as_of: date | None = None,
    include_current: bool = False,
    mine: bool = False,
    status: str | None = None,
    level: str | None = None,
    entity_type: str | None = None,
    entity_id: str | None = None,
    warehouse_id: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=1000),
    limit: int | None = Query(None, le=1000),
    offset: int | None = None,
    auth_user: UserContext = Depends(require_permission("alerts.read")),
):
    _ensure_alert_snooze_schema()
    actual_limit = limit if limit is not None else page_size
    actual_offset = offset if offset is not None else (page - 1) * actual_limit

    snapshot = current_as_of or q("SELECT max(date) d FROM dwh.fact_inventory_daily").d.iloc[0]
    scope = f"""FROM serving.alerts a {CURRENT_RISK_JOIN}
                    WHERE (NOT is_shadow OR CAST(:et AS text)='order') AND (CAST(:st AS text) IS NULL OR status=:st)
                      AND (CAST(:lv AS text) IS NULL OR
                           CASE WHEN status='open' AND NOT is_shadow THEN risk_level ELSE new_level END=:lv)
                      AND (CAST(:et AS text) IS NULL OR entity_type=:et)
                      AND (CAST(:ei AS text) IS NULL OR entity_id=:ei)
                      AND (CAST(:wh AS text) IS NULL OR warehouse_id=:wh)"""
    filters = dict(st=status, lv=level, et=entity_type, ei=entity_id, wh=warehouse_id, risk_day=snapshot)
    if mine:
        scope += " AND a.assigned_owner=:mine"
        filters["mine"] = auth_user.user
    total_df = q("SELECT count(*) as cnt " + scope, **filters)
    total_count = int(total_df.cnt[0]) if not total_df.empty else 0

    df = q(f"""SELECT alert_id, entity_type, entity_id, created_at, prev_level, new_level, score, priority, tti_days, status,
                     risk_level AS current_level, risk_score AS current_score,
                     CASE WHEN status='open' AND NOT is_shadow THEN coalesce(risk_level,'unscored')
                          ELSE new_level END AS display_level,
                     recommended_action, backup_supplier_id, warehouse_id, driver_supplier_id, confirmed_signals,
                     expected_loss, prescriptive_action_options, assigned_owner, resolved_at, snoozed_until,
                     planning_context, is_shadow, review_outcome, as_of_date,
                     CASE WHEN entity_type='supplier' THEN (
                         SELECT json_build_object('days', i.on_hand::float / i.avg_daily_usage,
                             'component_id', i.component_id, 'warehouse_id', i.warehouse_id)
                         FROM dwh.fact_inventory_daily i
                         JOIN dwh.supplier_components sc USING (component_id)
                         WHERE sc.supplier_id=a.entity_id AND i.date=a.as_of_date
                           AND i.on_hand IS NOT NULL AND i.avg_daily_usage>0
                         ORDER BY i.on_hand::float / i.avg_daily_usage, i.component_id, i.warehouse_id LIMIT 1
                     ) END AS supplier_stock_cover,
                     CASE WHEN entity_type='component' THEN (SELECT c.component_name FROM dwh.dim_component c WHERE c.component_id=a.entity_id)
                          WHEN entity_type='supplier' THEN (SELECT s.supplier_name FROM dwh.dim_supplier s WHERE s.supplier_id=a.entity_id)
                     END AS entity_name
              {scope}
              ORDER BY CASE status WHEN 'open' THEN 0 WHEN 'acknowledged' THEN 1 WHEN 'snoozed' THEN 2 ELSE 3 END,
                       CASE WHEN status='open' THEN CASE risk_level
                           WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END END,
                       CASE WHEN status='open' THEN risk_score END DESC NULLS LAST,
                       planning_context->>'action_by' ASC NULLS LAST,
                       CASE new_level WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
                       priority DESC NULLS LAST, created_at DESC, alert_id DESC
              LIMIT :n OFFSET :o""",
           **filters, n=actual_limit, o=actual_offset)

    response.headers["X-Total-Count"] = str(total_count)
    age_reference = date.today() if get_settings().environment == "production" else snapshot
    items = [canonical_alert(item) for item in rec(df)]
    if include_current and current_as_of is None and pd.notna(snapshot):
        current_as_of = pd.Timestamp(snapshot).date()
    if current_as_of:
        from supplypulse.api.overview import attach_current_metrics
        with ENG.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            attach_current_metrics(conn, items, current_as_of, warehouse_id)
    return {
        "total": total_count,
        "page": page,
        "page_size": actual_limit,
        "count": len(df),
        "age_reference": str(age_reference) if pd.notna(age_reference) else None,
        "current_as_of": current_as_of,
        "alerts": safe(items) if current_as_of else items,
    }


@v1_router.get("/alerts/{alert_id}")
def alert(alert_id: int, auth_user: UserContext = Depends(require_permission("alerts.read"))):
    return _get_alert_or_404(alert_id)


@v1_router.get("/alerts/{alert_id}/evidence", response_model=EvidenceResponse)
def evidence(alert_id: int, auth_user: UserContext = Depends(require_permission("evidence.read")), include_current: bool = False):
    a = _get_alert_or_404(alert_id)
    if include_current and a["entity_type"] in ("component", "supplier") and a["status"] != "resolved" and not a.get("is_shadow"):
        from supplypulse.api.overview import attach_current_metrics
        with ENG.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            day = conn.scalar(text("SELECT max(date) FROM dwh.fact_inventory_daily"))
            a["current"] = {}
            if day:
                attach_current_metrics(conn, [a], day, a.get("warehouse_id"))
            a["current"] = safe(a["current"])
            a["current_as_of"] = str(day) if day else None
    ev = q("""SELECT event_time, signal_type, description, value, baseline, change_pct, source, contribution,
                     raw_shap, explanation_scale
              FROM serving.alert_evidence WHERE alert_id=:a ORDER BY event_time, evidence_id""", a=alert_id)
    drivers = ev[ev.signal_type == "model_driver"]
    summ = ev[ev.signal_type == "risk_change"]
    counterfactual = None
    order_observation = None
    if a["entity_type"] == "order":
        observations = q("""SELECT as_of_date, order_id, component_id, warehouse_id, rule_version,
                                   need_by, required_units, units_at_risk, evidence
                            FROM serving.order_warning_observations WHERE alert_id=:aid
                            ORDER BY as_of_date LIMIT 1""", aid=alert_id)
        order_observation = next(iter(rec(observations)), None)

    # Retrieve counterfactual explanation if available
    try:
        from supplypulse.risk.evidence import generate_counterfactual_explanation
        if a["entity_type"] == "component":
            baseline = next((o for o in a["prescriptive_action_options"] if o["action_type"] == "accept_risk"), None)
            inputs = {**a, "p_stockout_14d": baseline["p_after"]} if baseline else a
            counterfactual = generate_counterfactual_explanation(inputs, drivers.to_dict("records"))
    except Exception:
        pass

    if include_current and a.get("status")!="resolved":
        from supplypulse.risk.repricing import priced_alert
        a=priced_alert(dict(a,issued_options=a.get("prescriptive_action_options") or []))
    return {
        "alert": a,
        "summary": summ.description.iloc[0] if len(summ) else None,
        "events": rec(ev[ev.signal_type != "model_driver"]),
        "drivers": [{"text": r["description"], "contribution": r["contribution"], "evidence_weight": r["contribution"],
                     "feature_value": r["value"], "raw_shap": r.get("raw_shap"),
                     "explanation_scale": r.get("explanation_scale")} for r in rec(drivers)],
        "counterfactual": counterfactual,
        "order_observation": order_observation,
    }


def _audit(cur, user: str, action: str, alert_id: int | None, details: dict):
    cur.execute("INSERT INTO serving.audit_log (user_name, action, alert_id, details) VALUES (%s,%s,%s,%s)",
                (user, action, alert_id, json.dumps(details)))


def _change_status(alert_id: int, body: HumanAction, status: str, action: str, auth_user: UserContext):
    if not body.confirm:
        raise HTTPException(400, "confirm must be true: operator confirmation is required")
    _get_alert_or_404(alert_id)
    # Strictly attribute audit entry to cryptographically verified user and role
    audit_user = f"{auth_user.user} ({auth_user.role})"

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            lock_cases(cur, auth_user, [alert_id])
            cur.execute(
                "UPDATE serving.alerts SET status=%s, "
                "resolved_at = CASE WHEN %s='resolved' THEN now() ELSE resolved_at END "
                "WHERE alert_id=%s AND status<>'resolved'", (status, status, alert_id)
            )
            if cur.rowcount==0:
                raise HTTPException(409,"This case has already closed.")
            _audit(cur, audit_user, action, alert_id, {"note": body.note, "new_status": status, "role": auth_user.role, "submitted_name": body.user})
            if status=="resolved":
                cur.execute("SELECT to_regclass('serving.case_updates')")
                if cur.fetchone()[0]:
                    cur.execute("""INSERT INTO serving.case_updates(alert_id,day,kind,message,recipients)
                        SELECT a.alert_id,(SELECT max(date) FROM dwh.fact_inventory_daily),'resolved',
                        'Closed by a user. Review any pending action before proceeding.',
                        array_remove(ARRAY[a.assigned_owner] || ARRAY(SELECT submitted_by FROM serving.mitigation_proposals
                            WHERE alert_id=a.alert_id),NULL) FROM serving.alerts a WHERE a.alert_id=%s""",(alert_id,))
        conn.commit()
    finally:
        conn.close()
    invalidate_api_cache()
    return {"alert_id": alert_id, "status": status, "logged_by": audit_user, "role": auth_user.role}


@v1_router.post("/alerts/bulk-acknowledge")
def bulk_acknowledge(body: BulkAcknowledgeAction, auth_user: UserContext = Depends(require_permission("alerts.acknowledge"))):
    """Acknowledge multiple open alerts atomically in a single operator action."""
    if not body.confirm:
        raise HTTPException(400, "confirm must be true: operator confirmation is required")
    audit_user = f"{auth_user.user} ({auth_user.role})"
    unique_ids = list(dict.fromkeys(int(aid) for aid in body.alert_ids))
    conn = get_connection()
    updated_ids: list[int] = []
    try:
        with conn.cursor() as cur:
            lock_cases(cur, auth_user, unique_ids)
            cur.execute(
                "UPDATE serving.alerts SET status='acknowledged' "
                "WHERE alert_id = ANY(%s) AND status='open' RETURNING alert_id",
                (unique_ids,),
            )
            updated_ids = [int(r[0]) for r in cur.fetchall()]
            for aid in updated_ids:
                _audit(cur, audit_user, "bulk_acknowledge", aid, {"note": body.note, "new_status": "acknowledged", "role": auth_user.role})
        conn.commit()
    finally:
        conn.close()
    invalidate_api_cache()
    return {"acknowledged_count": len(updated_ids), "alert_ids": updated_ids, "logged_by": audit_user, "role": auth_user.role}


@v1_router.post("/alerts/{alert_id}/acknowledge")
def acknowledge(alert_id: int, body: HumanAction, auth_user: UserContext = Depends(require_permission("alerts.acknowledge"))):
    """Acknowledge alert. Requires permission 'alerts.acknowledge'."""
    return _change_status(alert_id, body, "acknowledged", "acknowledge", auth_user)


@v1_router.post("/alerts/{alert_id}/snooze")
def snooze(alert_id: int, body: SnoozeAction, auth_user: UserContext = Depends(require_permission("alerts.acknowledge"))):
    """Temporarily snooze an alert for 1-30 days with full audit trail."""
    if not body.confirm:
        raise HTTPException(400, "confirm must be true: operator confirmation is required")
    _ensure_alert_snooze_schema()
    _get_alert_or_404(alert_id)
    audit_user = f"{auth_user.user} ({auth_user.role})"
    conn = get_connection()
    snoozed_until_val = None
    try:
        with conn.cursor() as cur:
            lock_cases(cur, auth_user, [alert_id])
            cur.execute(
                "UPDATE serving.alerts SET status='snoozed', snoozed_until = now() + make_interval(days => %s) "
                "WHERE alert_id=%s AND status<>'resolved' RETURNING snoozed_until",
                (int(body.snooze_days), alert_id),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(409,"This case has already closed.")
            snoozed_until_val = str(row[0])
            _audit(cur, audit_user, "snooze", alert_id, {"snooze_days": body.snooze_days, "snoozed_until": snoozed_until_val, "note": body.note, "role": auth_user.role})
        conn.commit()
    finally:
        conn.close()
    invalidate_api_cache()
    return {"alert_id": alert_id, "status": "snoozed", "snooze_days": body.snooze_days, "snoozed_until": snoozed_until_val, "logged_by": audit_user, "role": auth_user.role}


@v1_router.post("/alerts/{alert_id}/resolve")
def resolve(alert_id: int, body: HumanAction, auth_user: UserContext = Depends(require_permission("alerts.resolve"))):
    """Resolve alert. Requires permission 'alerts.resolve'."""
    return _change_status(alert_id, body, "resolved", "resolve", auth_user)


@v1_router.post("/alerts/{alert_id}/approve-action")
def approve_action(alert_id: int, body: ApproveAction, auth_user: UserContext = Depends(require_permission("mitigations.approve"))):
    """Approve or reject prescriptive mitigation. Requires permission 'mitigations.approve'."""
    if not body.confirm:
        raise HTTPException(400, "confirm must be true: operator confirmation is required")
    from supplypulse.risk.repricing import priced_alert
    a = priced_alert(_get_alert_or_404(alert_id))
    options = a.get("prescriptive_action_options") or []
    costed = [o for o in options if o.get("estimated_cost") is not None and o.get("feasibility") != "unavailable"]
    if body.action_type is None:
        selected = next((o for o in costed if o["is_recommended"]), None)
    else:
        selected = next((o for o in costed if o["action_type"] == body.action_type), None)
    if selected is None:
        raise HTTPException(422, "Select an available costed option for this alert")
    if (body.decision == "approve" and (selected.get("quote_id") or "").startswith("SIMQ-")
            and selected["action_type"] in {"switch_backup_supplier", "transfer_buffer_stock"}):
        raise HTTPException(409, "Review a planner proposal to reserve shared factory capacity.")
    # Strictly attribute audit entry to cryptographically verified user and role
    audit_user = f"{auth_user.user} ({auth_user.role})"

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            if body.decision=="approve" and a.get("estimate_id"):
                from supplypulse.api.proposals import lock_alert
                if lock_alert(cur,alert_id)=="resolved" or priced_alert(a)["estimate_id"]!=body.estimate_id or body.estimate_id!=a["estimate_id"]:
                    raise HTTPException(409,"Case closed or estimates changed. Review current costs before approval.")
            cur.execute("""INSERT INTO serving.mitigation_actions(alert_id,state) VALUES (%s,%s)
                ON CONFLICT(alert_id) DO UPDATE SET state=EXCLUDED.state,updated_at=now()
                WHERE serving.mitigation_actions.proposal_version=0
                AND serving.mitigation_actions.state IN ('proposed','approved','rejected')""",
                (alert_id, "approved" if body.decision == "approve" else "rejected"))
            if cur.rowcount != 1:
                raise HTTPException(409, "Review the submitted proposal or check the implementation status")
            _audit(cur, audit_user, f"{body.decision}_mitigation", alert_id,
                   {"selected_action": selected, "recommended_action": a.get("recommended_action"), "note": body.note, "role": auth_user.role, "submitted_name": body.user})
        conn.commit()
    finally:
        conn.close()
    return {
        "alert_id": alert_id,
        "decision": body.decision,
        "executed_by_system": False,
        "logged_by": audit_user,
        "role": auth_user.role,
    }


@v1_router.get("/audit")
def audit(limit: int = Query(50, le=500), auth_user: UserContext = Depends(require_permission("audit.read")), alert_id: int | None = None):
    return {
        "audit": rec(
            q(
                "SELECT audit_id, event_time, event_time AS logged_at, user_name, action, alert_id, details "
                "FROM serving.audit_log WHERE (CAST(:aid AS BIGINT) IS NULL OR alert_id=:aid) ORDER BY audit_id DESC LIMIT :n",
                n=limit, aid=alert_id,
            )
        )
    }


@v1_router.get("/alerts/{alert_id}/history")
def alert_history(alert_id: int, auth_user: UserContext = Depends(require_permission("alerts.read"))):
    _get_alert_or_404(alert_id)
    case_access = "audit.read" in ROLE_PERMISSIONS.get(auth_user.role, set())
    actor_filter = "" if case_access else " AND user_name IN (:actor, :actor_with_role)"
    params = {"aid": alert_id}
    if not case_access:
        params.update(actor=auth_user.user, actor_with_role=f"{auth_user.user} ({auth_user.role})")
    rows = q("SELECT event_time,event_time::text AS raw_event_time,"
             "event_time AT TIME ZONE current_setting('TimeZone') AS zoned_event_time,"
             "current_setting('TimeZone') AS database_timezone,user_name,action,details FROM serving.audit_log WHERE alert_id=:aid"
             + actor_filter + " ORDER BY audit_id DESC LIMIT 50", **params)
    return {"scope": "alert" if case_access else "my_decisions", "history": rec(rows)}


@v1_router.get("/timeline/{entity_type}/{entity_id}")
def timeline(entity_type: Literal["component", "supplier"], entity_id: str, days: int = Query(150, le=500), auth_user: UserContext = Depends(require_permission("evidence.read"))):
    if entity_type == "supplier":
        scores = q("SELECT as_of_date, score, level FROM serving.risk_scores_supplier WHERE supplier_id=:e ORDER BY as_of_date DESC LIMIT :n", e=entity_id, n=days)
        metric = q("SELECT as_of_date, delay_mean_14d AS metric, late_pct_30d FROM features.supplier_daily WHERE supplier_id=:e ORDER BY as_of_date DESC LIMIT :n", e=entity_id, n=days)
        metric_name = "average delay, last 14 days (days)"
    else:
        scores = q("SELECT as_of_date, score, level FROM serving.risk_scores_component WHERE component_id=:e ORDER BY as_of_date DESC LIMIT :n", e=entity_id, n=days)
        metric = q("""SELECT as_of_date, min(cover_days) AS metric FROM serving.risk_scores_stockpoint WHERE component_id=:e
                      GROUP BY 1 ORDER BY 1 DESC LIMIT :n""", e=entity_id, n=days)
        metric_name = "lowest days of stock cover"
    if scores.empty:
        raise HTTPException(404, "entity not found")
    al = q("""SELECT alert_id, created_at, prev_level, new_level, score, status FROM serving.alerts
              WHERE entity_type=:t AND entity_id=:e ORDER BY created_at DESC LIMIT 30""", t=entity_type, e=entity_id)
    ev = q("""SELECT e.event_time, e.signal_type, e.description, e.alert_id FROM serving.alert_evidence e
              JOIN serving.alerts a USING (alert_id) WHERE a.entity_type=:t AND a.entity_id=:e
                AND e.signal_type NOT IN ('risk_change','model_driver') ORDER BY e.event_time DESC LIMIT 60""", t=entity_type, e=entity_id)
    return {"entity_type": entity_type, "entity_id": entity_id, "metric_name": metric_name,
            "scores": rec(scores.sort_values("as_of_date")), "metric": rec(metric.sort_values("as_of_date")),
            "alerts": rec(al), "evidence_events": rec(ev)}


# ------------------------------------------------------------------ Executive Scorecard
@v1_router.get("/scorecard")
def scorecard(auth_user: UserContext = Depends(require_permission("scorecard.read"))):
    """Retrieve Supplier Scorecard KPIs and Portfolio Concentration Analytics (OTIF, CV, HHI, Spend at Risk)."""
    from supplypulse.risk.scorecard import compute_supplier_scorecard
    from supplypulse.streaming.erp import active
    if active():
        return _live_report("scorecard", lambda conn: safe(compute_supplier_scorecard(conn)))
    return _cache_get_or_set("scorecard", 30.0, lambda: safe(compute_supplier_scorecard(ENG)))


# ------------------------------------------------------------------ Scenarios & Simulation
@v1_router.get("/scenarios/suppliers")
def scenario_suppliers(auth_user: UserContext = Depends(require_permission("scenarios.run"))):
    """Use exactly the dated receipt balances and stockpoints available to the simulator."""
    from supplypulse.risk.scenarios import SCHEDULE_FIELDS
    sd = scenario_data()
    receipts = sd.orders.dropna(subset=SCHEDULE_FIELDS)
    points = pd.MultiIndex.from_frame(receipts[["component_id", "warehouse_id"]])
    eligible = receipts.loc[points.isin(sd.inv.index) & (receipts.outstanding_qty > 0)]
    return {"as_of_date": str(sd.asof.date()), "supplier_ids": sorted(eligible.supplier_id.unique())}


@v1_router.get("/scenarios/presets")
def scenario_presets(auth_user: UserContext = Depends(require_permission("scenarios.run"))):
    """List available pre-configured disruption scenarios."""
    from supplypulse.risk.scenarios import PRESETS
    return {"presets": {k: v if isinstance(v, dict) else v.__dict__ for k, v in PRESETS.items()}}


@v1_router.post("/scenarios/compare")
def compare_scenarios_endpoint(req: CompareScenariosRequest, auth_user: UserContext = Depends(require_permission("scenarios.run"))):
    """Run side-by-side comparison across multiple disruption scenarios."""
    from supplypulse.risk.scenarios import PRESETS, compare_scenarios
    selected = []
    for name in req.scenario_names:
        if name in PRESETS:
            item = dict(PRESETS[name])
            if "params" in item and isinstance(item["params"], dict):
                item["params"] = dict(item["params"])
                if req.supplier_id and item["params"].get("scope") == "supplier":
                    item["params"]["supplier_id"] = req.supplier_id
                if req.component_id and item["params"].get("scope") == "component":
                    item["params"]["component_id"] = req.component_id
            selected.append(item)
    if not selected:
        raise HTTPException(400, f"No matching presets in {req.scenario_names}. Available: {list(PRESETS.keys())}")
    return safe({"comparison": compare_scenarios(selected, scenario_data())})


@v1_router.post("/simulate")
@v1_router.post("/scenarios/simulate", include_in_schema=False)
def simulate(req: ComparisonRequest, auth_user: UserContext = Depends(require_permission("scenarios.run"))):
    from supplypulse.risk.scenarios import Params, run_scenario
    if req.scope == "supplier" and not req.supplier_id:
        raise HTTPException(422, "supplier_id is required for a supplier scenario")
    if req.scope == "component" and not (req.component_id or req.criticality_filter or req.warehouse_id):
        raise HTTPException(422, "Choose a component, criticality or warehouse for a component scenario")
    d = req.model_dump()
    if req.scope == "region" and (not d.get("region_filter") or str(d.get("region_filter")).strip() == ""):
        d["region_filter"] = "ALL"
    save, user = d.pop("save"), d.pop("user")
    comparison = {"include_comparison": True} if d.pop("include_comparison", False) else {}
    cost = d.pop("response_cost_inr", None)
    if cost is not None:
        comparison.update(include_comparison=True, response_cost_inr=cost)
    budget = d.pop("budget_inr", None)
    if d.pop("compare_offers", False) or budget is not None:
        if req.scope != "component" or not req.component_id or not req.warehouse_id:
            raise HTTPException(422, "Quote comparison requires one component and warehouse")
        comparison.update(include_comparison=True, compare_offers=True, budget_inr=budget)
        sd = scenario_data((req.component_id, req.warehouse_id))
    else:
        sd = scenario_data()
    return safe(run_scenario(Params.from_dict(d), sd, save=save, user=auth_user.user or user, **comparison))


@v1_router.post("/scenarios/network-delay")
def network_delay(req: NetworkDelayRequest, auth_user: UserContext = Depends(require_permission("scenarios.run"))):
    from supplypulse.risk.network_impact import simulate_network

    with ENG.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        try:
            return safe(simulate_network(conn, req.supplier_id, req.delay_days))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


@v1_router.post("/scenarios/portfolio")
def portfolio_plan(req: PortfolioRequest, auth_user: UserContext = Depends(require_permission("scenarios.run"))):
    from supplypulse.risk.portfolio import plan

    with ENG.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        try:
            return safe(plan(conn, req.budget_inr, req.delay_days))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(503, "Could not verify a portfolio plan. Try again later.") from exc


@v1_router.post("/simulate/montecarlo")
def montecarlo(req: MCRequest, auth_user: UserContext = Depends(require_permission("scenarios.run"))):
    from supplypulse.risk.scenarios import Params, simulate_deterministic, simulate_mc
    sd = scenario_data()
    if (req.component_id, req.warehouse_id) not in sd.inv.index:
        raise HTTPException(404, "component/warehouse not found")
    d = req.model_dump()
    d.pop("save"), d.pop("user")
    p = Params.from_dict(d)
    base = Params.from_dict({k: v for k, v in d.items() if k in ("scope", "supplier_id", "component_id", "warehouse_id", "n_sims")})
    return safe({
        "receipt_coverage": sd.receipt_coverage([(req.component_id, req.warehouse_id)]),
        "before": {"deterministic": simulate_deterministic(sd, req.component_id, req.warehouse_id, base),
                   "monte_carlo": simulate_mc(sd, req.component_id, req.warehouse_id, base)},
        "after": {"deterministic": simulate_deterministic(sd, req.component_id, req.warehouse_id, p),
                  "monte_carlo": simulate_mc(sd, req.component_id, req.warehouse_id, p)}})


# ------------------------------------------------------------------ Graph
_G = {"obj": None, "t": 0.0}


def graph():
    from supplypulse.risk.graph import SupplyGraph
    if _G["obj"] is None or time.time() - _G["t"] > 600:
        _G["obj"], _G["t"] = SupplyGraph(ENG), time.time()
    return _G["obj"]


@v1_router.get("/graph/dependencies")
def graph_dependencies(auth_user: UserContext = Depends(require_permission("graph.read"))):
    return safe(graph().overview())


@v1_router.get("/graph/blast-radius/{supplier_id}")
def blast_radius(supplier_id: str, auth_user: UserContext = Depends(require_permission("graph.read"))):
    if supplier_id not in graph().sup.index:
        raise HTTPException(404, "supplier not found")
    return safe(graph().blast_radius(supplier_id))


@v1_router.get("/graph/neighbourhood/{supplier_id}")
def neighbourhood(supplier_id: str, auth_user: UserContext = Depends(require_permission("graph.read"))):
    if supplier_id not in graph().sup.index:
        raise HTTPException(404, "supplier not found")
    return safe(graph().neighbourhood(supplier_id))


# ------------------------------------------------------------------ Model Monitoring, Backtest & Real Data
def saved_validation(name: str) -> dict | None:
    frame = q("SELECT created_at, metrics FROM serving.validation_results WHERE name=:name", name=name)
    if frame.empty:
        return None
    row = frame.iloc[0]
    return {**row.metrics, "source": "saved_validation", "recorded_at": row.created_at.isoformat()}


@v1_router.get("/models/monitoring")
def model_monitoring(auth_user: UserContext = Depends(require_permission("monitoring.read"))):
    """Retrieve feature drift (PSI), calibration drift, and retrain trigger status."""
    from supplypulse.models.common import load_validation
    return safe(load_validation("model_monitoring") or {"status": "unavailable", "feature_drifts": {}, "calibration": {}})


@v1_router.get("/backtest")
def real_event_backtest(auth_user: UserContext = Depends(require_permission("monitoring.read")), preview: bool = False):
    """Return the historical replay, or a fast dated preview while raw files need processing."""
    from supplypulse.api.benchmarks import portwatch
    from supplypulse.risk.backtest import run_all_backtests

    def saved():
        return saved_validation("historical_backtests") or {
            "status": "unavailable", "message": "PortWatch source files and saved replay results are unavailable."
        }

    return portwatch.read(lambda: {**safe(run_all_backtests()), "source": "raw_files"}, saved, preview)


@v1_router.get("/real-data-track")
def real_data_track(min_orders: int = 5, limit: int = 100,
                    auth_user: UserContext = Depends(require_permission("monitoring.read")), preview: bool = False):
    """Preview and reuse only the default Olist report. Custom queries always use their own parameters."""
    from supplypulse.api.benchmarks import olist
    from supplypulse.models.real_data_track import packaged_seller_benchmark, score_olist_sellers

    def calculate():
        return {**safe(score_olist_sellers(min_orders=min_orders, limit=limit)), "source": "raw_olist"}

    unavailable = {"status": "unavailable", "source": "unavailable",
                   "detail": "Olist order files and a saved benchmark for these parameters are unavailable."}
    if (min_orders, limit) != (5, 100):
        try:
            return calculate()
        except FileNotFoundError:
            return unavailable

    def saved():
        from supplypulse.models.real_data_track import SUMMARY_PATH
        corrected = SUMMARY_PATH.with_name("olist_seller_scorecard.json")
        if corrected.is_file():
            return json.loads(corrected.read_text(encoding="utf-8"))
        saved = saved_validation("olist_real_data_track")
        if saved is not None and (saved.get("total_sellers_evaluated") is not None or saved.get("sellers_scored") == 0):
            return saved
        public = saved_validation("public_benchmarks") or {}
        scorecard = public.get("olist_real_seller_scorecard")
        if isinstance(scorecard, dict) and (scorecard.get("total_sellers_evaluated") is not None or scorecard.get("sellers_scored") == 0):
            return {**scorecard, "source": public["source"], "recorded_at": public["recorded_at"]}
        archived = packaged_seller_benchmark()
        if archived:
            return archived
        return unavailable

    return olist.read(calculate, saved, preview)


@v1_router.get("/ports/status")
def ports_status(auth_user: UserContext = Depends(require_permission("ports.read"))):
    """Return the latest maritime observation available by the inventory snapshot."""
    sql = """
        WITH latest_dates AS (
            SELECT port_or_chokepoint_id, max(record_date) AS max_date
            FROM dwh.fact_port_activity
            WHERE greatest(record_date, available_date) <=
                (SELECT coalesce(max(date), CURRENT_DATE) FROM dwh.fact_inventory_daily)
            GROUP BY port_or_chokepoint_id
        )
        SELECT d.port_or_chokepoint_id, d.name, d.kind, d.country_iso3,
               a.record_date, a.available_date, a.source, a.pct_vs_baseline, a.transit_calls, a.congestion_delay_days
        FROM latest_dates ld
        JOIN dwh.fact_port_activity a ON a.port_or_chokepoint_id = ld.port_or_chokepoint_id AND a.record_date = ld.max_date
        JOIN dwh.dim_port_chokepoint d ON d.port_or_chokepoint_id = ld.port_or_chokepoint_id
        ORDER BY a.pct_vs_baseline ASC NULLS LAST
    """
    df = q(sql)
    return {"status": "ok", "items": rec(df)}


@v1_router.get("/models/metrics")
def models_metrics(auth_user: UserContext = Depends(require_permission("monitoring.read"))):
    """Retrieve champion model evaluation metrics from model registry."""
    df = q("SELECT model_name, version, metrics, is_champion, created_at FROM serving.model_registry WHERE is_champion=true")
    return {"models": rec(df)}


# ------------------------------------------------------------------ Power BI Tabular Export
@v1_router.get("/powerbi/export")
def powerbi_export(auth_user: UserContext = Depends(require_permission("powerbi.export"))):
    """Export modeled tables for Power BI and tabular business intelligence ingestion."""
    d = latest("serving.risk_scores_supplier")
    suppliers_df = q(
        "SELECT r.supplier_id, s.supplier_name, s.country_iso3, s.category, r.score, r.level, "
        "f.otif_30d, f.late_pct_30d, f.lt_cv_30d, r.ml_disruption_prob "
        "FROM serving.risk_scores_supplier r JOIN dwh.dim_supplier s USING (supplier_id) "
        "LEFT JOIN features.supplier_daily f ON f.supplier_id = r.supplier_id AND f.as_of_date = r.as_of_date "
        "WHERE r.as_of_date=:d ORDER BY r.score DESC",
        d=d,
    )
    alerts_df = q(
        "SELECT alert_id, entity_type, entity_id, created_at, score, new_level, priority, "
        "expected_loss, status, recommended_action FROM serving.alerts WHERE NOT is_shadow ORDER BY created_at DESC LIMIT 500"
    )
    inventory_df = q(
        "SELECT date, warehouse_id, component_id, on_hand, safety_stock, avg_daily_usage "
        "FROM dwh.fact_inventory_daily WHERE date=:d",
        d=d,
    )

    return safe({
        "as_of_date": str(d),
        "exported_at": str(date.today()),
        "tables": {
            "supplier_risk": rec(suppliers_df),
            "alert_backlog": rec(alerts_df),
            "stockpoint_inventory": rec(inventory_df),
        },
    })


# ------------------------------------------------------------------ GenAI Summary & Data Quality
@v1_router.get("/summary/latest")
def summary_latest(auth_user: UserContext = Depends(require_permission("dashboard.read"))):
    return one(q("SELECT summary_id, created_at, as_of_date, engine, summary_text, facts FROM serving.llm_summaries "
                 "ORDER BY summary_id DESC LIMIT 1"), "summary (run POST /summary/generate)")


@v1_router.post("/summary/generate")
def summary_generate(auth_user: UserContext = Depends(require_permission("summary.generate"))):
    from supplypulse.genai.summary import generate_summary
    return safe(generate_summary())


@v1_router.get("/dq/status")
def dq_status(auth_user: UserContext = Depends(require_permission("lineage.read"))):
    from supplypulse.api.overview import demo_scope

    def _load():
        fresh = q("""WITH observations AS (
                    SELECT 'Weather' AS feed, record_date, available_date, source FROM dwh.fact_weather_daily
                    UNION ALL SELECT CASE WHEN port_or_chokepoint_id LIKE 'chokepoint%' THEN 'PortWatch chokepoints'
                        ELSE 'PortWatch ports' END, record_date, available_date, source FROM dwh.fact_port_activity
                    UNION ALL SELECT CASE WHEN indicator_code='GSCPI' THEN 'NY Fed GSCPI' ELSE 'World Bank indicators' END,
                        record_date, available_date, source FROM dwh.fact_indicators
                        WHERE indicator_code='GSCPI' OR source IN ('World Bank API','World Bank LPI')
                    UNION ALL SELECT 'Commodity prices', record_date, available_date, source FROM dwh.fact_commodity_prices
                    UNION ALL SELECT 'News events', event_date, available_date, source FROM dwh.fact_events
                ), latest AS (SELECT feed, max(record_date) AS day FROM observations GROUP BY feed),
                provenance AS (
                    SELECT feed, day, max(available_date) AS available_date, string_agg(DISTINCT mode, ', ' ORDER BY mode) AS delivery_mode FROM (
                        SELECT o.feed, l.day, o.available_date, CASE
                            WHEN o.feed IN ('Commodity prices','News events') THEN 'Stored observations'
                            WHEN o.source IN ('Open-Meteo Live API','World Bank API') THEN 'API'
                            WHEN o.source='Open-Meteo' THEN 'Offline weather file'
                            WHEN o.source IN ('World Bank LPI','NY Fed GSCPI','IMF PortWatch') THEN 'File snapshot'
                            ELSE 'Unknown' END AS mode
                        FROM observations o JOIN latest l ON l.feed=o.feed AND l.day=o.record_date
                    ) modes GROUP BY feed, day
                )
                SELECT 'ERP inventory' AS source, max(date) AS last_date, 'ERP records' AS delivery_mode, NULL::date AS available_date FROM dwh.fact_inventory_daily
                UNION ALL SELECT 'ERP shipments', max(coalesce(actual_arrival, ship_date)), 'ERP records', NULL FROM dwh.fact_shipments
                UNION ALL SELECT 'ERP orders', max(po_date), 'ERP records', NULL FROM dwh.fact_orders
                UNION ALL SELECT 'ERP demand', max(date), 'ERP records', NULL FROM dwh.fact_demand_daily
                UNION ALL SELECT 'ERP suppliers', max(ingested_at::date), 'ERP records', NULL FROM dwh.dim_supplier
                UNION ALL SELECT f.feed, p.day, coalesce(p.delivery_mode,'No observation'), p.available_date
                    FROM (VALUES ('Weather'),('PortWatch chokepoints'),('PortWatch ports'),
                                 ('NY Fed GSCPI'),('World Bank indicators'),('Commodity prices'),('News events')) AS f(feed)
                    LEFT JOIN provenance p ON p.feed=f.feed""")
        erp_end_df = q("SELECT max(date) d FROM dwh.fact_inventory_daily")
        if not erp_end_df.empty and erp_end_df.d[0] is not None and not pd.isna(erp_end_df.d[0]):
            erp_end = pd.Timestamp(erp_end_df.d[0])
        else:
            erp_end = pd.Timestamp.now()

        offsets = [(erp_end - pd.Timestamp(d)).days if pd.notna(d) else None for d in fresh.last_date]
        fresh["days_behind_erp"] = [max(0, o) if o is not None else None for o in offsets]
        fresh["ahead_days"] = [abs(o) if (o is not None and o < 0) else 0 for o in offsets]
        fresh["status"] = [
            "MISSING" if o is None else ("AHEAD" if o < 0 else ("CURRENT" if o <= 2 else "LAG"))
            for o in offsets
        ]
        fresh["max_date"] = fresh["last_date"]
        counts = q("""SELECT 'orders' t, count(*) n FROM dwh.fact_orders UNION ALL SELECT 'shipments', count(*) FROM dwh.fact_shipments
                      UNION ALL SELECT 'inventory_daily', count(*) FROM dwh.fact_inventory_daily UNION ALL
                      SELECT 'weather_daily', count(*) FROM dwh.fact_weather_daily UNION ALL SELECT 'port_activity', count(*) FROM dwh.fact_port_activity
                      UNION ALL SELECT 'commodity_prices', count(*) FROM dwh.fact_commodity_prices UNION ALL
                      SELECT 'alerts', count(*) FROM serving.alerts""")
        dq = q("""SELECT DISTINCT ON (table_name, check_name) table_name, check_name, passed, details, checked_at
                  FROM serving.dq_results ORDER BY table_name, check_name, checked_at DESC""")
        scope = demo_scope(q, erp_end_df.d[0] if not erp_end_df.empty else None)
        score_models = []
        if scope:
            # Supplier masters carry an import timestamp, not a business observation date.
            master = fresh.source.eq("ERP suppliers") & fresh.last_date.notna()
            fresh.loc[master, ["days_behind_erp", "ahead_days"]] = None
            fresh.loc[master, "status"] = "Import timestamp only"
            fresh.loc[master, "delivery_mode"] = "Supplier directory import"
            snapshot_checks = q("""WITH observed AS (
                SELECT i.component_id, i.warehouse_id, r.score, f.as_of_date AS feature_date
                FROM dwh.fact_inventory_daily i LEFT JOIN serving.risk_scores_stockpoint r
                  ON (r.component_id,r.warehouse_id,r.as_of_date)=(i.component_id,i.warehouse_id,i.date)
                LEFT JOIN features.stockpoint_daily f
                  ON (f.component_id,f.warehouse_id,f.as_of_date)=(i.component_id,i.warehouse_id,i.date)
                WHERE i.date=:day)
                SELECT 'Snapshot inventory' AS table_name, 'Current stockpoints scored' AS check_name,
                    count(*)>0 AND count(score)=count(*) AS passed,
                    concat(count(score),' of ',count(*),' inventory records have scores') AS details FROM observed
                UNION ALL SELECT 'Snapshot features','Dated features available',
                    count(*)>0 AND count(feature_date)=count(*),
                    concat(count(feature_date),' of ',count(*),' inventory records have dated features') FROM observed
                UNION ALL SELECT 'Shipment lineage','Shipments linked to orders',
                    count(*)>0 AND count(o.order_id)=count(*),
                    concat(count(o.order_id),' of ',count(*),' shipments linked to an order')
                    FROM dwh.fact_shipments s LEFT JOIN dwh.fact_orders o USING(order_id)""", day=erp_end.date())
            dq = pd.concat([dq, snapshot_checks], ignore_index=True)
            score_models = rec(q("""SELECT DISTINCT scope,model_version FROM (
                SELECT 'Warehouse stock' AS scope, model_version FROM serving.risk_scores_stockpoint WHERE as_of_date=:day
                UNION SELECT 'Supplier',model_version FROM serving.risk_scores_supplier WHERE as_of_date=:day
                UNION SELECT 'Shipment',model_version FROM serving.risk_scores_shipment WHERE as_of_date=:day
                ) versions WHERE model_version IS NOT NULL ORDER BY scope,model_version""", day=erp_end.date()))
        gaps = q("""SELECT component_id, warehouse_id, missing_from, missing_to, missing_days
                    FROM serving.stockpoint_snapshot_gaps()
                    ORDER BY missing_to DESC, missing_days DESC, component_id, warehouse_id LIMIT 50""")
        from supplypulse.ingestion.health import assess
        recent = q("SELECT source, last_success_at, last_attempt_at, status, received, accepted, rejected, event_max_date "
                   "FROM serving.feed_ingestion_health")
        connections = assess(recent.astype(object).where(recent.notna(), None).to_dict("records"))
        batches = q("""SELECT DISTINCT ON (source_system,entity_type) source_system,entity_type,file_name,
                              batch_id,ingested_at,status,rejected_count
                         FROM dwh.erp_ingestion_registry WHERE entity_type <> 'all'
                        ORDER BY source_system,entity_type,ingested_at DESC,registry_id DESC""")
        return {"feed_connections": connections, "latest_erp_batches": rec(batches), "freshness": rec(fresh), "row_counts": rec(counts), "checks": rec(dq), "stockpoint_gaps": rec(gaps),
                "demo_scope": scope, "snapshot_models": score_models}
    return _cache_get_or_set("dq_status", 15.0, _load)


@v1_router.get("/models")
def models(auth_user: UserContext = Depends(require_permission("monitoring.read"))):
    return _cache_get_or_set(
        "models",
        30.0,
        lambda: {"models": rec(q("SELECT model_name, version, trained_on_start, trained_on_end, is_champion, created_at FROM serving.model_registry WHERE is_champion ORDER BY model_name"))},
    )


@v1_router.get("/validation")
def validation(auth_user: UserContext = Depends(require_permission("monitoring.read"))):
    def _load():
        df = q("SELECT name, created_at, metrics FROM serving.validation_results ORDER BY name")
        return {r.name: {"created_at": str(r.created_at), "metrics": r.metrics} for r in df.itertuples()}
    return _cache_get_or_set("validation", 30.0, _load)


@v1_router.get("/pipeline/runs")
def pipeline_runs(limit: int = 20, auth_user: UserContext = Depends(require_permission("lineage.read"))):
    return {"runs": rec(q("SELECT run_id, dag_id, started_at, ended_at, status, rows_loaded, notes FROM serving.pipeline_runs "
                          "ORDER BY run_id DESC LIMIT :n", n=limit))}


@v1_router.post("/pipeline/trigger")
def pipeline_trigger(body: PipelineTrigger, bg: BackgroundTasks, auth_user: UserContext = Depends(require_permission("pipeline.manage"))):
    """Trigger pipeline execution asynchronously. Requires permission 'pipeline.manage' ('admin' or 'service' only)."""
    from supplypulse import pipeline
    bad = [s for s in body.steps if s not in pipeline.STEPS]
    if bad:
        raise HTTPException(422, f"unknown steps {bad}; choose from {list(pipeline.STEPS)}")
    invalidate_api_cache()
    from supplypulse.jobs import enqueue
    jid = enqueue(body.steps, auth_user.user)
    return {"job_id": jid, "status": "queued", "triggered_by": auth_user.user}


@v1_router.get("/pipeline/jobs/{job_id}")
def pipeline_job(job_id: int, auth_user: UserContext = Depends(require_permission("pipeline.manage"))):
    return one(q("SELECT * FROM serving.pipeline_jobs WHERE job_id=:j", j=job_id), "pipeline job")


@v1_router.get("/pipeline/jobs")
def pipeline_jobs(limit: int = Query(10, ge=1, le=100),
                  auth_user: UserContext = Depends(require_permission("pipeline.manage"))):
    return {"jobs": rec(q("""SELECT job_id, requested_by, steps, status, created_at, ended_at,
                                    result->>'run_id' AS run_id, result->>'error' AS error,
                                    (SELECT key FROM jsonb_each(result->'steps') AS part
                                     WHERE part.value ? 'error' LIMIT 1) AS failed_step
                             FROM serving.pipeline_jobs ORDER BY job_id DESC LIMIT :n""", n=limit))}


# ------------------------------------------------------------------ Application Setup
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Verify security requirements, credentials, and initialize employee auth schema on startup."""
    s = get_settings()
    validate_security(s)
    if s.environment != "production":
        try:
            from supplypulse.users_db import seed_demo_employees_if_dev
            seed_demo_employees_if_dev()
        except Exception as exc:
            log.debug("Deferred auth table setup (%s)", exc)
    if s.environment != "production":
        _ensure_alert_snooze_schema()
        from supplypulse.streaming.erp import active
        if active():
            from supplypulse.risk.case_updates import setup
            with ENG.begin() as c:
                setup(c)
    yield


app = FastAPI(
    title="SupplyPulse API",
    version=__version__,
    description="Supply chain disruption early-warning: risk scores, alerts, prescriptive actions, evidence, and scenarios.",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)
_cors_origins = (
    [__import__("os").getenv("PUBLIC_BASE_URL", "https://supplypulse.invalid").rstrip("/")]
    if get_settings().environment == "production"
    else ["*"]
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    allow_credentials=True,
)


@app.middleware("http")
async def audit_timing(request, call_next):
    import os
    import uuid
    revision = request.headers.get("X-Workspace-Epoch")
    if revision and os.getenv("MODE_EPOCH") and revision != os.environ["MODE_EPOCH"]:
        return JSONResponse({"detail": "Workspace is switching"}, status_code=409)
    trace_id = uuid.uuid4().hex
    if (request.method not in ("GET", "HEAD", "OPTIONS") and request.cookies.get("sp_session")
            and not request.headers.get("Authorization") and not request.headers.get("X-API-Token")):
        origin = request.headers.get("Origin")
        allowed = os.getenv("PUBLIC_BASE_URL", "http://localhost:8050").rstrip("/")
        if (origin and origin != allowed) or (not origin and get_settings().environment == "production"):
            return JSONResponse({"detail": "Untrusted browser origin"}, status_code=403)
    t = time.time()
    resp = await call_next(request)
    resp.headers["X-Request-ID"] = trace_id
    log.info("%s %s -> %s (%.0f ms)", request.method, request.url.path, resp.status_code, 1000 * (time.time() - t))
    return resp


# Register routers: system endpoints (/health, /version) at root + /v1; all API routes strictly under /v1
app.include_router(system_router, prefix="")
app.include_router(system_router, prefix="/v1")
app.include_router(public_router, prefix="/v1")

app.include_router(build_router(require_permission, _get_alert_or_404, _audit), prefix="/v1")
app.include_router(proposal_router(require_permission, _get_alert_or_404, _audit), prefix="/v1")
app.include_router(build_operations_router(require_permission), prefix="/v1")
app.include_router(build_planner_work_router(require_permission, _get_alert_or_404, invalidate_api_cache), prefix="/v1")
app.include_router(build_warehouse_files_router(require_permission, invalidate_api_cache), prefix="/v1")
app.include_router(build_planning_router(require_permission, q, rec, latest), prefix="/v1")
app.include_router(continuous_router(ENG, require_permission), prefix="/v1")
app.include_router(stream_api.router(ENG, require_permission), prefix="/v1")
app.include_router(v1_router, prefix="/v1")
