"""Alert notification delivery engine: SMTP Email (MailHog compatible) and Slack/Webhook.

Delivers multi-channel alert notifications containing:
- Disruption severity badge and risk level
- Expected loss ($) and root-cause drivers
- Recommended prescriptive action with estimated cost and savings
"""
from __future__ import annotations

import logging
import os
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from typing import Any
from urllib.parse import urlencode

import requests

from supplypulse.formatting import inr
from supplypulse.mail import send_message

log = logging.getLogger("supplypulse.delivery")

SMTP_FROM = os.getenv("SMTP_FROM", "alerts@supplypulse.local")
DEFAULT_ALERT_EMAIL = os.getenv("ALERT_RECIPIENT_EMAIL", "planner@supplypulse.local")
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")


def alert_url(alert):
    base = os.getenv("PUBLIC_BASE_URL", "http://localhost:8050").rstrip("/")
    if os.getenv("ENVIRONMENT") == "production" and not base.startswith("https://"):
        raise ValueError("PUBLIC_BASE_URL must use HTTPS in production")
    return base + "/app/alerts?" + urlencode({"alert_id": alert.get("alert_id", "")})


def _loss_display(alert: dict[str, Any]) -> str:
    loss = alert.get("expected_loss")
    return inr(loss) if loss is not None else "Unavailable"


def send_email_alert(alert: dict[str, Any], recipient: str | None = None) -> bool:
    """Send an HTML + Text alert email via SMTP (MailHog compatible)."""
    link = alert_url(alert)
    to_addr = recipient or alert.get("recipient") or DEFAULT_ALERT_EMAIL
    entity = alert.get("entity_id", "Unknown")
    level = alert.get("new_level", "high").upper()
    score = alert.get("score", 0.0)
    loss = _loss_display(alert)
    action = alert.get("recommended_action", "Investigate stock cover.")

    subject = f"[SupplyPulse {level}] Alert #{alert.get('alert_id', '')} - {alert.get('entity_type', '')} {entity}"

    text_body = f"""SupplyPulse Early Warning Alert
--------------------------------
Alert ID: #{alert.get('alert_id', '')}
Entity: {alert.get('entity_type', '')} {entity}
Risk Level: {level} (Score: {score:.1f}/100)
Expected Loss: {loss}
Warehouse: {alert.get('warehouse_id', 'All')}
Primary Supplier: {alert.get('driver_supplier_id', 'N/A')}

RECOMMENDED ACTION:
{action}

Please review in the SupplyPulse Dashboard: {link}
"""

    entity = escape(str(entity))
    action = escape(str(action))
    html_body = f"""<!DOCTYPE html>
<html>
<body style="font-family: Arial, sans-serif; color: #1f2d3d; line-height: 1.5;">
  <div style="background-color: #f8f9fa; padding: 20px; border-radius: 8px; border-left: 6px solid {'#b3202a' if level == 'CRITICAL' else '#e0602a'};">
    <h2 style="margin-top: 0; color: {'#b3202a' if level == 'CRITICAL' else '#e0602a'};">
      ⚠️ SupplyPulse Risk Alert: {level}
    </h2>
    <table style="width: 100%; border-collapse: collapse; margin: 15px 0;">
      <tr><td style="padding: 6px; font-weight: bold; width: 140px;">Entity:</td><td>{alert.get('entity_type', '')} <b>{entity}</b></td></tr>
      <tr><td style="padding: 6px; font-weight: bold;">Risk Score:</td><td><b>{score:.1f} / 100</b></td></tr>
      <tr><td style="padding: 6px; font-weight: bold;">Expected Loss:</td><td style="color: #b3202a; font-weight: bold; font-size: 16px;">{loss}</td></tr>
      <tr><td style="padding: 6px; font-weight: bold;">Warehouse:</td><td>{alert.get('warehouse_id', 'All')}</td></tr>
      <tr><td style="padding: 6px; font-weight: bold;">Key Driver:</td><td>{alert.get('driver_supplier_id', 'N/A')}</td></tr>
    </table>

    <div style="background-color: #ffffff; padding: 12px; border-radius: 6px; border: 1px solid #dee2e6; margin-top: 15px;">
      <h4 style="margin: 0 0 8px 0; color: #2e9e5b;">💡 Recommended Prescriptive Action:</h4>
      <p style="margin: 0; font-size: 14px;">{action}</p>
    </div>

    <p style="margin-top: 20px; font-size: 13px; color: #6c757d;">
      View full SHAP drivers and approve actions at <a href="{escape(link, quote=True)}">SupplyPulse Dashboard</a>.
    </p>
  </div>
</body>
</html>"""

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = SMTP_FROM
    msg["To"] = to_addr
    if alert.get("notification_id"):
        msg["Message-ID"] = f"<supplypulse-{alert['notification_id']}@notifications>"
    msg.attach(MIMEText(text_body, "plain"))
    msg.attach(MIMEText(html_body, "html"))

    try:
        send_message(msg, timeout=5)
        log.info("Email alert successfully sent to %s for alert #%s", to_addr, alert.get("alert_id"))
        return True
    except Exception as exc:
        log.warning("Could not send email alert via SMTP (%s)", exc)
        return False


def send_slack_alert(alert: dict[str, Any], webhook_url: str | None = None) -> bool:
    """Send formatted alert card to a Slack/Mattermost webhook."""
    url = webhook_url or SLACK_WEBHOOK_URL
    if not url:
        return False

    level = alert.get("new_level", "high").upper()
    color = "#b3202a" if level == "CRITICAL" else "#e0602a"

    payload = {
        "attachments": [
            {
                "color": color,
                "title": f"🚨 SupplyPulse Alert: {alert.get('entity_type', '')} {alert.get('entity_id', '')} ({level})",
                "title_link": alert_url(alert),
                "fields": [
                    {"title": "Risk Score", "value": f"{alert.get('score', 0):.1f}/100", "short": True},
                    {"title": "Expected Loss", "value": _loss_display(alert), "short": True},
                    {"title": "Warehouse", "value": str(alert.get("warehouse_id", "All")), "short": True},
                    {"title": "Recommended Action", "value": alert.get("recommended_action", "Review"), "short": False},
                ],
                "actions": [
                    {
                        "type": "button",
                        "text": "Review Mitigation",
                        "url": alert_url(alert),
                        "style": "primary",
                    },
                    {
                        "type": "button",
                        "text": "Open in Dashboard",
                        "url": alert_url(alert),
                    },
                ],
                "footer": "SupplyPulse Disruption Early-Warning",
            }
        ]
    }

    try:
        resp = requests.post(url, json=payload, timeout=5)
        return resp.status_code == 200
    except Exception as exc:
        log.warning("Could not deliver Slack webhook (%s)", exc)
        return False


def dispatch_alert(alert: dict[str, Any]) -> dict[str, bool]:
    """Dispatch alert to all configured channels (email & slack)."""
    email_ok = send_email_alert(alert)
    slack_ok = send_slack_alert(alert)
    return {"email": email_ok, "slack": slack_ok}

