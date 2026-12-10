"""Per-scoring-run model versions, timestamp and input fingerprints."""
from pathlib import Path

from alembic import op

revision = "011_score_lineage"
down_revision = "010_feature_contract"
branch_labels = None
depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql" / "09_score_lineage.sql").read_text())


def downgrade():
    raise RuntimeError("Retain scoring lineage; use a reviewed restore")
