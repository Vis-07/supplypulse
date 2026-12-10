"""001_initial_schema

Revision ID: 001_initial_schema
Revises: None
Create Date: 2026-11-04 00:00:00.000000

"""
from collections.abc import Sequence
from pathlib import Path

from alembic import op

revision: str = '001_initial_schema'
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Executes the baseline schema creation idempotently
    sql_dir = Path(__file__).resolve().parents[2] / "sql"
    init_sql = (sql_dir / "01_init_schema.sql").read_text(encoding="utf-8")
    op.execute(init_sql)


def downgrade() -> None:
    op.execute("DROP SCHEMA IF EXISTS serving CASCADE")
    op.execute("DROP SCHEMA IF EXISTS features CASCADE")
    op.execute("DROP SCHEMA IF EXISTS dwh CASCADE")
    op.execute("DROP SCHEMA IF EXISTS staging CASCADE")
    op.execute("DROP SCHEMA IF EXISTS raw CASCADE")

