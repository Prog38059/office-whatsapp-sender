"""Unit tests for Cloud API and Desktop Assisted WhatsApp providers."""

from __future__ import annotations

import struct
import threading
from pathlib import Path
from unittest.mock import MagicMock

from app.db import Client
from app.providers.base import STATUS_CANCELLED, STATUS_FAILED, STATUS_OPENED_DESKTOP, STATUS_SENT
from app.providers.cloud_api import CloudAPIProvider
from app.providers.desktop_link import (
    DesktopLinkProvider,
    build_dropfiles_payload,
    build_whatsapp_url,
)


def _sample_client() -> Client:
    return Client(
        id=1,
        name="Test Client",
        pan="AAACA1234F",
        mobile="+919876543210",
        alt_mobile="",
        email="t@example.com",
        group_tag="GST",
        notes="",
        is_active=True,
        created_at="2026-01-01T00:00:00+00:00",
        updated_at="2026-01-01T00:00:00+00:00",
    )


def _fake_response(status_code: int, json_body: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.ok = 200 <= status_code < 300
    resp.json.return_value = json_body
    resp.text = str(json_body)
    return resp


def test_cloud_api_upload_and_send_document(tmp_path: Path) -> None:
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")

    session = MagicMock()
    session.post.side_effect = [
        _fake_response(200, {"id": "media_123"}),
        _fake_response(200, {"messages": [{"id": "wamid.xyz"}]}),
    ]
    provider = CloudAPIProvider(
        phone_number_id="100200300",
        access_token="secret-tok",
        base_url="https://mock.local/v21.0",
        session=session,
    )
    res = provider.send_to_client(_sample_client(), [pdf], "Hello Test")
    assert res.status == STATUS_SENT
    assert res.external_id == "wamid.xyz"
    assert session.post.call_count == 2
    assert session.post.call_args_list[0].args[0] == "https://mock.local/v21.0/100200300/media"
    msg_call = session.post.call_args_list[1]
    assert msg_call.args[0] == "https://mock.local/v21.0/100200300/messages"
    payload = msg_call.kwargs["json"]
    assert payload["to"] == "919876543210"
    assert payload["type"] == "document"
    assert payload["document"]["id"] == "media_123"
    assert payload["document"]["caption"] == "Hello Test"


def test_cloud_api_retries_and_reports_meta_error() -> None:
    session = MagicMock()
    session.post.side_effect = [
        _fake_response(429, {"error": {"message": "Rate limit", "code": 4}}),
        _fake_response(
            400,
            {"error": {"message": "Re-engagement required", "code": 131047}},
        ),
    ]
    provider = CloudAPIProvider(
        phone_number_id="100200300",
        access_token="secret-tok",
        max_retries=1,
        retry_backoff_sec=0.0,
        session=session,
    )
    res = provider.send_to_client(_sample_client(), [], "Hello")
    assert res.status == STATUS_FAILED
    assert "131047" in res.error_detail
    assert "Re-engagement" in res.error_detail


def test_cloud_api_respects_cancel_event() -> None:
    cancel = threading.Event()
    cancel.set()
    provider = CloudAPIProvider(phone_number_id="1", access_token="t")
    res = provider.send_to_client(_sample_client(), [], "Hello", cancel_event=cancel)
    assert res.status == STATUS_CANCELLED


def test_desktop_link_url_and_dropfiles(tmp_path: Path) -> None:
    f1 = tmp_path / "one.pdf"
    f2 = tmp_path / "two.xlsx"
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")

    url = build_whatsapp_url("+91-9876543210", "Hello Client & Co!")
    assert url == "whatsapp://send?phone=919876543210&text=Hello%20Client%20%26%20Co%21"

    # Blank / whitespace message omits &text= for clean file-only sends.
    assert build_whatsapp_url("+91-9876543210", "") == "whatsapp://send?phone=919876543210"
    assert build_whatsapp_url("9876543210", "   ") == "whatsapp://send?phone=919876543210"

    drop_bytes = build_dropfiles_payload([f1, f2])
    p_files, x, y, f_nc, f_wide = struct.unpack("<IiiII", drop_bytes[:20])
    assert (p_files, x, y, f_nc, f_wide) == (20, 0, 0, 0, 1)
    assert drop_bytes.endswith(b"\x00\x00\x00\x00")
    decoded = drop_bytes[20:].decode("utf-16le")
    assert str(f1.resolve()) in decoded and str(f2.resolve()) in decoded

    opened_urls: list[str] = []
    copied_batches: list[list[Path]] = []
    provider = DesktopLinkProvider(
        url_launcher=opened_urls.append,
        clipboard_copier=lambda files: (copied_batches.append(files), (True, "Copied"))[1],
    )
    res = provider.send_to_client(_sample_client(), [f1], "Draft msg")
    assert res.status == STATUS_OPENED_DESKTOP
    assert len(opened_urls) == 1
    assert opened_urls[0].startswith("whatsapp://send?phone=919876543210&text=Draft%20msg")
    assert copied_batches == [[f1]]
