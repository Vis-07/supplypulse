"""Database helpers.  CLI:  python -m supplypulse.db ping | init"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

try:
    import psycopg2
except ImportError:
    try:
        import psycopg as psycopg2
    except ImportError:
        psycopg2 = None
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from supplypulse.config import get_settings

log = logging.getLogger("supplypulse.db")
SQL_DIR = Path(__file__).resolve().parents[2] / "sql"


def get_engine() -> Engine:
    connect_args = {"connect_timeout": 3} if get_settings().database_url.drivername.startswith("postgres") else {}
    return create_engine(get_settings().database_url, pool_pre_ping=True, connect_args=connect_args)


def get_connection():
    s = get_settings()
    return psycopg2.connect(
        host=s.postgres_host, port=s.postgres_port, user=s.postgres_user,
        password=s.postgres_password, dbname=s.postgres_db,
        connect_timeout=3,
    )


def ping() -> str:
    with get_engine().connect() as conn:
        return conn.execute(text("SELECT version()")).scalar_one()


def init_schema() -> None:
    """Apply every sql/*.sql file (idempotent: all statements use IF NOT EXISTS)."""
    if get_settings().environment == "production":
        from alembic import command
        from alembic.config import Config
        command.upgrade(Config(str(SQL_DIR.parent / "alembic.ini")), "head")
        return
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            for f in sorted(SQL_DIR.glob("*.sql")):
                if f.name.startswith("00_"):
                    continue
                log.info("applying %s", f.name)
                cur.execute(f.read_text(encoding="utf-8"))
            from supplypulse.data_gen.sample_integrity import repair_sample
            from supplypulse.data_gen.sample_receipts import restore_receipts
            restore_receipts(cur)
            repair_sample(cur)
            cur.execute("ALTER TABLE dwh.supplier_components VALIDATE CONSTRAINT sourcing_share_fraction")
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["ping", "init"])
    cmd = ap.parse_args().command
    if cmd == "ping":
        print(ping())
    else:
        init_schema()
        print("schema applied")
