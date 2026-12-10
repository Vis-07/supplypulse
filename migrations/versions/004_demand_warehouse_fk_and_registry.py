"""004_demand_warehouse_fk_and_registry

Revision ID: 004_demand_warehouse_fk_and_registry
Revises: 003_lineage_and_carrier_fallback
Create Date: 2026-11-05 18:45:00.000000

"""
from collections.abc import Sequence

from alembic import op

revision: str = '004_demand_warehouse_fk_and_registry'
down_revision: str | None = '003_lineage_and_carrier_fallback'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. Enforce foreign key from fact_demand_daily to dim_warehouse
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'fk_demand_warehouse'
            ) THEN
                ALTER TABLE dwh.fact_demand_daily
                ADD CONSTRAINT fk_demand_warehouse
                FOREIGN KEY (warehouse_id) REFERENCES dwh.dim_warehouse(warehouse_id);
            END IF;
        END $$;
    """)

    # 2. Create ERP ingestion file registry to prevent duplicate processing
    op.execute("""
        CREATE TABLE IF NOT EXISTS dwh.erp_ingestion_registry (
            registry_id SERIAL PRIMARY KEY,
            file_name TEXT NOT NULL,
            file_checksum TEXT NOT NULL UNIQUE,
            entity_type TEXT NOT NULL,
            source_system TEXT NOT NULL,
            batch_id TEXT NOT NULL,
            row_count INT NOT NULL,
            valid_count INT NOT NULL,
            rejected_count INT NOT NULL,
            status TEXT NOT NULL,
            error_message TEXT,
            ingested_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_erp_registry_checksum ON dwh.erp_ingestion_registry (file_checksum);
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS dwh.erp_ingestion_registry;")
    op.execute("ALTER TABLE dwh.fact_demand_daily DROP CONSTRAINT IF EXISTS fk_demand_warehouse;")

