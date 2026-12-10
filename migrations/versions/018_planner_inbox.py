"""Dated inbox context and planner disposition."""
from pathlib import Path

from alembic import op

revision = "018_planner_inbox"
down_revision = "017_order_warnings"
branch_labels = depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql/18_planner_inbox.sql").read_text(encoding="utf-8"))


def downgrade():
    op.execute("ALTER TABLE serving.alerts DROP COLUMN IF EXISTS review_outcome, DROP COLUMN IF EXISTS planning_context")
