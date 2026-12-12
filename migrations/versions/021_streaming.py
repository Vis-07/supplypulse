from pathlib import Path

from alembic import op

revision = "021_streaming"
down_revision = "020_mitigation_proposals"
branch_labels = depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql/21_streaming.sql").read_text())


def downgrade():
    for table in ("processed_events", "stream_workers", "stream_control"):
        op.drop_table(table, schema="serving")
