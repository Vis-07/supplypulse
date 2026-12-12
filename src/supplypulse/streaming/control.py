import os

from sqlalchemy import text

from supplypulse.config import get_settings


def enabled():
    cfg = get_settings()
    return (
        os.getenv("STREAMING_ENABLED") == "true"
        and cfg.environment == "demo"
        and cfg.postgres_db.startswith("supplypulse_demo_stream")
    )


def toggle(conn, running: bool):
    conn.execute(
        text("""UPDATE serving.stream_control SET running=:run,
        generation=generation+CASE WHEN :run AND NOT running THEN 1 ELSE 0 END,
        sent=CASE WHEN :run AND NOT running THEN 0 ELSE sent END"""),
        {"run": running},
    )
