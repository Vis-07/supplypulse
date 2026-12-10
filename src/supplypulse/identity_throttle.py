"""Shared login failure window for production API replicas."""
from fastapi import HTTPException

from supplypulse.db import get_connection


def throttle(key, operation):
    conn = None
    try:
        conn = get_connection()
        with conn.cursor() as cur:
            cur.execute("INSERT INTO dwh.login_throttle(identity_key) VALUES (%s) ON CONFLICT DO NOTHING", (key,))
            cur.execute("SELECT locked_until>now() FROM dwh.login_throttle WHERE identity_key=%s FOR UPDATE", (key,))
            locked = bool(cur.fetchone()[0])
            if operation == "clear":
                cur.execute("DELETE FROM dwh.login_throttle WHERE identity_key=%s", (key,))
            elif operation == "fail":
                cur.execute("""UPDATE dwh.login_throttle SET
                    failures=CASE WHEN window_start<now()-interval '15 minutes' THEN 1 ELSE failures+1 END,
                    window_start=CASE WHEN window_start<now()-interval '15 minutes' THEN now() ELSE window_start END
                    WHERE identity_key=%s RETURNING failures""", (key,))
                if cur.fetchone()[0] >= 5:
                    cur.execute("UPDATE dwh.login_throttle SET locked_until=now()+interval '5 minutes',failures=0 WHERE identity_key=%s", (key,))
                    locked = True
        conn.commit()
        if locked and operation != "clear":
            raise HTTPException(429, "Too many failed login attempts; try again later")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "Identity service unavailable") from exc
    finally:
        if conn is not None:
            conn.close()
