"""Direct SMTP email provider (Yahoo Mail default, Gmail, Outlook/M365, Zoho, Custom)."""

from __future__ import annotations

import mimetypes
import re
import smtplib
import ssl
import threading
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path
from typing import Callable

from app.config import (
    DEFAULT_EMAIL_SMTP_HOST,
    DEFAULT_EMAIL_SMTP_PORT,
    DEFAULT_EMAIL_SMTP_SECURITY,
)
from app.db import Client, is_valid_email
from app.providers.base import (
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_SENT,
    SendResult,
    WhatsAppProvider,
)

# Ordered with Yahoo Mail first as the default office preset.
SMTP_PRESETS: tuple[tuple[str, str, str, int, str], ...] = (
    ("yahoo", "Yahoo Mail (SSL, Port 465)", "smtp.mail.yahoo.com", 465, "ssl"),
    ("gmail", "Gmail (STARTTLS, Port 587)", "smtp.gmail.com", 587, "starttls"),
    ("outlook", "Outlook / M365 (STARTTLS, Port 587)", "smtp.office365.com", 587, "starttls"),
    ("zoho", "Zoho Mail India (SSL, Port 465)", "smtp.zoho.in", 465, "ssl"),
    ("custom", "Custom SMTP", "", 465, "ssl"),
)

_SPLIT_EMAILS_REGEX = re.compile(r"[,;\s]+")


def parse_email_list(raw: str) -> list[str]:
    """Parse comma/semicolon-separated email addresses, dropping blanks."""
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in _SPLIT_EMAILS_REGEX.split(raw.strip()):
        cleaned = part.strip().lower()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return out


def total_attachment_size_mb(files: list[Path]) -> float:
    """Return combined size of existing attachment files in megabytes."""
    total_bytes = 0
    for f in files:
        try:
            if f.exists() and f.is_file():
                total_bytes += f.stat().st_size
        except OSError:
            continue
    return total_bytes / (1024.0 * 1024.0)


def build_email_message(
    *,
    from_address: str,
    sender_name: str,
    to_address: str,
    subject: str,
    body: str,
    files: list[Path],
    bcc_addresses: list[str] | None = None,
) -> EmailMessage:
    """Construct a MIME EmailMessage with optional attachments and BCC header."""
    msg = EmailMessage()
    clean_from = from_address.strip()
    clean_name = sender_name.strip()
    msg["From"] = formataddr((clean_name, clean_from)) if clean_name else clean_from
    msg["To"] = to_address.strip()
    msg["Subject"] = (subject or "").strip()
    if bcc_addresses:
        msg["Bcc"] = ", ".join(bcc_addresses)

    # Blank body is intentionally supported (file-only sends).
    msg.set_content(body or "")

    for file_path in files:
        if not file_path.exists() or not file_path.is_file():
            raise FileNotFoundError(f"Attachment not found: {file_path}")
        guessed, _ = mimetypes.guess_type(file_path.name)
        if guessed and "/" in guessed:
            maintype, subtype = guessed.split("/", 1)
        else:
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(
            file_path.read_bytes(),
            maintype=maintype,
            subtype=subtype,
            filename=file_path.name,
        )
    return msg


def _format_smtp_preview(to_address: str, subject: str, body: str) -> str:
    parts = [f"To: {to_address}"]
    if (subject or "").strip():
        parts.append(f"Subject: {subject.strip()}")
    if (body or "").strip():
        parts.append(body.strip())
    if len(parts) == 1:
        parts.append("(file only — no subject or message)")
    return " | ".join(parts)[:500]


def _default_smtp_factory(
    host: str,
    port: int,
    security: str,
    timeout_sec: float,
) -> smtplib.SMTP:
    ctx = ssl.create_default_context()
    if security == "ssl":
        return smtplib.SMTP_SSL(host, port, timeout=timeout_sec, context=ctx)
    client = smtplib.SMTP(host, port, timeout=timeout_sec)
    client.ehlo()
    client.starttls(context=ctx)
    client.ehlo()
    return client


def _friendly_smtp_error(exc: Exception) -> str:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return (
            f"SMTP authentication failed ({exc.smtp_code}). "
            "For Yahoo Mail / Gmail, use a 16-character App Password "
            "(not your regular account password)."
        )
    if isinstance(exc, smtplib.SMTPResponseException):
        detail = (
            exc.smtp_error.decode("utf-8", errors="ignore")
            if isinstance(exc.smtp_error, bytes)
            else str(exc.smtp_error)
        )
        return f"SMTP error {exc.smtp_code}: {detail.strip()}"
    return str(exc)


class EmailSMTPProvider(WhatsAppProvider):
    """Sends individual emails with attachments via SMTP (Yahoo Mail default)."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_EMAIL_SMTP_HOST,
        port: int = DEFAULT_EMAIL_SMTP_PORT,
        security: str = DEFAULT_EMAIL_SMTP_SECURITY,
        from_address: str,
        password: str,
        sender_name: str = "",
        default_bcc: str = "",
        timeout_sec: float = 30.0,
        smtp_factory: Callable[[str, int, str, float], smtplib.SMTP] | None = None,
    ) -> None:
        self.host = (host or "").strip()
        self.port = int(port)
        self.security = (security or "ssl").strip().lower()
        self.from_address = (from_address or "").strip()
        self.password = (password or "").replace(" ", "").strip()
        self.sender_name = (sender_name or "").strip()
        self.bcc_addresses = parse_email_list(default_bcc)
        self.timeout_sec = timeout_sec
        self._smtp_factory = smtp_factory or _default_smtp_factory

    @property
    def mode_name(self) -> str:
        return "email_smtp"

    @property
    def display_name(self) -> str:
        return "Yahoo SMTP" if "yahoo" in self.host.lower() else "SMTP Email"

    def _validate_config(self) -> str | None:
        if not self.host or self.port <= 0:
            return "SMTP Host and Port are not configured in Settings → Email (SMTP)."
        if not self.from_address or not is_valid_email(self.from_address):
            return "Sender Email address is missing or invalid in Settings → Email (SMTP)."
        if not self.password:
            return (
                "Email App Password is not configured in Settings → Email (SMTP). "
                "Use a 16-character App Password for Yahoo Mail / Gmail."
            )
        return None

    def send_raw_message(
        self,
        *,
        to_address: str,
        subject: str,
        body: str,
        files: list[Path],
        include_bcc: bool = True,
    ) -> None:
        """Build and transmit one email message over SMTP."""
        bcc = self.bcc_addresses if include_bcc else None
        msg = build_email_message(
            from_address=self.from_address,
            sender_name=self.sender_name,
            to_address=to_address,
            subject=subject,
            body=body,
            files=files,
            bcc_addresses=bcc,
        )
        with self._smtp_factory(
            self.host, self.port, self.security, self.timeout_sec
        ) as smtp:
            smtp.login(self.from_address, self.password)
            # smtplib.send_message automatically includes To + Bcc in envelope
            # and strips the Bcc header from the transmitted message.
            smtp.send_message(msg)

    def send_to_client(
        self,
        client: Client,
        files: list[Path],
        message: str,
        *,
        subject: str = "",
        wa_template_name: str = "",
        cancel_event: threading.Event | None = None,
    ) -> SendResult:
        del wa_template_name
        recipient_email = (client.email or "").strip()
        preview = _format_smtp_preview(recipient_email or "(no email)", subject, message)

        if cancel_event and cancel_event.is_set():
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_CANCELLED,
                provider_mode=self.mode_name,
                message_preview=preview,
                error_detail="Cancelled before sending.",
            )

        cfg_err = self._validate_config()
        if cfg_err:
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_FAILED,
                provider_mode=self.mode_name,
                message_preview=preview,
                error_detail=cfg_err,
            )

        if not recipient_email:
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_FAILED,
                provider_mode=self.mode_name,
                message_preview=preview,
                error_detail="Client has no email address.",
            )

        if not is_valid_email(recipient_email):
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_FAILED,
                provider_mode=self.mode_name,
                message_preview=preview,
                error_detail=f"Invalid client email address: '{recipient_email}'.",
            )

        if not files and not (subject or "").strip() and not (message or "").strip():
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_FAILED,
                provider_mode=self.mode_name,
                message_preview=preview,
                error_detail="Cannot send an empty email with no files attached.",
            )

        try:
            self.send_raw_message(
                to_address=recipient_email,
                subject=subject,
                body=message,
                files=files,
                include_bcc=True,
            )
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_SENT,
                provider_mode=self.mode_name,
                message_preview=preview,
            )
        except Exception as exc:
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_FAILED,
                provider_mode=self.mode_name,
                message_preview=preview,
                error_detail=_friendly_smtp_error(exc),
            )


def send_test_email(
    provider: EmailSMTPProvider,
    to_address: str,
) -> tuple[bool, str]:
    """Send a minimal verification message to confirm SMTP credentials work."""
    cfg_err = provider._validate_config()
    if cfg_err:
        return False, cfg_err
    target = (to_address or "").strip()
    if not target or not is_valid_email(target):
        return False, f"Invalid test destination email: '{to_address}'."
    try:
        provider.send_raw_message(
            to_address=target,
            subject="Office WhatsApp Sender — SMTP Test Email",
            body="Your SMTP email settings are working properly.",
            files=[],
            include_bcc=False,
        )
        return True, f"Test email sent successfully to {target}."
    except Exception as exc:
        return False, _friendly_smtp_error(exc)
