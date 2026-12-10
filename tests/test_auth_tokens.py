"""Unit tests for cryptographic HMAC-SHA256 authentication and RBAC tokens."""
from __future__ import annotations

import base64
import json

import pytest
from fastapi import HTTPException

from supplypulse.auth import (
    UserContext,
    create_access_token,
    get_demo_tokens,
    verify_access_token,
)


def test_token_creation_and_verification_all_roles():
    """Verify that all standard roles can be signed and verified."""
    roles = ["viewer", "planner", "manager", "admin"]
    for role in roles:
        token = create_access_token(user=f"user_{role}", role=role)
        assert isinstance(token, str)
        assert "." in token
        ctx = verify_access_token(token)
        assert isinstance(ctx, UserContext)
        assert ctx.user == f"user_{role}"
        assert ctx.role == role
        assert ctx.token == token


def test_signature_tampering_rejected():
    """Modifying either payload or signature must trigger 401 Unauthorized."""
    token = create_access_token(user="tamper_test", role="planner")
    parts = token.split(".")
    payload_b64, sig = parts[0], parts[1]

    # Tamper with signature
    tampered_sig = sig[:-4] + ("0000" if sig[-4:] != "0000" else "1111")
    tampered_token = f"{payload_b64}.{tampered_sig}"

    with pytest.raises(HTTPException) as exc_info:
        verify_access_token(tampered_token)
    assert exc_info.value.status_code == 401
    assert "Invalid signature" in exc_info.value.detail

    # Tamper with payload (e.g. elevate to admin)
    payload_dict = json.loads(base64.urlsafe_b64decode(payload_b64 + "==").decode("utf-8"))
    payload_dict["role"] = "admin"
    tampered_payload_b64 = base64.urlsafe_b64encode(json.dumps(payload_dict).encode("utf-8")).decode("utf-8").rstrip("=")
    elevated_token = f"{tampered_payload_b64}.{sig}"

    with pytest.raises(HTTPException) as exc_info2:
        verify_access_token(elevated_token)
    assert exc_info2.value.status_code == 401
    assert "Invalid signature" in exc_info2.value.detail


def test_secret_mismatch_rejected():
    """Token signed with one secret cannot be verified with a different secret."""
    token = create_access_token(user="secret_user", role="viewer", secret="secret_key_alpha_12345")
    with pytest.raises(HTTPException) as exc_info:
        verify_access_token(token, secret="secret_key_beta_67890")
    assert exc_info.value.status_code == 401
    assert "Invalid signature" in exc_info.value.detail

    # Verifying with the correct secret succeeds
    ctx = verify_access_token(token, secret="secret_key_alpha_12345")
    assert ctx.user == "secret_user"
    assert ctx.role == "viewer"


def test_expired_token_rejected():
    """Token whose expiration has elapsed must be rejected."""
    token = create_access_token(user="expired_user", role="viewer", expires_in_seconds=-10)
    with pytest.raises(HTTPException) as exc_info:
        verify_access_token(token)
    assert exc_info.value.status_code == 401
    assert "expired" in exc_info.value.detail.lower()


def test_malformed_token_format_rejected():
    """Malformed tokens without delimiters or with invalid structures must be rejected."""
    malformed_cases = [
        "",
        "not_a_valid_token",
        "missing_dot_here",
        "too.many.dots.in.this.token",
        "!!!invalidbase64!!!.abcdef123456",
    ]
    for bad_token in malformed_cases:
        with pytest.raises(HTTPException) as exc_info:
            verify_access_token(bad_token)
        assert exc_info.value.status_code == 401


def test_demo_tokens_valid():
    """Demo tokens provided for development and dashboard testing must be cryptographically valid."""
    demos = get_demo_tokens()
    assert set(demos.keys()) == {"viewer", "planner", "manager", "admin"}

    for expected_role, token in demos.items():
        ctx = verify_access_token(token)
        assert ctx.role == expected_role
        assert f"demo_{expected_role}" in ctx.user
