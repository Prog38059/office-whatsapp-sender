"""Abstract base interface for pluggable WhatsApp sending providers."""

from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from app.db import Client

STATUS_SENT = "SENT"
STATUS_QUEUED = "QUEUED"
STATUS_FAILED = "FAILED"
STATUS_OPENED_DESKTOP = "OPENED_DESKTOP"
STATUS_CANCELLED = "CANCELLED"


@dataclass(slots=True)
class SendResult:
    client_id: int | None
    client_name: str
    pan: str | None
    mobile: str
    status: str
    provider_mode: str
    message_preview: str = ""
    error_detail: str = ""
    external_id: str = ""


class WhatsAppProvider(ABC):
    """Decoupled interface implemented by Cloud API and Desktop Assisted senders."""

    @property
    @abstractmethod
    def mode_name(self) -> str:
        """Internal identifier stored in settings and send_logs."""

    @property
    @abstractmethod
    def display_name(self) -> str:
        """Human-friendly provider label."""

    @abstractmethod
    def send_to_client(
        self,
        client: Client,
        files: list[Path],
        message: str,
        *,
        wa_template_name: str = "",
        cancel_event: threading.Event | None = None,
    ) -> SendResult:
        """Send message and/or files to one client."""
