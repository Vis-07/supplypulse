"""Preserve signed model contributions separately from relative evidence weights."""
from pathlib import Path

from alembic import op

revision = "012_driver_attribution"
down_revision = "011_score_lineage"
branch_labels = None
depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql" / "10_driver_attribution.sql").read_text())


def downgrade():
    op.execute("""ALTER TABLE serving.alert_evidence DROP COLUMN IF EXISTS raw_shap,
                  DROP COLUMN IF EXISTS explanation_scale""")
