"""006_auth_users_requests_sessions

Revision ID: 006_auth_users_requests_sessions
Revises: 005_add_ingested_at_to_operational_tables
Create Date: 2026-11-10 17:52:00.000000

"""
from collections.abc import Sequence

from alembic import op

revision: str = "006_auth_users_requests_sessions"
down_revision: str | None = "005_add_ingested_at_to_operational_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("""
        CREATE SCHEMA IF NOT EXISTS dwh;

        CREATE TABLE IF NOT EXISTS dwh.users (
            user_id SERIAL PRIMARY KEY,
            username TEXT UNIQUE NOT NULL,
            work_email TEXT UNIQUE NOT NULL,
            full_name TEXT NOT NULL,
            company TEXT DEFAULT 'SupplyPulse Enterprise',
            department TEXT DEFAULT 'Supply Chain Operations',
            role TEXT NOT NULL CHECK (role IN ('viewer', 'planner', 'manager', 'admin')),
            password_hash TEXT,
            status TEXT NOT NULL DEFAULT 'pending_activation' CHECK (status IN ('pending_activation', 'active', 'disabled')),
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
        CREATE INDEX IF NOT EXISTS ix_user_sessions_active ON dwh.user_sessions (session_id) WHERE revoked_at IS NULL;
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS dwh.user_sessions;")
    op.execute("DROP TABLE IF EXISTS dwh.access_requests;")
    op.execute("DROP TABLE IF EXISTS dwh.users;")

