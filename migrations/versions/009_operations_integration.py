"""Scheduler, feed ingestion health, model provenance and notification leases."""
from pathlib import Path

from alembic import op

revision = "009_operations_integration"
down_revision = "008_job_queue"
branch_labels = None
depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql" / "07_operations_integration.sql").read_text())


def downgrade():
    raise RuntimeError("Preserve operational history; use a verified backup restore")
