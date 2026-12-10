"""Incremental ingestion watermark tracking.

Stores last loaded watermark dates and status in raw.watermarks.
"""
from __future__ import annotations

import logging
from datetime import date

from supplypulse.db import get_connection

log = logging.getLogger("supplypulse.watermark")


def get_watermark(source_name: str, conn=None) -> date | None:
    """Get the latest watermark date for a data source, or None if never loaded."""
    should_close = False
    if conn is None:
        try:
            conn = get_connection()
            should_close = True
        except Exception:
            return None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT last_watermark_date FROM raw.watermarks WHERE source_name = %s",
                (source_name,),
            )
            row = cur.fetchone()
            if row and row[0]:
                return row[0]
            return None
    except Exception as exc:
        log.warning("Could not read watermark for %s (%s)", source_name, exc)
        return None
    finally:
        if should_close:
            conn.close()


def set_watermark(
    source_name: str,
    last_date: date,
    rows_ingested: int = 0,
    status: str = "ok",
    conn=None,
    *,
    replace_date: bool = False,
) -> None:
    """Upsert watermark record for a source."""
    should_close = False
    if conn is None:
        try:
            conn = get_connection()
            should_close = True
        except Exception:
            return
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO raw.watermarks (source_name, last_watermark_date, last_success_at, rows_ingested, status)
                VALUES (%s, %s, now(), %s, %s)
                ON CONFLICT (source_name) DO UPDATE SET
                    last_watermark_date = CASE WHEN %s THEN EXCLUDED.last_watermark_date
                        ELSE GREATEST(raw.watermarks.last_watermark_date, EXCLUDED.last_watermark_date) END,
                    last_success_at = now(),
                    rows_ingested = raw.watermarks.rows_ingested + EXCLUDED.rows_ingested,
                    status = EXCLUDED.status
                """,
                (source_name, last_date, rows_ingested, status, replace_date),
            )
        if should_close:
            conn.commit()
    except Exception as exc:
        if not should_close:
            raise
        log.warning("Could not update watermark for %s (%s)", source_name, exc)
    finally:
        if should_close:
            conn.close()

