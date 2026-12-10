"""Database-backed employee identity, access requests, invitations, and sessions."""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlencode

from supplypulse.auth import ROLE_PERMISSIONS, get_permissions_for_role
from supplypulse.config import get_settings
from supplypulse.db import get_connection
from supplypulse.mail import send_message

log = logging.getLogger("supplypulse.users_db")

VALID_EMPLOYEE_ROLES = ("viewer", "planner", "manager", "admin")
VALID_REQUEST_ROLES = ("viewer", "planner", "manager")

# Dev/demo seed employees (used ONLY in non-production environments when dwh.users is empty)
DEMO_EMPLOYEE_ACCOUNTS = [
    ("ananya_viewer", "viewer@supplypulse.io", "Ananya Rao", "Logistics Analytics", "viewer", "ViewerPass!2026"),
    ("rohan_planner", "planner@supplypulse.io", "Rohan Kulkarni", "Supply Chain Planning", "planner", "PlannerPass!2026"),
    ("priya_manager", "manager@supplypulse.io", "Priya Sharma", "Procurement Leadership", "manager", "ManagerPass!2026"),
    ("arun_admin", "admin@supplypulse.io", "Arun Mehta", "Platform Administration", "admin", "AdminPass!2026"),
]


def _utc(value):
    """Preserve the instant of aware timestamps; legacy naive values mean UTC."""
    return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)


def hash_password(password: str) -> str:
    """Hash password strictly using Argon2id with unique cryptographic salt."""
    from argon2 import PasswordHasher
    return PasswordHasher().hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    """Verify password strictly against stored Argon2id hash."""
    if not stored_hash or not password:
        return False
    if stored_hash.startswith("$argon2"):
        from argon2 import PasswordHasher
        from argon2.exceptions import VerifyMismatchError
        try:
            return PasswordHasher().verify(stored_hash, password)
        except (VerifyMismatchError, Exception):
            return False
    return False


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def ensure_auth_tables() -> None:
    """Create identity, access-request, and session tables idempotently if absent."""
    if get_settings().environment == "production":
        return  # Schema changes belong to the deployment migration job.
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS dwh;")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS dwh.users (
                    user_id SERIAL PRIMARY KEY,
                    username TEXT UNIQUE NOT NULL,
                    work_email TEXT UNIQUE NOT NULL,
                    full_name TEXT NOT NULL,
                    company TEXT DEFAULT 'SupplyPulse Enterprise',
                    department TEXT DEFAULT 'Supply Chain Operations',
                    role TEXT NOT NULL CHECK (role IN ('viewer', 'planner', 'manager', 'admin')),
                    password_hash TEXT,
                    status TEXT NOT NULL DEFAULT 'pending_activation'
                        CHECK (status IN ('pending_activation', 'active', 'disabled')),
                    activation_token_hash TEXT,
                    activation_expires_at TIMESTAMP WITH TIME ZONE,
                    reset_token_hash TEXT,
                    reset_expires_at TIMESTAMP WITH TIME ZONE,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    last_login_at TIMESTAMP WITH TIME ZONE
                );
                CREATE INDEX IF NOT EXISTS ix_users_email ON dwh.users (work_email);
                CREATE TABLE IF NOT EXISTS dwh.access_requests (
                    request_id SERIAL PRIMARY KEY,
                    full_name TEXT NOT NULL,
                    work_email TEXT NOT NULL,
                    company TEXT NOT NULL,
                    department TEXT NOT NULL,
                    requested_role TEXT NOT NULL CHECK (requested_role IN ('viewer', 'planner', 'manager')),
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
                    assigned_role TEXT CHECK (assigned_role IN ('viewer', 'planner', 'manager', 'admin')),
                    reviewed_by TEXT,
                    reviewed_at TIMESTAMP WITH TIME ZONE,
                    review_note TEXT,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS ix_access_requests_status ON dwh.access_requests (status, created_at DESC);
                CREATE TABLE IF NOT EXISTS dwh.user_sessions (
                    session_id TEXT PRIMARY KEY,
                    user_id INT REFERENCES dwh.users(user_id) ON DELETE CASCADE,
                    username TEXT NOT NULL,
                    role TEXT NOT NULL,
                    issued_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
                    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
                    revoked_at TIMESTAMP WITH TIME ZONE
                );
            """)
        conn.commit()
    finally:
        conn.close()


def seed_demo_employees_if_dev() -> None:
    """Seed standard demo employees in non-production when dwh.users has no records."""
    if get_settings().environment == "production":
        return
    try:
        ensure_auth_tables()
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM dwh.users")
                cnt = int(cur.fetchone()[0])
                if cnt > 0:
                    return
                for uname, email, full_name, dept, role, raw_pw in DEMO_EMPLOYEE_ACCOUNTS:
                    pw_hash = hash_password(raw_pw)
                    cur.execute(
                        """
                        INSERT INTO dwh.users
                            (username, work_email, full_name, company, department, role, password_hash, status)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, 'active')
                        ON CONFLICT (work_email) DO NOTHING
                        """,
                        (uname, email.lower(), full_name, "SupplyPulse Enterprise", dept, role, pw_hash),
                    )
            conn.commit()
            log.info("Seeded %d non-production demo employees into dwh.users", len(DEMO_EMPLOYEE_ACCOUNTS))
        finally:
            conn.close()
    except Exception as exc:
        log.warning("Could not seed demo employees cleanly: %s", exc)


def get_user_by_identifier(identifier: str) -> dict[str, Any] | None:
    """Fetch employee record matching work_email (case-insensitive) or username."""
    ident = (identifier or "").strip()
    if not ident:
        return None
    ensure_auth_tables()
    seed_demo_employees_if_dev()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, username, work_email, full_name, company, department,
                       role, password_hash, status
                FROM dwh.users
                WHERE lower(work_email) = lower(%s) OR lower(username) = lower(%s)
                LIMIT 1
                """,
                (ident, ident),
            )
            row = cur.fetchone()
            if not row:
                return None
            return {
                "user_id": row[0],
                "username": row[1],
                "work_email": row[2],
                "full_name": row[3],
                "company": row[4],
                "department": row[5],
                "role": row[6],
                "password_hash": row[7],
                "status": row[8],
            }
    finally:
        conn.close()


def record_successful_login(user_id: int) -> None:
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE dwh.users SET last_login_at = CURRENT_TIMESTAMP WHERE user_id = %s", (user_id,))
        conn.commit()
    finally:
        conn.close()


def create_session(user_id: int | None, username: str, role: str, ttl_seconds: int = 86400) -> str:
    """Persist a revocable server-side session record."""
    ensure_auth_tables()
    sid = secrets.token_urlsafe(24)
    exp = datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO dwh.user_sessions (session_id, user_id, username, role, expires_at) VALUES (%s, %s, %s, %s, %s)",
                (sid, user_id, username, role, exp),
            )
        conn.commit()
        return sid
    finally:
        conn.close()


class SessionStoreUnavailable(RuntimeError):
    """Session state could not be verified or durably changed."""


def revoke_session(session_id: str) -> None:
    if not session_id:
        return
    try:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE dwh.user_sessions SET revoked_at = CURRENT_TIMESTAMP WHERE session_id = %s", (session_id,))
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        log.error("Session revocation unavailable (%s)", type(exc).__name__)
        raise SessionStoreUnavailable("Session store unavailable") from exc


def is_session_active(session_id: str) -> bool:
    """Deny missing, revoked, expired, disabled or role-stale sessions."""
    if not session_id:
        return False
    try:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT s.revoked_at, s.expires_at, s.user_id, u.status, u.role, s.role
                    FROM dwh.user_sessions s LEFT JOIN dwh.users u USING (user_id)
                    WHERE s.session_id = %s
                """, (session_id,))
                row = cur.fetchone()
                if not row:
                    return False
                revoked, expiry, uid, state, current_role, session_role = row
                return (revoked is None and expiry is not None
                        and _utc(expiry) > datetime.now(timezone.utc)
                        and (uid is None or (state == "active" and current_role == session_role)))
        finally:
            conn.close()
    except Exception as exc:
        log.error("Session validation unavailable (%s)", type(exc).__name__)
        raise SessionStoreUnavailable("Session store unavailable") from exc


def _try_send_smtp_email(to_email: str, subject: str, body: str) -> bool:
    """Send onboarding / password reset email via MailHog / SMTP if reachable."""
    sender = os.getenv("SMTP_FROM", "noreply@supplypulse.io")
    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = to_email
        msg.set_content(body)
        send_message(msg, timeout=2)
        return True
    except Exception:
        return False


def submit_access_request(
    full_name: str,
    work_email: str,
    company: str,
    department: str,
    requested_role: str,
    reason: str,
) -> dict[str, Any]:
    ensure_auth_tables()
    email_clean = work_email.strip().lower()
    if requested_role not in VALID_REQUEST_ROLES:
        raise ValueError(f"requested_role must be one of {VALID_REQUEST_ROLES}")

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, status FROM dwh.users WHERE lower(work_email) = %s", (email_clean,))
            existing_user = cur.fetchone()
            if existing_user and existing_user[1] == "active":
                raise ValueError(f"An active account already exists for '{email_clean}'. Please sign in instead.")

            cur.execute("SELECT request_id FROM dwh.access_requests WHERE lower(work_email) = %s AND status = 'pending'", (email_clean,))
            if cur.fetchone():
                raise ValueError(f"An access request for '{email_clean}' is already pending administrator review.")

            cur.execute(
                """
                INSERT INTO dwh.access_requests (full_name, work_email, company, department, requested_role, reason)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING request_id, status, created_at
                """,
                (full_name.strip(), email_clean, company.strip(), department.strip(), requested_role, reason.strip()),
            )
            req_id, status_val, created_at = cur.fetchone()
        conn.commit()
        return {
            "request_id": req_id,
            "full_name": full_name.strip(),
            "work_email": email_clean,
            "requested_role": requested_role,
            "status": status_val,
            "created_at": str(created_at),
        }
    finally:
        conn.close()


def list_access_requests(status_filter: str | None = None) -> list[dict[str, Any]]:
    ensure_auth_tables()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            sql = """
                SELECT request_id, full_name, work_email, company, department, requested_role,
                       reason, status, assigned_role, reviewed_by, reviewed_at, review_note, created_at
                FROM dwh.access_requests
            """
            params: tuple[Any, ...] = ()
            if status_filter:
                sql += " WHERE status = %s"
                params = (status_filter,)
            sql += " ORDER BY request_id DESC LIMIT 200"
            cur.execute(sql, params)
            cols = [d[0] for d in cur.description]
            return [
                {k: (str(v) if isinstance(v, datetime) else v) for k, v in zip(cols, row)}
                for row in cur.fetchall()
            ]
    finally:
        conn.close()


def approve_access_request(
    request_id: int,
    assigned_role: str,
    reviewed_by: str,
    review_note: str | None = None,
) -> dict[str, Any]:
    ensure_auth_tables()
    if assigned_role not in VALID_EMPLOYEE_ROLES:
        raise ValueError(f"assigned_role must be one of {VALID_EMPLOYEE_ROLES}")

    raw_activation_token = secrets.token_urlsafe(24)
    token_hash = _hash_token(raw_activation_token)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=72)

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT full_name, work_email, company, department, status FROM dwh.access_requests WHERE request_id = %s",
                (request_id,),
            )
            row = cur.fetchone()
            if not row:
                raise LookupError(f"Access request {request_id} not found")
            full_name, work_email, company, department, cur_status = row
            if cur_status != "pending":
                raise ValueError(f"Access request {request_id} is already '{cur_status}'")

            email_clean = work_email.strip().lower()
            base_uname = email_clean.split("@")[0].replace(".", "_").replace("-", "_")
            # Ensure username uniqueness
            cur.execute("SELECT user_id FROM dwh.users WHERE username = %s AND lower(work_email) <> %s", (base_uname, email_clean))
            uname = f"{base_uname}_{secrets.token_hex(2)}" if cur.fetchone() else base_uname

            cur.execute(
                """
                INSERT INTO dwh.users (username, work_email, full_name, company, department, role, status,
                                       activation_token_hash, activation_expires_at)
                VALUES (%s, %s, %s, %s, %s, %s, 'pending_activation', %s, %s)
                ON CONFLICT (work_email) DO UPDATE SET
                    role = EXCLUDED.role,
                    full_name = EXCLUDED.full_name,
                    company = EXCLUDED.company,
                    department = EXCLUDED.department,
                    status = 'pending_activation',
                    activation_token_hash = EXCLUDED.activation_token_hash,
                    activation_expires_at = EXCLUDED.activation_expires_at,
                    updated_at = CURRENT_TIMESTAMP
                RETURNING user_id, username
                """,
                (uname, email_clean, full_name, company, department, assigned_role, token_hash, expires_at),
            )
            uid, final_uname = cur.fetchone()

            cur.execute(
                """
                UPDATE dwh.access_requests
                SET status = 'approved', assigned_role = %s, reviewed_by = %s,
                    reviewed_at = CURRENT_TIMESTAMP, review_note = %s
                WHERE request_id = %s
                """,
                (assigned_role, reviewed_by, review_note, request_id),
            )
        conn.commit()
    finally:
        conn.close()

    activation_path = "/activate?" + urlencode({"email": email_clean, "token": raw_activation_token})
    dashboard_url = os.getenv("PUBLIC_BASE_URL", "http://localhost:8050").rstrip("/")
    emailed = _try_send_smtp_email(
        work_email,
        "Your SupplyPulse Account Has Been Approved — Activation Required",
        f"Hello {full_name},\n\n"
        f"Your access request has been approved with role '{assigned_role}'.\n"
        f"Activation Token: {raw_activation_token}\n"
        f"Open {dashboard_url}{activation_path} to set your password.\n",
    )

    return {
        "request_id": request_id,
        "user_id": uid,
        "username": final_uname,
        "work_email": email_clean,
        "assigned_role": assigned_role,
        "status": "approved",
        "account_status": "pending_activation",
        "activation_token": raw_activation_token,
        "activation_path": activation_path,
        "email_dispatched": emailed,
    }


def reject_access_request(request_id: int, reviewed_by: str, review_note: str | None = None) -> dict[str, Any]:
    ensure_auth_tables()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT status, work_email FROM dwh.access_requests WHERE request_id = %s", (request_id,))
            row = cur.fetchone()
            if not row:
                raise LookupError(f"Access request {request_id} not found")
            if row[0] != "pending":
                raise ValueError(f"Access request {request_id} is already '{row[0]}'")
            cur.execute(
                """
                UPDATE dwh.access_requests
                SET status = 'rejected', reviewed_by = %s, reviewed_at = CURRENT_TIMESTAMP, review_note = %s
                WHERE request_id = %s
                """,
                (reviewed_by, review_note or "Declined by administrator", request_id),
            )
        conn.commit()
        return {"request_id": request_id, "work_email": row[1], "status": "rejected"}
    finally:
        conn.close()


def activate_user_account(work_email: str, activation_token: str, new_password: str) -> dict[str, Any]:
    ensure_auth_tables()
    if len(new_password or "") < 8:
        raise ValueError("Password must be at least 8 characters long.")
    token_hash = _hash_token(activation_token.strip())
    email_clean = work_email.strip().lower()

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT user_id, username, full_name, role, status, activation_token_hash, activation_expires_at
                FROM dwh.users WHERE lower(work_email) = %s
                """,
                (email_clean,),
            )
            row = cur.fetchone()
            if not row:
                raise ValueError("No pending account found for this work email.")
            uid, uname, full_name, role, status_val, stored_hash, exp_at = row
            if status_val == "disabled":
                raise ValueError("Account has been disabled by an administrator.")
            if not stored_hash or stored_hash != token_hash:
                raise ValueError("Invalid activation token.")
            if exp_at and _utc(exp_at) < datetime.now(timezone.utc):
                raise ValueError("Activation token has expired. Ask an administrator to re-issue access.")

            pw_hash = hash_password(new_password)
            cur.execute(
                """
                UPDATE dwh.users
                SET password_hash = %s, status = 'active',
                    activation_token_hash = NULL, activation_expires_at = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE user_id = %s
                """,
                (pw_hash, uid),
            )
        conn.commit()
        return {
            "user_id": uid,
            "username": uname,
            "work_email": email_clean,
            "full_name": full_name,
            "role": role,
            "permissions": get_permissions_for_role(role),
            "status": "active",
        }
    finally:
        conn.close()


def initiate_password_reset(work_email: str) -> dict[str, Any]:
    ensure_auth_tables()
    email_clean = work_email.strip().lower()
    raw_token = secrets.token_urlsafe(24)
    token_hash = _hash_token(raw_token)
    exp = datetime.now(timezone.utc) + timedelta(hours=2)

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, full_name, status FROM dwh.users WHERE lower(work_email) = %s", (email_clean,))
            row = cur.fetchone()
            if not row or row[2] != "active":
                # Do not enumerate unregistered accounts externally
                return {"accepted": True, "message": "If an active account exists for this email, a reset token has been generated."}
            uid, full_name, _ = row
            cur.execute(
                "UPDATE dwh.users SET reset_token_hash = %s, reset_expires_at = %s WHERE user_id = %s",
                (token_hash, exp, uid),
            )
        conn.commit()
    finally:
        conn.close()

    emailed = _try_send_smtp_email(
        email_clean,
        "SupplyPulse Password Reset Request",
        f"Hello {full_name},\n\nYour password reset token (valid 2 hours): {raw_token}\n",
    )
    res: dict[str, Any] = {
        "accepted": True,
        "email_dispatched": emailed,
        "message": "If an active account exists for this email, a reset token has been issued.",
    }
    if get_settings().environment != "production":
        res["dev_reset_token"] = raw_token
    return res


def complete_password_reset(work_email: str, reset_token: str, new_password: str) -> dict[str, Any]:
    ensure_auth_tables()
    if len(new_password or "") < 8:
        raise ValueError("Password must be at least 8 characters long.")
    email_clean = work_email.strip().lower()
    token_hash = _hash_token(reset_token.strip())

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id, reset_token_hash, reset_expires_at FROM dwh.users WHERE lower(work_email) = %s",
                (email_clean,),
            )
            row = cur.fetchone()
            if not row or not row[1] or row[1] != token_hash:
                raise ValueError("Invalid password reset token.")
            if row[2] and _utc(row[2]) < datetime.now(timezone.utc):
                raise ValueError("Password reset token has expired.")
            cur.execute(
                "UPDATE dwh.users SET password_hash = %s, reset_token_hash = NULL, reset_expires_at = NULL, updated_at = CURRENT_TIMESTAMP WHERE user_id = %s",
                (hash_password(new_password), row[0]),
            )
            cur.execute("UPDATE dwh.user_sessions SET revoked_at=CURRENT_TIMESTAMP WHERE user_id=%s", (row[0],))
        conn.commit()
        return {"status": "password_reset_complete", "work_email": email_clean}
    finally:
        conn.close()


def list_users() -> list[dict[str, Any]]:
    ensure_auth_tables()
    seed_demo_employees_if_dev()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT user_id, username, work_email, full_name, company, department,
                       role, status, created_at, last_login_at
                FROM dwh.users ORDER BY user_id ASC
            """)
            cols = [d[0] for d in cur.description]
            users = []
            for row in cur.fetchall():
                d = {k: (str(v) if isinstance(v, datetime) else v) for k, v in zip(cols, row)}
                d["permissions"] = get_permissions_for_role(d["role"])
                users.append(d)
            return users
    finally:
        conn.close()


def update_user(user_id: int, role: str | None = None, status: str | None = None) -> dict[str, Any]:
    ensure_auth_tables()
    if role is not None and role not in VALID_EMPLOYEE_ROLES:
        raise ValueError(f"role must be one of {VALID_EMPLOYEE_ROLES}")
    if status is not None and status not in ("active", "disabled", "pending_activation"):
        raise ValueError("status must be 'active', 'disabled', or 'pending_activation'")

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT role, status, username, work_email FROM dwh.users WHERE user_id = %s", (user_id,))
            row = cur.fetchone()
            if not row:
                raise LookupError(f"User {user_id} not found")
            new_role = role if role is not None else row[0]
            new_status = status if status is not None else row[1]
            cur.execute(
                "UPDATE dwh.users SET role = %s, status = %s, updated_at = CURRENT_TIMESTAMP WHERE user_id = %s",
                (new_role, new_status, user_id),
            )
            if new_role != row[0] or new_status != row[1]:
                cur.execute("UPDATE dwh.user_sessions SET revoked_at=CURRENT_TIMESTAMP WHERE user_id=%s", (user_id,))
        conn.commit()
        return {
            "user_id": user_id,
            "username": row[2],
            "work_email": row[3],
            "role": new_role,
            "status": new_status,
            "permissions": list(ROLE_PERMISSIONS.get(new_role, set())),
        }
    finally:
        conn.close()

