"""SMTP transport shared by account and operational messages."""
from __future__ import annotations

import os
import smtplib
import ssl
from email.message import Message


def send_message(message: Message, *, timeout: float) -> None:
    host = os.getenv("SMTP_HOST", "localhost")
    port = int(os.getenv("SMTP_PORT", "1025"))
    with smtplib.SMTP(host, port, timeout=timeout) as client:
        if os.getenv("SMTP_STARTTLS", "false").lower() == "true":
            client.starttls(context=ssl.create_default_context())
        if username := os.getenv("SMTP_USERNAME"):
            client.login(username, os.environ["SMTP_PASSWORD"])
        client.send_message(message)
