from pathlib import Path

from alembic import op

revision = "020_mitigation_proposals"
down_revision = "019_delivery_promises"
branch_labels = depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql/20_mitigation_proposals.sql").read_text())


def downgrade():
    op.drop_table("mitigation_proposals", schema="serving")
    op.drop_column("mitigation_actions", "proposal_version", schema="serving")
