"""Versioned supplier order and shipment plans."""
from pathlib import Path

from alembic import op

revision = "015_receipt_plans"
down_revision = "014_intervention_quotes"
branch_labels = None
depends_on = None


def upgrade():
    op.execute((Path(__file__).resolve().parents[2] / "sql" / "15_receipt_plans.sql").read_text(encoding="utf-8"))


def downgrade():
    op.execute("DROP TRIGGER preserve_legacy_plan ON dwh.fact_orders")
    op.execute("DROP TRIGGER preserve_legacy_plan ON dwh.fact_shipments")
    op.execute("DROP FUNCTION dwh.preserve_legacy_receipt_plan()")
    op.execute("DROP VIEW dwh.legacy_order_plan")
    op.execute("DROP TABLE dwh.order_plan_revision, dwh.shipment_plan_revision")
    op.execute("ALTER TABLE dwh.fact_orders DROP COLUMN source_updated_at")
    op.execute("ALTER TABLE dwh.fact_shipments DROP COLUMN source_updated_at")
    op.execute("ALTER TABLE features.stockpoint_daily DROP COLUMN unscheduled_qty, DROP COLUMN unknown_qty_orders")
