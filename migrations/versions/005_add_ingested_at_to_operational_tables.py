"""005_add_ingested_at_to_operational_tables

Revision ID: 005_add_ingested_at_to_operational_tables
Revises: 004_demand_warehouse_fk_and_registry
Create Date: 2026-11-05 21:30:00.000000

"""
from collections.abc import Sequence

from alembic import op

revision: str = '005_add_ingested_at_to_operational_tables'
down_revision: str | None = '004_demand_warehouse_fk_and_registry'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Add ingested_at timestamp column to all operational entities as nullable without default.
    # This prevents existing historical records from being falsely populated with migration-execution time.
    op.execute("ALTER TABLE dwh.dim_supplier ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMP WITH TIME ZONE;")
    op.execute("ALTER TABLE dwh.fact_orders ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMP WITH TIME ZONE;")
    op.execute("ALTER TABLE dwh.fact_shipments ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMP WITH TIME ZONE;")
    op.execute("ALTER TABLE dwh.fact_inventory_daily ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMP WITH TIME ZONE;")
    op.execute("ALTER TABLE dwh.fact_demand_daily ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMP WITH TIME ZONE;")

    # 2. Backfill timestamps ONLY where genuine ingestion timestamps can be recovered from erp_ingestion_registry,
    # strictly filtered by matching entity_type to prevent cross-entity timestamp contamination when batches share IDs.
    op.execute("""
        UPDATE dwh.fact_orders o
        SET ingested_at = sub.max_ingested_at
        FROM (
            SELECT batch_id, max(ingested_at) AS max_ingested_at
            FROM dwh.erp_ingestion_registry
            WHERE entity_type = 'orders' AND status = 'SUCCESS'
            GROUP BY batch_id
        ) sub
        WHERE o.batch_id = sub.batch_id AND o.ingested_at IS NULL;

        UPDATE dwh.fact_shipments s
        SET ingested_at = sub.max_ingested_at
        FROM (
            SELECT batch_id, max(ingested_at) AS max_ingested_at
            FROM dwh.erp_ingestion_registry
            WHERE entity_type = 'shipments' AND status = 'SUCCESS'
            GROUP BY batch_id
        ) sub
        WHERE s.batch_id = sub.batch_id AND s.ingested_at IS NULL;

        UPDATE dwh.fact_inventory_daily i
        SET ingested_at = sub.max_ingested_at
        FROM (
            SELECT batch_id, max(ingested_at) AS max_ingested_at
            FROM dwh.erp_ingestion_registry
            WHERE entity_type = 'inventory' AND status = 'SUCCESS'
            GROUP BY batch_id
        ) sub
        WHERE i.batch_id = sub.batch_id AND i.ingested_at IS NULL;

        UPDATE dwh.fact_demand_daily d
        SET ingested_at = sub.max_ingested_at
        FROM (
            SELECT batch_id, max(ingested_at) AS max_ingested_at
            FROM dwh.erp_ingestion_registry
            WHERE entity_type = 'demand' AND status = 'SUCCESS'
            GROUP BY batch_id
        ) sub
        WHERE d.batch_id = sub.batch_id AND d.ingested_at IS NULL;

        UPDATE dwh.dim_supplier s
        SET ingested_at = sub.max_ingested_at
        FROM (
            SELECT batch_id, max(ingested_at) AS max_ingested_at
            FROM dwh.erp_ingestion_registry
            WHERE entity_type = 'suppliers' AND status = 'SUCCESS'
            GROUP BY batch_id
        ) sub
        WHERE s.batch_id = sub.batch_id AND s.ingested_at IS NULL;
    """)

    # 3. Set DEFAULT CURRENT_TIMESTAMP for future operational inserts only
    op.execute("ALTER TABLE dwh.dim_supplier ALTER COLUMN ingested_at SET DEFAULT CURRENT_TIMESTAMP;")
    op.execute("ALTER TABLE dwh.fact_orders ALTER COLUMN ingested_at SET DEFAULT CURRENT_TIMESTAMP;")
    op.execute("ALTER TABLE dwh.fact_shipments ALTER COLUMN ingested_at SET DEFAULT CURRENT_TIMESTAMP;")
    op.execute("ALTER TABLE dwh.fact_inventory_daily ALTER COLUMN ingested_at SET DEFAULT CURRENT_TIMESTAMP;")
    op.execute("ALTER TABLE dwh.fact_demand_daily ALTER COLUMN ingested_at SET DEFAULT CURRENT_TIMESTAMP;")


def downgrade() -> None:
    op.execute("ALTER TABLE dwh.fact_demand_daily DROP COLUMN IF EXISTS ingested_at;")
    op.execute("ALTER TABLE dwh.fact_inventory_daily DROP COLUMN IF EXISTS ingested_at;")
    op.execute("ALTER TABLE dwh.fact_shipments DROP COLUMN IF EXISTS ingested_at;")
    op.execute("ALTER TABLE dwh.fact_orders DROP COLUMN IF EXISTS ingested_at;")
    op.execute("ALTER TABLE dwh.dim_supplier DROP COLUMN IF EXISTS ingested_at;")

