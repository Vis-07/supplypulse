"""Correct identified synthetic receipts and enforce fractional sourcing weights."""
from pathlib import Path

from alembic import op

from supplypulse.data_gen.sample_integrity import repair_sample

revision = "027_sample_integrity"
down_revision = "026_live_notifications"
branch_labels = depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql/27_sample_integrity.sql").read_text())
    if not op.get_context().as_sql:
        with op.get_bind().connection.cursor() as cur:
            repair_sample(cur)
    op.execute("ALTER TABLE dwh.supplier_components VALIDATE CONSTRAINT sourcing_share_fraction")


def downgrade():
    # Preserve corrected business values. Restore the pre-upgrade backup for a full data rollback.
    op.execute("ALTER TABLE dwh.supplier_components DROP CONSTRAINT sourcing_share_fraction")
    op.execute("DROP TABLE dwh.sample_receipt_inferences")
