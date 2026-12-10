"""Dated offers for conditional stockpoint interventions."""
from pathlib import Path

from alembic import op

revision = "014_intervention_quotes"
down_revision = "013_receipt_events"
branch_labels = None
depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql" / "12_intervention_quotes.sql").read_text(encoding="utf-8"))


def downgrade():
    op.execute("DROP TABLE dwh.intervention_quotes")
