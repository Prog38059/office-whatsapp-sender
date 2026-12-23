"""Official WhatsApp Business Cloud API provider (Meta Graph API)."""

from __future__ import annotations

import mimetypes
import threading
import time
from pathlib import Path

import requests

from app.config import DEFAULT_CLOUD_API_BASE_URL
from app.db import Client, mobile_for_whatsapp
from app.providers.base import (
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_SENT,
    SendResult,
    WhatsAppProvider,
)

_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


def _extract_meta_error(response: requests.Response) -> str:
    try:
        data = response.json()
        err = data.get("error") if isinstance(data, dict) else None
        if isinstance(err, dict):
            msg = err.get("message") or ""
            code = err.get("code")
            detail = (err.get("error_data") or {}).get("details") if isinstance(err.get("error_data"), dict) else ""
            parts = [f"HTTP {response.status_code}"]
            if code is not None:
                parts.append(f"code {code}")
            if msg:
                parts.append(msg)
            if detail:
                parts.append(f"({detail})")
            return ": ".join(parts[:2]) + (" - " + " ".join(parts[2:]) if len(parts) > 2 else "")
    except ValueError:
        pass
    snippet = (response.text or "").strip()[:240]
    return f"HTTP {response.status_code}" + (f": {snippet}" if snippet else "")


class CloudAPIProvider(WhatsAppProvider):
    """Sends documents and messages via Meta's official WhatsApp Business Cloud API."""

    def __init__(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        base_url: str = DEFAULT_CLOUD_API_BASE_URL,
        timeout_sec: float = 30.0,
        max_retries: int = 2,
        retry_backoff_sec: float = 0.8,
        session: requests.Session | None = None,
    ) -> None:
        self.phone_number_id = (phone_number_id or "").strip()
        self.access_token = (access_token or "").strip()
        self.base_url = (base_url or DEFAULT_CLOUD_API_BASE_URL).rstrip("/")
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.retry_backoff_sec = retry_backoff_sec
        self._session = session or requests.Session()

    @property
    def mode_name(self) -> str:
        return "cloud_api"

    @property
    def display_name(self) -> str:
        return "WhatsApp Cloud API"

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}

    def _request_with_retry(
        self,
        url: str,
        *,
        cancel_event: threading.Event | None = None,
        **kwargs: object,
    ) -> requests.Response:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Cancelled by user.")
            try:
                resp = self._session.post(url, timeout=self.timeout_sec, **kwargs)
                if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                    delay = self.retry_backoff_sec * (2**attempt)
                    time.sleep(delay)
                    continue
                return resp
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    delay = self.retry_backoff_sec * (2**attempt)
                    time.sleep(delay)
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    def upload_media(
        self,
        file_path: Path,
        *,
        cancel_event: threading.Event | None = None,
    ) -> str:
        """Upload a local document to Meta Graph API and return its media_id."""
        if not file_path.exists() or not file_path.is_file():
            raise FileNotFoundError(f"Attachment not found: {file_path}")

        mime_type, _ = mimetypes.guess_type(file_path.name)
        mime_type = mime_type or "application/octet-stream"
        url = f"{self.base_url}/{self.phone_number_id}/media"
        raw_bytes = file_path.read_bytes()

        last_resp: requests.Response | None = None
        for attempt in range(self.max_retries + 1):
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Cancelled by user.")
            files = {"file": (file_path.name, raw_bytes, mime_type)}
            data = {"messaging_product": "whatsapp", "type": mime_type}
            resp = self._session.post(
                url,
                headers=self._auth_headers(),
                data=data,
                files=files,
                timeout=self.timeout_sec,
            )
            last_resp = resp
            if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                time.sleep(self.retry_backoff_sec * (2**attempt))
                continue
            break

        assert last_resp is not None
        if not last_resp.ok:
            raise RuntimeError(f"Media upload failed ({_extract_meta_error(last_resp)})")
        body = last_resp.json()
        media_id = body.get("id")
        if not media_id:
            raise RuntimeError("Media upload succeeded but response did not include media id.")
        return str(media_id)

    def _post_message(
        self,
        payload: dict[str, object],
        *,
        cancel_event: threading.Event | None = None,
    ) -> str:
        url = f"{self.base_url}/{self.phone_number_id}/messages"
        headers = {**self._auth_headers(), "Content-Type": "application/json"}
        resp = self._request_with_retry(
            url,
            headers=headers,
            json=payload,
            cancel_event=cancel_event,
        )
        if not resp.ok:
            raise RuntimeError(_extract_meta_error(resp))
        data = resp.json()
        messages = data.get("messages") or []
        if messages and isinstance(messages, list) and isinstance(messages[0], dict):
            return str(messages[0].get("id") or "")
        return ""

    def send_to_client(
        self,
        client: Client,
        files: list[Path],
        message: str,
        *,
        wa_template_name: str = "",
        cancel_event: threading.Event | None = None,
    ) -> SendResult:
        if cancel_event and cancel_event.is_set():
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_CANCELLED,
                provider_mode=self.mode_name,
                message_preview=message[:500],
                error_detail="Cancelled before sending.",
            )

        if not self.phone_number_id or not self.access_token:
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_FAILED,
                provider_mode=self.mode_name,
                message_preview=message[:500],
                error_detail="Cloud API Phone Number ID or Access Token is not configured in Settings.",
            )

        recipient = mobile_for_whatsapp(client.mobile)
        last_msg_id = ""
        try:
            # Optional approved Meta template for business-initiated conversations (>24h window).
            if wa_template_name.strip():
                tpl_payload: dict[str, object] = {
                    "messaging_product": "whatsapp",
                    "to": recipient,
                    "type": "template",
                    "template": {
                        "name": wa_template_name.strip(),
                        "language": {"code": "en"},
                    },
                }
                last_msg_id = self._post_message(tpl_payload, cancel_event=cancel_event)

            if files:
                for idx, file_path in enumerate(files):
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("Cancelled by user.")
                    media_id = self.upload_media(file_path, cancel_event=cancel_event)
                    doc_obj: dict[str, object] = {
                        "id": media_id,
                        "filename": file_path.name,
                    }
                    # Attach caption to the first document when no template message preceded it.
                    if idx == 0 and message.strip() and not wa_template_name.strip():
                        doc_obj["caption"] = message.strip()[:1024]
                    payload: dict[str, object] = {
                        "messaging_product": "whatsapp",
                        "to": recipient,
                        "type": "document",
                        "document": doc_obj,
                    }
                    last_msg_id = self._post_message(payload, cancel_event=cancel_event)
            elif not wa_template_name.strip():
                if not message.strip():
                    raise ValueError("Cannot send an empty message with no files attached.")
                payload = {
                    "messaging_product": "whatsapp",
                    "to": recipient,
                    "type": "text",
                    "text": {"preview_url": False, "body": message.strip()},
                }
                last_msg_id = self._post_message(payload, cancel_event=cancel_event)

            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_SENT,
                provider_mode=self.mode_name,
                message_preview=message[:500],
                external_id=last_msg_id,
            )
        except InterruptedError:
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_CANCELLED,
                provider_mode=self.mode_name,
                message_preview=message[:500],
                error_detail="Cancelled by user.",
            )
        except Exception as exc:
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_FAILED,
                provider_mode=self.mode_name,
                message_preview=message[:500],
                error_detail=str(exc),
            )
