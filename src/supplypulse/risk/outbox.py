"""Durable event notifications with short DB leases and at-least-once delivery."""
from __future__ import annotations

import json
import os
import time
import uuid

from supplypulse.db import get_connection


def validate_delivery_settings():
    if os.getenv("ENVIRONMENT") != "production":
        return
    channels = os.getenv("ALERT_CHANNELS", "email").split(",")
    if not channels or any(c not in ("email", "slack") for c in channels):
        raise ValueError("ALERT_CHANNELS must specify email and/or slack")
    if not os.getenv("PUBLIC_BASE_URL", "").startswith("https://"):
        raise ValueError("Production delivery requires PUBLIC_BASE_URL HTTPS")
    if not os.getenv("DELIVERY_APPROVAL_REFERENCE", "").strip():
        raise ValueError("Delivery requires a staging verification/approval reference")
    if "email" in channels:
        for name in ("SMTP_HOST", "SMTP_FROM", "ALERT_RECIPIENT_EMAIL", "CRITICAL_ALERT_EMAIL"):
            value = os.getenv(name, "")
            if not value or value.endswith(".local") or value == "localhost":
                raise ValueError("Missing production setting: " + name)
            if name != "SMTP_HOST" and ("@" not in value or "\n" in value or "\r" in value):
                raise ValueError("Invalid email setting: " + name)
        if os.getenv("SMTP_STARTTLS", "false").lower() != "true":
            raise ValueError("Production SMTP requires TLS")
    if "slack" in channels and not os.getenv("SLACK_WEBHOOK_URL", "").startswith("https://"):
        raise ValueError("Slack channel requires an HTTPS webhook")


def enqueue(cur, alert):
    if alert.get("is_shadow"):
        return
    # One notification per severity per alert lifetime. Critical escalation bypasses
    # acknowledgement; repeated same-severity evidence never re-notifies.
    event = "severity:" + alert.get("new_level", "high")
    channels = os.getenv("ALERT_CHANNELS", "email" + (",slack" if os.getenv("SLACK_WEBHOOK_URL") else "")).split(",")
    for channel in channels:
        payload = dict(alert)
        if channel == "email":
            recipient = os.getenv("CRITICAL_ALERT_EMAIL" if alert.get("new_level") == "critical" else "ALERT_RECIPIENT_EMAIL")
            if recipient:
                payload["recipient"] = recipient
        cur.execute("""INSERT INTO serving.notification_outbox(alert_id,channel,event_key,payload)
            SELECT %s,%s,%s,%s::jsonb WHERE NOT EXISTS
              (SELECT 1 FROM serving.notification_outbox WHERE alert_id=%s AND channel=%s
               AND (event_key=%s OR (event_key='initial' AND payload->>'new_level'=%s)))
            ON CONFLICT(alert_id,channel,event_key) DO NOTHING""",
                    (alert["alert_id"], channel, event, json.dumps(payload, default=str),
                     alert["alert_id"], channel, event, alert.get("new_level", "high")))


def claim():
    token = uuid.uuid4().hex
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""WITH candidate AS (
                SELECT notification_id FROM serving.notification_outbox
                WHERE status='pending' AND next_retry_at<=now()
                  AND (lease_until IS NULL OR lease_until<now())
                ORDER BY notification_id FOR UPDATE SKIP LOCKED LIMIT 1)
                UPDATE serving.notification_outbox o SET lease_token=%s,
                    lease_until=now()+interval '2 minutes',attempts=attempts+1
                FROM candidate c WHERE o.notification_id=c.notification_id
                RETURNING o.notification_id,o.channel,o.payload,o.attempts""", (token,))
            row = cur.fetchone()
        conn.commit()
        return (token, row) if row else None
    finally:
        conn.close()


def finalize(token, nid, attempts, ok):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""UPDATE serving.notification_outbox SET status=%s,
                delivered_at=CASE WHEN %s THEN now() ELSE NULL END,
                next_retry_at=now()+(%s * interval '1 second'),last_error=%s,
                lease_token=NULL,lease_until=NULL WHERE notification_id=%s AND lease_token=%s""",
                        ("delivered" if ok else ("failed" if attempts >= 8 else "pending"), ok,
                         min(3600, 30 * 2 ** min(attempts - 1, 7)),
                         None if ok else "Provider delivery failed", nid, token))
        conn.commit()
    finally:
        conn.close()


def deliver_pending(limit=50):
    from supplypulse.risk.delivery import send_email_alert, send_slack_alert
    if os.getenv("ERP_PILOT_WAREHOUSE"):
        return {"status": "shadow", "processed": 0}
    if os.getenv("ALERT_DELIVERY_ENABLED", "false").lower() != "true":
        return {"status": "disabled", "processed": 0}
    validate_delivery_settings()
    processed = 0
    for _ in range(limit):
        item = claim()
        if not item:
            break
        token, (nid, channel, payload, attempts) = item
        payload = json.loads(payload) if isinstance(payload, str) else payload
        payload["notification_id"] = nid
        try:
            # No DB transaction remains open during network I/O.
            ok = (send_email_alert if channel == "email" else send_slack_alert)(payload)
        except Exception:
            ok = False
        finalize(token, nid, attempts, ok)
        processed += 1
    return {"status": "ok", "processed": processed}


if __name__ == "__main__":
    while True:
        try:
            print(json.dumps(deliver_pending()), flush=True)
        except Exception as exc:
            print("Outbox unavailable:", type(exc).__name__, flush=True)
        time.sleep(10)
