from pathlib import Path

from alembic import op

revision = "019_delivery_promises"
down_revision = "018_planner_inbox"
branch_labels = depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql/19_delivery_promises.sql").read_text())


def downgrade():
    op.drop_table("delivery_promises", schema="serving")
