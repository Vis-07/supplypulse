"""Versioned feature-table schema; runtime publishers perform data writes only."""
from pathlib import Path

from alembic import op

revision = "010_feature_contract"
down_revision = "009_operations_integration"
branch_labels = None
depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql" / "08_feature_contract.sql").read_text())


def downgrade():
    raise RuntimeError("Retain feature history; restore a reviewed backup")
