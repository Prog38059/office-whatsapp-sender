"""Unit tests for GitHub Releases auto-updater semver and SHA-256 verification."""

from __future__ import annotations

import hashlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.updater import (
    ChecksumVerificationError,
    UpdateInfo,
    check_for_update,
    download_and_verify_update,
    is_newer_version,
    is_valid_repo_slug,
    parse_sha256_sums,
    verify_file_checksum,
)


def test_semver_comparison_and_repo_validation() -> None:
    assert is_newer_version("v1.0.1", "1.0.0") is True
    assert is_newer_version("v1.10.0", "1.2.0") is True
    assert is_newer_version("1.0.0", "1.0.0") is False
    assert is_newer_version("v0.9.9", "1.0.0") is False
    assert is_newer_version("not-a-version", "1.0.0") is False

    assert is_valid_repo_slug("OWNER/office-whatsapp-sender") is False
    assert is_valid_repo_slug("") is False
    assert is_valid_repo_slug("anant/office-whatsapp-sender") is True


def test_parse_sha256_sums_variants() -> None:
    h1 = "a" * 64
    h2 = "B" * 64
    text = f"{h1}  OfficeWhatsAppSender-Setup-v1.0.1.exe\n{h2} *other.exe\n# comment\n"
    parsed = parse_sha256_sums(text)
    assert parsed["OfficeWhatsAppSender-Setup-v1.0.1.exe"] == h1
    assert parsed["other.exe"] == h2.lower()


def test_check_for_update_public_api_no_token() -> None:
    session = MagicMock()
    resp = MagicMock()
    resp.status_code = 200
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "tag_name": "v1.1.0",
        "body": "Bug fixes and faster search.",
        "html_url": "https://github.com/acme/office-whatsapp-sender/releases/tag/v1.1.0",
        "assets": [
            {
                "name": "OfficeWhatsAppSender-Setup-v1.1.0.exe",
                "browser_download_url": "https://example.com/setup.exe",
                "size": 12345,
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://example.com/SHA256SUMS.txt",
                "size": 120,
            },
        ],
    }
    session.get.return_value = resp

    info = check_for_update("acme/office-whatsapp-sender", "1.0.0", session=session)
    assert info is not None
    assert info.version == "1.1.0"
    assert info.installer_name == "OfficeWhatsAppSender-Setup-v1.1.0.exe"
    # Verify no Authorization header is sent for public repo checks
    sent_headers = session.get.call_args.kwargs["headers"]
    assert "Authorization" not in sent_headers


def test_download_and_verify_update_success_and_tamper(tmp_path: Path) -> None:
    payload = b"MZ-fake-installer-binary-content"
    good_hash = hashlib.sha256(payload).hexdigest()
    info = UpdateInfo(
        version="1.0.1",
        tag_name="v1.0.1",
        release_notes="Test release",
        html_url="",
        installer_name="OfficeWhatsAppSender-Setup-v1.0.1.exe",
        installer_url="https://example.com/setup.exe",
        installer_size=len(payload),
        checksums_url="https://example.com/SHA256SUMS.txt",
    )

    def _mock_session(checksum_text: str) -> MagicMock:
        s = MagicMock()
        sums_resp = MagicMock()
        sums_resp.raise_for_status.return_value = None
        sums_resp.text = checksum_text

        dl_resp = MagicMock()
        dl_resp.raise_for_status.return_value = None
        dl_resp.headers = {"Content-Length": str(len(payload))}
        dl_resp.iter_content.return_value = [payload]
        dl_resp.__enter__.return_value = dl_resp
        dl_resp.__exit__.return_value = None

        s.get.side_effect = [sums_resp, dl_resp]
        return s

    # Success path
    ok_path = download_and_verify_update(
        info,
        dest_dir=tmp_path / "ok",
        session=_mock_session(f"{good_hash}  {info.installer_name}\n"),
    )
    assert ok_path.exists()
    assert verify_file_checksum(ok_path, good_hash) is True

    # Tampered hash path: must raise AND delete downloaded exe!
    bad_dir = tmp_path / "bad"
    bad_hash = "0" * 64
    with pytest.raises(ChecksumVerificationError):
        download_and_verify_update(
            info,
            dest_dir=bad_dir,
            session=_mock_session(f"{bad_hash}  {info.installer_name}\n"),
        )
    assert not (bad_dir / info.installer_name).exists()
