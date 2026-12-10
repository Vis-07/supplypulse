"""Add dated ERP receipt lots and cumulative order-state observations."""
from pathlib import Path

from alembic import op

revision = "013_receipt_events"
down_revision = "012_driver_attribution"
branch_labels = None
depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql" / "11_receipt_events.sql").read_text())


def downgrade():
    op.execute("DROP TABLE dwh.order_state_daily")
    op.execute("ALTER TABLE dwh.fact_shipments DROP COLUMN qty_shipped, DROP COLUMN qty_received")
    op.execute("ALTER TABLE dwh.fact_orders DROP COLUMN state_date")
