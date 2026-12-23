"""Unit tests for direct SMTP email provider (Yahoo Mail default & STARTTLS)."""

from __future__ import annotations

import smtplib
import threading
from pathlib import Path
from unittest.mock import MagicMock

from app.db import Client
from app.providers.base import STATUS_CANCELLED, STATUS_FAILED, STATUS_SENT
from app.providers.email_smtp import (
    SMTP_PRESETS,
    EmailSMTPProvider,
    build_email_message,
    parse_email_list,
    send_test_email,
    total_attachment_size_mb,
)


def _client(email: str = "client@example.com") -> Client:
    return Client(
        id=1,
        name="Mehta & Co",
        pan="AABCM1234F",
        mobile="+919876543210",
        alt_mobile="",
        email=email,
        group_tag="ITR",
        notes="",
        is_active=True,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )


def _mock_smtp_factory():
    recorded: dict[str, object] = {"calls": [], "messages": []}

    def _factory(host: str, port: int, security: str, timeout: float):
        smtp = MagicMock()
        smtp.__enter__.return_value = smtp
        smtp.__exit__.return_value = False
        recorded["calls"].append((host, port, security, timeout))

        def _capture_send(msg):
            recorded["messages"].append(msg)

        smtp.send_message.side_effect = _capture_send
        recorded["last_smtp"] = smtp
        return smtp

    return _factory, recorded


def test_yahoo_preset_is_default_first() -> None:
    key, label, host, port, security = SMTP_PRESETS[0]
    assert key == "yahoo"
    assert "Yahoo" in label
    assert host == "smtp.mail.yahoo.com"
    assert port == 465
    assert security == "ssl"


def test_parse_email_list_and_attachment_size(tmp_path: Path) -> None:
    assert parse_email_list("a@x.com, B@y.com; a@x.com  c@z.com") == [
        "a@x.com",
        "b@y.com",
        "c@z.com",
    ]
    f = tmp_path / "sample.bin"
    f.write_bytes(b"0" * (1024 * 1024))
    assert 0.99 <= total_attachment_size_mb([f]) <= 1.01


def test_build_file_only_blank_email_message(tmp_path: Path) -> None:
    pdf = tmp_path / "ITR_2026.pdf"
    pdf.write_bytes(b"%PDF-1.4 sample")

    msg = build_email_message(
        from_address="office@yahoo.com",
        sender_name="CA Office",
        to_address="client@example.com",
        subject="",
        body="",
        files=[pdf],
        bcc_addresses=["archive@yahoo.com"],
    )
    assert msg["From"] == "CA Office <office@yahoo.com>"
    assert msg["To"] == "client@example.com"
    assert msg["Bcc"] == "archive@yahoo.com"
    assert msg["Subject"] == ""
    attachments = list(msg.iter_attachments())
    assert len(attachments) == 1
    assert attachments[0].get_filename() == "ITR_2026.pdf"


def test_yahoo_smtp_send_file_only_and_auth_error(tmp_path: Path) -> None:
    pdf = tmp_path / "form16.pdf"
    pdf.write_bytes(b"%PDF-1.4 content")

    factory, recorded = _mock_smtp_factory()
    provider = EmailSMTPProvider(
        host="smtp.mail.yahoo.com",
        port=465,
        security="ssl",
        from_address="firm@yahoo.com",
        password="abcd efgh ijkl mnop",
        sender_name="My Firm",
        default_bcc="archive@yahoo.com",
        smtp_factory=factory,
    )
    assert provider.display_name == "Yahoo SMTP"

    res = provider.send_to_client(_client(), [pdf], "", subject="")
    assert res.status == STATUS_SENT
    assert res.provider_mode == "email_smtp"
    assert recorded["calls"] == [("smtp.mail.yahoo.com", 465, "ssl", 30.0)]
    recorded["last_smtp"].login.assert_called_once_with("firm@yahoo.com", "abcdefghijklmnop")
    assert len(recorded["messages"]) == 1
    sent_msg = recorded["messages"][0]
    assert sent_msg["To"] == "client@example.com"
    assert sent_msg["Bcc"] == "archive@yahoo.com"
    assert "file only" in res.message_preview

    # Friendly hint on SMTPAuthenticationError
    def _auth_fail_factory(*_args):
        smtp = MagicMock()
        smtp.__enter__.return_value = smtp
        smtp.__exit__.return_value = False
        smtp.login.side_effect = smtplib.SMTPAuthenticationError(535, b"Invalid credentials")
        return smtp

    bad_provider = EmailSMTPProvider(
        from_address="firm@yahoo.com",
        password="wrongpassword",
        smtp_factory=_auth_fail_factory,
    )
    fail_res = bad_provider.send_to_client(_client(), [pdf], "")
    assert fail_res.status == STATUS_FAILED
    assert "App Password" in fail_res.error_detail


def test_email_missing_address_cancel_and_test_helper() -> None:
    factory, recorded = _mock_smtp_factory()
    provider = EmailSMTPProvider(
        host="smtp.gmail.com",
        port=587,
        security="starttls",
        from_address="firm@gmail.com",
        password="1234567890abcdef",
        smtp_factory=factory,
    )
    assert provider.display_name == "SMTP Email"

    # Missing client email returns FAILED gracefully without invoking SMTP
    res_missing = provider.send_to_client(_client(email=""), [], "Hello", subject="Subj")
    assert res_missing.status == STATUS_FAILED
    assert "no email" in res_missing.error_detail.lower()
    assert recorded["calls"] == []

    # Cancel event respected
    ev = threading.Event()
    ev.set()
    res_cancel = provider.send_to_client(_client(), [], "Hello", cancel_event=ev)
    assert res_cancel.status == STATUS_CANCELLED

    # Empty email with no files rejected
    res_empty = provider.send_to_client(_client(), [], "", subject="")
    assert res_empty.status == STATUS_FAILED
    assert "empty email" in res_empty.error_detail.lower()

    # send_test_email uses include_bcc=False
    ok, msg = send_test_email(provider, "check@example.com")
    assert ok is True
    assert "check@example.com" in msg
    assert recorded["messages"][0]["Bcc"] is None
