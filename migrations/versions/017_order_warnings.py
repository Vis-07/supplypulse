"""Shadow observations and warehouse-specific order warning episodes."""
from pathlib import Path

from alembic import op

revision = "017_order_warnings"
down_revision = "016_stockpoint_gaps"
branch_labels = None
depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql" / "17_order_warnings.sql").read_text(encoding="utf-8"))


def downgrade():
    # A downgrade with recorded order alerts needs explicit retention of planner decisions.
    op.execute("ALTER TABLE serving.alerts DROP CONSTRAINT alerts_entity_type_check")
    op.execute("ALTER TABLE serving.alerts ADD CONSTRAINT alerts_entity_type_check "
               "CHECK (entity_type IN ('component', 'supplier', 'shipment'))")
    op.execute("DROP TABLE serving.order_warning_observations, serving.order_warning_runs")
    op.execute("ALTER TABLE serving.alerts DROP COLUMN is_shadow")
