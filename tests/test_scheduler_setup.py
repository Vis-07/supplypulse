"""The scheduler must leave the running event queue free to read and write."""

from sqlalchemy import event, text

from supplypulse.db import get_engine
from supplypulse.streaming.business import setup


def test_initialized_scheduler_setup_is_read_only(db_ready):
    with get_engine().connect() as conn, conn.begin() as transaction:
        setup(conn)
        original = conn.scalar(text("SELECT config FROM serving.business_control WHERE id=1"))
        statements = []

        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement.strip().upper())

        event.listen(conn, "before_cursor_execute", record)
        try:
            setup(conn)
        finally:
            event.remove(conn, "before_cursor_execute", record)
        assert statements and all(s.startswith("SELECT") and "FOR UPDATE" not in s for s in statements)
        assert original == conn.scalar(text("SELECT config FROM serving.business_control WHERE id=1"))
        transaction.rollback()
