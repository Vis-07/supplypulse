"""Shared PostgreSQL-backed UI sessions; the cookie contains only an opaque ID."""
import json
import secrets
from datetime import datetime, timedelta, timezone

from flask.sessions import SessionInterface, SessionMixin
from werkzeug.datastructures import CallbackDict

from supplypulse.db import get_connection


class ServerSession(CallbackDict, SessionMixin):
    def __init__(self, data=None, sid=None):
        super().__init__(data, lambda obj: setattr(obj, "modified", True))
        self.sid = sid or secrets.token_urlsafe(32)
        self.modified = False


class DatabaseSessionInterface(SessionInterface):
    def open_session(self, app, request):
        sid = request.cookies.get(self.get_cookie_name(app))
        if not sid:
            return ServerSession()
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT data FROM serving.ui_sessions WHERE session_id=%s AND expires_at>now()", (sid,))
                row = cur.fetchone()
            return ServerSession(row[0], sid) if row else ServerSession()
        finally:
            conn.close()

    def save_session(self, app, session, response):
        if not session.modified:
            return
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                if not session:
                    cur.execute("DELETE FROM serving.ui_sessions WHERE session_id=%s", (session.sid,))
                else:
                    expiry = datetime.now(timezone.utc) + timedelta(hours=24)
                    cur.execute("""INSERT INTO serving.ui_sessions(session_id,data,expires_at)
                        VALUES (%s,%s::jsonb,%s) ON CONFLICT(session_id)
                        DO UPDATE SET data=EXCLUDED.data, expires_at=EXCLUDED.expires_at""",
                        (session.sid, json.dumps(dict(session)), expiry))
            conn.commit()
        finally:
            conn.close()
        if not session:
            response.delete_cookie(self.get_cookie_name(app))
        else:
            response.set_cookie(self.get_cookie_name(app), session.sid, httponly=True,
                                secure=self.get_cookie_secure(app), samesite="Strict", max_age=86400)

    def regenerate(self, session):
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM serving.ui_sessions WHERE session_id=%s", (session.sid,))
            conn.commit()
        finally:
            conn.close()
        session.sid = secrets.token_urlsafe(32)
        session.modified = True
