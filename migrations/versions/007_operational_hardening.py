"""Transactional notifications, prediction history, UI sessions and mitigation lifecycle."""
from pathlib import Path

from alembic import op

revision = "007_operational_hardening"
down_revision = "006_auth_users_requests_sessions"
branch_labels = None
depends_on = None


def upgrade():
    sql_dir = Path(__file__).resolve().parents[2] / "sql"
    for name in ("02_external_extra.sql", "03_pipeline_tables.sql", "04_alert_snooze.sql", "05_operational_hardening.sql"):
        op.execute((sql_dir / name).read_text(encoding="utf-8"))


def downgrade():
    raise RuntimeError("Operational audit history must be retained; restore a reviewed backup for rollback")
