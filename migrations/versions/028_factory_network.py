"""Synthetic supply agreements, warehouse routes and resource commitments."""
from pathlib import Path

from alembic import op

revision = "028_factory_network"
down_revision = "027_sample_integrity"
branch_labels = depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql/28_factory_network.sql").read_text(encoding="utf8"))


def downgrade():
    op.execute("DROP FUNCTION dwh.seed_factory_network()")
    op.execute("DROP VIEW dwh.available_interventions")
    op.execute("DROP TABLE dwh.factory_allocations, dwh.factory_routes, dwh.factory_contracts")
