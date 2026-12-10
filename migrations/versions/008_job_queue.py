"""Durable pipeline queue and shared production login throttle."""
from pathlib import Path

from alembic import op

revision = "008_job_queue"
down_revision = "007_operational_hardening"
branch_labels = None
depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql" / "06_job_queue.sql").read_text())


def downgrade():
    raise RuntimeError("Retain job audit history; use a reviewed database restore for rollback")
