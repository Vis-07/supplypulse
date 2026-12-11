"""Cryptographic Authentication & Role-Based Access Control (RBAC).

Implements HMAC-SHA256 signed access tokens.
User identity and roles ('viewer', 'planner', 'manager', 'admin') are cryptographically
embedded and verified against the server secret key, preventing header spoofing.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
from typing import Literal

from fastapi import HTTPException, status
from pydantic import BaseModel

from supplypulse.config import get_settings

log = logging.getLogger("supplypulse.auth")

ROLE_HIERARCHY = {
    "viewer": 1,
    "planner": 2,
    "service": 3,
    "manager": 4,
    "admin": 5,
}

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "viewer": {
        "dashboard.read",
        "suppliers.read",
        "components.read",
        "inventory.read",
        "shipments.read",
        "orders.read",
        "scorecard.read",
        "alerts.read",
        "evidence.read",
        "monitoring.read",
        "lineage.read",
        "graph.read",
        "ports.read",
    },
    "planner": {
        "dashboard.read",
        "suppliers.read",
        "components.read",
        "inventory.read",
        "shipments.read",
        "orders.read",
        "scorecard.read",
        "alerts.read",
        "evidence.read",
        "monitoring.read",
        "lineage.read",
        "graph.read",
        "ports.read",
        "inventory.receive",
        "alerts.acknowledge",
        "alerts.resolve",
        "scenarios.run",
        "summary.generate",
        "powerbi.export",
        "erp.ingest",
    },
    "manager": {
        "dashboard.read",
        "suppliers.read",
        "components.read",
        "inventory.read",
        "shipments.read",
        "orders.read",
        "scorecard.read",
        "alerts.read",
        "evidence.read",
        "monitoring.read",
        "lineage.read",
        "graph.read",
        "ports.read",
        "inventory.receive",
        "alerts.acknowledge",
        "alerts.resolve",
        "scenarios.run",
        "summary.generate",
        "mitigations.approve",
        "audit.read",
        "powerbi.export",
    },
    "admin": {
        "dashboard.read",
        "suppliers.read",
        "components.read",
        "inventory.read",
        "shipments.read",
        "orders.read",
        "scorecard.read",
        "alerts.read",
        "evidence.read",
        "monitoring.read",
        "lineage.read",
        "graph.read",
        "ports.read",
        "inventory.receive",
        "alerts.acknowledge",
        "alerts.resolve",
        "scenarios.run",
        "summary.generate",
        "mitigations.approve",
        "audit.read",
        "powerbi.export",
        "users.manage",
        "settings.manage",
        "pipeline.manage",
        "erp.ingest",
    },
    "service": {
        "monitoring.read",
        "lineage.read",
        "pipeline.manage",
        "erp.ingest",
    },
}

RoleType = Literal["viewer", "planner", "service", "manager", "admin"]


def get_permissions_for_role(role: str) -> list[str]:
    """Return sorted explicit permissions granted to a role (no cross-role numeric leakage)."""
    return sorted(ROLE_PERMISSIONS.get(role, ROLE_PERMISSIONS["viewer"]))


class UserContext(BaseModel):
    user: str
    role: RoleType
    permissions: list[str] = []
    email: str | None = None
    full_name: str | None = None
    department: str | None = None
    session_id: str | None = None
    token: str | None = None


def validate_argon2id_hash(cred_hash: str) -> None:
    """Validate full structure and parameters of an Argon2id password hash against RFC 9106 security minimums."""
    if not isinstance(cred_hash, str) or not cred_hash.startswith("$argon2id$"):
        raise ValueError("Invalid password hash: Argon2id required. Must start with '$argon2id$'.")
    from argon2 import Type, extract_parameters
    from argon2.exceptions import InvalidHashError

    try:
        params = extract_parameters(cred_hash)
        if params.type != Type.ID:
            raise ValueError(f"Password hash must be of type Argon2id (got {params.type.name}).")

        # Enforce minimum computational difficulty parameters (RFC 9106 / OWASP recommended minimums)
        # Minimum time_cost: 2 iterations, memory_cost: 19456 KiB (19 MiB), parallelism: 1, salt: 16 bytes, hash: 16 bytes
        if params.memory_cost < 19456:
            raise ValueError(f"Argon2id memory cost ({params.memory_cost} KiB) is below minimum required security threshold (19456 KiB / 19 MiB).")
        if params.time_cost < 2:
            raise ValueError(f"Argon2id time cost ({params.time_cost} iterations) is below minimum required security threshold (2 iterations).")
        if params.parallelism < 1:
            raise ValueError(f"Argon2id parallelism ({params.parallelism}) is below minimum requirement (1).")
        if params.salt_len < 16:
            raise ValueError(f"Argon2id salt length ({params.salt_len} bytes) is below minimum requirement (16 bytes).")
        if params.hash_len < 16:
            raise ValueError(f"Argon2id hash length ({params.hash_len} bytes) is below minimum requirement (16 bytes).")
    except (InvalidHashError, Exception) as exc:
        raise ValueError(f"Malformed or invalid Argon2id hash structure: {exc}") from exc



def _get_secret() -> bytes:
    token = get_settings().api_token
    if not token:
        if get_settings().environment == "production":
            raise RuntimeError("CRITICAL SECURITY ERROR: API_TOKEN must be set to a secure 32+ char secret in production.")
        token = "supplypulse_demo_hmac_secret_key_32_bytes_min!"
    return token.encode("utf-8")


def _b64_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("utf-8").rstrip("=")


def _b64_decode(data: str) -> bytes:
    padding = 4 - (len(data) % 4)
    if padding and padding != 4:
        data += "=" * padding
    return base64.urlsafe_b64decode(data.encode("utf-8"))


def create_access_token(
    user: str,
    role: RoleType = "planner",
    expires_in_seconds: int = 86400,
    secret: str | None = None,
    email: str | None = None,
    full_name: str | None = None,
    department: str | None = None,
    session_id: str | None = None,
) -> str:
    """Generate a tamper-proof HMAC-SHA256 signed access token."""
    key = secret.encode("utf-8") if secret else _get_secret()
    payload: dict[str, object] = {
        "sub": user,
        "role": role,
        "iat": int(time.time()),
        "exp": int(time.time()) + expires_in_seconds,
    }
    if email:
        payload["email"] = email
    if full_name:
        payload["name"] = full_name
    if department:
        payload["dept"] = department
    if session_id:
        payload["sid"] = session_id

    payload_bytes = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_b64 = _b64_encode(payload_bytes)

    signature = hmac.new(key, payload_b64.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{signature}"


def verify_access_token(token: str, secret: str | None = None) -> UserContext:
    """Verify cryptographic signature and extract authenticated user, role, and permissions."""
    if not token or "." not in token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed authentication token: Expected format <payload>.<signature>",
        )

    parts = token.split(".")
    if len(parts) != 2:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token structure",
        )

    payload_b64, signature = parts
    key = secret.encode("utf-8") if secret else _get_secret()
    expected_sig = hmac.new(key, payload_b64.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(signature, expected_sig):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Cryptographic token verification failed: Invalid signature",
        )

    try:
        payload = json.loads(_b64_decode(payload_b64))
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not decode token payload",
        ) from None

    # Check expiration
    if payload.get("exp") and time.time() > payload["exp"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token has expired",
        )

    role = payload.get("role", "viewer")
    if role not in ROLE_PERMISSIONS:
        role = "viewer"

    return UserContext(
        user=payload.get("sub", "authenticated_operator"),
        role=role,
        permissions=get_permissions_for_role(role),
        email=payload.get("email"),
        full_name=payload.get("name"),
        department=payload.get("dept"),
        session_id=payload.get("sid"),
        token=token,
    )


# Pre-computed demo tokens for development & dashboard testing
def get_demo_tokens() -> dict[str, str]:
    return {
        "viewer": create_access_token("demo_viewer", "viewer"),
        "planner": create_access_token("demo_planner", "planner"),
        "manager": create_access_token("demo_manager", "manager"),
        "admin": create_access_token("demo_admin", "admin"),
    }
