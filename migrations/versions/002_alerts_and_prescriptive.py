"""002_alerts_and_prescriptive

Revision ID: 002_alerts_and_prescriptive
Revises: 001_initial_schema
Create Date: 2026-11-04 01:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

revision: str = '002_alerts_and_prescriptive'
down_revision: str | None = '001_initial_schema'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Formally track schema evolution via Alembic instead of raw ALTER TABLE
    op.execute("ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS warehouse_id TEXT;")
    op.execute("ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS driver_supplier_id TEXT;")
    op.execute("ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS confirmed_signals TEXT;")
    op.execute("ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS as_of_date DATE;")
    op.execute("ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS expected_loss NUMERIC(14,2);")
    op.execute("ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS prescriptive_action_options JSONB;")
    op.execute("ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS assigned_owner TEXT;")
    op.execute("ALTER TABLE serving.risk_scores_supplier ADD COLUMN IF NOT EXISTS port_sub FLOAT;")
    op.execute("ALTER TABLE serving.risk_scores_supplier ADD COLUMN IF NOT EXISTS rule_score FLOAT;")


def downgrade() -> None:
    op.execute("ALTER TABLE serving.alerts DROP COLUMN IF EXISTS prescriptive_action_options;")
    op.execute("ALTER TABLE serving.alerts DROP COLUMN IF EXISTS expected_loss;")
    op.execute("ALTER TABLE serving.alerts DROP COLUMN IF EXISTS confirmed_signals;")
    op.execute("ALTER TABLE serving.alerts DROP COLUMN IF EXISTS driver_supplier_id;")
    op.execute("ALTER TABLE serving.alerts DROP COLUMN IF EXISTS warehouse_id;")

