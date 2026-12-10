"""003_lineage_and_carrier_fallback

Revision ID: 003_lineage_and_carrier_fallback
Revises: 002_alerts_and_prescriptive
Create Date: 2026-11-05 12:00:00.000000

"""
from collections.abc import Sequence

from alembic import op

revision: str = '003_lineage_and_carrier_fallback'
down_revision: str | None = '002_alerts_and_prescriptive'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Add lineage tracking columns to dim_supplier, fact_inventory_daily, fact_demand_daily
    op.execute("ALTER TABLE dwh.dim_supplier ADD COLUMN IF NOT EXISTS source TEXT;")
    op.execute("ALTER TABLE dwh.dim_supplier ADD COLUMN IF NOT EXISTS batch_id TEXT;")
    op.execute("ALTER TABLE dwh.fact_inventory_daily ADD COLUMN IF NOT EXISTS source TEXT;")
    op.execute("ALTER TABLE dwh.fact_inventory_daily ADD COLUMN IF NOT EXISTS batch_id TEXT;")
    op.execute("ALTER TABLE dwh.fact_demand_daily ADD COLUMN IF NOT EXISTS source TEXT;")
    op.execute("ALTER TABLE dwh.fact_demand_daily ADD COLUMN IF NOT EXISTS batch_id TEXT;")

    # 2. Seed universal default fallback carrier
    op.execute("""
        INSERT INTO dwh.dim_carrier (carrier_id, carrier_name, mode, on_time_rate_baseline)
        VALUES ('CARRIER_GEN', 'Generic Default Carrier', 'sea', 0.85)
        ON CONFLICT (carrier_id) DO NOTHING;
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE dwh.fact_demand_daily DROP COLUMN IF EXISTS batch_id;")
    op.execute("ALTER TABLE dwh.fact_demand_daily DROP COLUMN IF EXISTS source;")
    op.execute("ALTER TABLE dwh.fact_inventory_daily DROP COLUMN IF EXISTS batch_id;")
    op.execute("ALTER TABLE dwh.fact_inventory_daily DROP COLUMN IF EXISTS source;")
    op.execute("ALTER TABLE dwh.dim_supplier DROP COLUMN IF EXISTS batch_id;")
    op.execute("ALTER TABLE dwh.dim_supplier DROP COLUMN IF EXISTS source;")

