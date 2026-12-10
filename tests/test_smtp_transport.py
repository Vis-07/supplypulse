import smtplib
import ssl
from unittest.mock import patch

import pytest

from supplypulse.risk.delivery import send_email_alert
from supplypulse.users_db import _try_send_smtp_email


def account_message():
    return _try_send_smtp_email("owner+test@example.test", "Activate account", "Activation link")


def alert_message():
    return send_email_alert({"alert_id": 25, "entity_type": "supplier", "new_level": "high", "score": 81},
                            recipient="owner+test@example.test")


@pytest.mark.parametrize("send", [account_message, alert_message])
def test_account_and_alert_mail_require_configured_tls_and_login(monkeypatch, send):
    monkeypatch.setenv("SMTP_HOST", "relay.example.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_STARTTLS", "true")
    monkeypatch.setenv("SMTP_USERNAME", "test-user")
    monkeypatch.setenv("SMTP_PASSWORD", "test-password")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://dashboard.example.test")
    with patch("supplypulse.mail.smtplib.SMTP") as smtp:
        client = smtp.return_value.__enter__.return_value
        assert send()
        assert smtp.call_args.args == ("relay.example.test", 587)
        assert [call[0] for call in client.method_calls] == ["starttls", "login", "send_message"]
        context = client.starttls.call_args.kwargs["context"]
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        client.login.assert_called_once_with("test-user", "test-password")
        assert client.send_message.call_args.args[0]["To"] == "owner+test@example.test"
        client.reset_mock()
        client.starttls.side_effect = smtplib.SMTPNotSupportedError("TLS unavailable")
        assert not send()
        client.login.assert_not_called()
        client.send_message.assert_not_called()


def test_plain_local_account_mail(monkeypatch):
    for name in ("SMTP_USERNAME", "SMTP_STARTTLS"):
        monkeypatch.delenv(name, raising=False)
    with patch("supplypulse.mail.smtplib.SMTP") as smtp:
        client = smtp.return_value.__enter__.return_value
        assert account_message()
        assert [call[0] for call in client.method_calls] == ["send_message"]
