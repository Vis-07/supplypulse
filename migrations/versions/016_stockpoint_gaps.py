"""Expose gaps in the daily observations used for warehouse alerts."""
from pathlib import Path

from alembic import op

revision = "016_stockpoint_gaps"
down_revision = "015_receipt_plans"
branch_labels = None
depends_on = None


def upgrade():
    sql = Path(__file__).resolve().parents[2] / "sql" / "16_stockpoint_gaps.sql"
    op.execute(sql.read_text(encoding="utf-8"))


def downgrade():
    op.execute("DROP FUNCTION serving.stockpoint_snapshot_gaps()")
