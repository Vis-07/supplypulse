"""Run once as migration owner; runtime role has data access but no schema DDL."""
import os

try:
    from psycopg2 import sql
except ImportError:
    from psycopg import sql

from supplypulse.db import get_connection

password = os.environ["POSTGRES_RUNTIME_PASSWORD"]
if len(password) < 24:
    raise SystemExit("Runtime password must be at least 24 characters")
role = os.getenv("POSTGRES_RUNTIME_USER", "supplypulse_runtime")
with get_connection() as conn, conn.cursor() as cur:
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,))
    if not cur.fetchone():
        cur.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
    cur.execute(sql.SQL("ALTER ROLE {} WITH PASSWORD %s NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION").format(sql.Identifier(role)), (password,))
    for schema in ("dwh", "features", "serving"):
        cur.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(schema), sql.Identifier(role)))
        cur.execute(sql.SQL("GRANT SELECT,INSERT,UPDATE,DELETE,TRUNCATE ON ALL TABLES IN SCHEMA {} TO {}").format(sql.Identifier(schema), sql.Identifier(role)))
        cur.execute(sql.SQL("GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA {} TO {}").format(sql.Identifier(schema), sql.Identifier(role)))
    cur.execute(sql.SQL("REVOKE UPDATE,DELETE,TRUNCATE ON serving.audit_log FROM {}").format(sql.Identifier(role)))
print("Runtime data-role grants applied; no schema-owner or superuser access granted.")
