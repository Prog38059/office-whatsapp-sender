"""Public GitHub Releases auto-updater with SHA-256 verification."""

from __future__ import annotations

import hashlib
import hmac
import re
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import requests
from packaging.version import InvalidVersion, Version, parse as parse_semver

from app import __version__
from app.config import (
    UPDATE_CHECKSUMS_FILENAME,
    UPDATE_INSTALLER_PREFIX,
    UPDATE_TEMP_DIR_NAME,
)

_HEX64_REGEX = re.compile(r"^[0-9a-fA-F]{64}$")
_REPO_SLUG_REGEX = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class UpdateError(RuntimeError):
    """Raised when downloading or preparing an update fails."""


class ChecksumVerificationError(UpdateError):
    """Raised when SHA-256 verification of the downloaded installer fails."""


@dataclass(slots=True)
class UpdateInfo:
    version: str
    tag_name: str
    release_notes: str
    html_url: str
    installer_name: str
    installer_url: str
    installer_size: int
    checksums_url: str


def is_valid_repo_slug(repo: str) -> bool:
    """Return True if repo looks like 'owner/name' and is not the placeholder."""
    cleaned = (repo or "").strip()
    if not cleaned or cleaned.upper().startswith("OWNER/"):
        return False
    return bool(_REPO_SLUG_REGEX.match(cleaned))


def parse_version(tag: str) -> Version:
    """Parse a release tag like 'v1.2.0' or '1.2.0' into packaging.version.Version."""
    cleaned = (tag or "").strip().lstrip("vV")
    return parse_semver(cleaned)


def is_newer_version(latest_tag: str, current_version: str = __version__) -> bool:
    """Return True when latest_tag represents a strictly newer semver than current_version."""
    try:
        return parse_version(latest_tag) > parse_version(current_version)
    except InvalidVersion:
        return False


def check_for_update(
    repo: str,
    current_version: str = __version__,
    *,
    timeout: float = 8.0,
    session: requests.Session | None = None,
) -> UpdateInfo | None:
    """Query public GitHub Releases API (no token required) for a newer installer release.

    Returns UpdateInfo if a newer release with installer + checksum asset is available,
    otherwise None.
    """
    if not is_valid_repo_slug(repo):
        return None

    client = session or requests.Session()
    url = f"https://api.github.com/repos/{repo.strip()}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"OfficeWhatsAppSender/{current_version}",
    }
    resp = client.get(url, headers=headers, timeout=timeout)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        return None

    tag_name = str(data.get("tag_name") or "").strip()
    if not tag_name or not is_newer_version(tag_name, current_version):
        return None

    assets = data.get("assets") or []
    installer_asset = None
    checksums_asset = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        lower_name = name.lower()
        if lower_name == UPDATE_CHECKSUMS_FILENAME.lower():
            checksums_asset = asset
        elif lower_name.endswith(".exe") and name.startswith(UPDATE_INSTALLER_PREFIX):
            installer_asset = asset
        elif installer_asset is None and lower_name.endswith(".exe") and "setup" in lower_name:
            installer_asset = asset

    if not installer_asset or not checksums_asset:
        return None

    return UpdateInfo(
        version=tag_name.lstrip("vV"),
        tag_name=tag_name,
        release_notes=str(data.get("body") or "").strip(),
        html_url=str(data.get("html_url") or ""),
        installer_name=str(installer_asset.get("name") or ""),
        installer_url=str(installer_asset.get("browser_download_url") or ""),
        installer_size=int(installer_asset.get("size") or 0),
        checksums_url=str(checksums_asset.get("browser_download_url") or ""),
    )


def parse_sha256_sums(text: str) -> dict[str, str]:
    """Parse SHA256SUMS.txt into {filename: lowercase_sha256} mapping.

    Supports standard GNU format ('<hash>  <file>'), binary star format
    ('<hash> *<file>'), and whitespace-separated '<hash> <file>'.
    """
    result: dict[str, str] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        digest, fname = parts[0].strip(), parts[1].strip()
        if fname.startswith("*"):
            fname = fname[1:].strip()
        fname = Path(fname).name
        if _HEX64_REGEX.match(digest) and fname:
            result[fname] = digest.lower()
    return result


def compute_sha256(file_path: Path | str, chunk_size: int = 1024 * 1024) -> str:
    """Compute lowercase SHA-256 hex digest of a local file."""
    hasher = hashlib.sha256()
    with Path(file_path).open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def verify_file_checksum(file_path: Path | str, expected_sha256: str) -> bool:
    """Verify file's SHA-256 matches expected hex digest using constant-time compare."""
    expected = (expected_sha256 or "").strip().lower()
    if not _HEX64_REGEX.match(expected):
        return False
    actual = compute_sha256(file_path)
    return hmac.compare_digest(actual, expected)


def get_update_temp_dir() -> Path:
    path = Path(tempfile.gettempdir()) / UPDATE_TEMP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def download_and_verify_update(
    info: UpdateInfo,
    *,
    dest_dir: Path | None = None,
    progress_cb: Callable[[int, int, float], None] | None = None,
    cancel_event: threading.Event | None = None,
    session: requests.Session | None = None,
    timeout: float = 30.0,
) -> Path:
    """Download SHA256SUMS.txt and installer .exe, then strictly verify SHA-256.

    Deletes the downloaded installer and raises ChecksumVerificationError on mismatch.
    """
    target_dir = dest_dir or get_update_temp_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    client = session or requests.Session()
    headers = {"User-Agent": f"OfficeWhatsAppSender/{__version__}"}

    # 1. Fetch checksums manifest first.
    sums_resp = client.get(info.checksums_url, headers=headers, timeout=timeout)
    sums_resp.raise_for_status()
    sums_map = parse_sha256_sums(sums_resp.text)
    expected_hash = sums_map.get(info.installer_name)
    if not expected_hash:
        raise ChecksumVerificationError(
            f"Checksum entry for '{info.installer_name}' not found in {UPDATE_CHECKSUMS_FILENAME}."
        )

    # 2. Stream installer download.
    dest_path = target_dir / info.installer_name
    part_path = target_dir / f"{info.installer_name}.part"
    if part_path.exists():
        part_path.unlink()

    start_ts = time.monotonic()
    downloaded = 0
    try:
        with client.get(
            info.installer_url,
            headers=headers,
            stream=True,
            timeout=timeout,
        ) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("Content-Length") or info.installer_size or 0)
            with part_path.open("wb") as out_f:
                for chunk in resp.iter_content(chunk_size=128 * 1024):
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("Update download cancelled.")
                    if not chunk:
                        continue
                    out_f.write(chunk)
                    downloaded += len(chunk)
                    if progress_cb:
                        elapsed = max(time.monotonic() - start_ts, 0.001)
                        progress_cb(downloaded, total, downloaded / elapsed)

        if dest_path.exists():
            dest_path.unlink()
        part_path.replace(dest_path)
    except Exception:
        if part_path.exists():
            part_path.unlink(missing_ok=True)
        raise

    # 3. Verify SHA-256 checksum strictly before ever allowing execution.
    if not verify_file_checksum(dest_path, expected_hash):
        actual = compute_sha256(dest_path)
        dest_path.unlink(missing_ok=True)
        raise ChecksumVerificationError(
            f"SHA-256 checksum mismatch for {info.installer_name}! "
            f"Expected {expected_hash[:12]}..., got {actual[:12]}... — update aborted."
        )

    return dest_path


def launch_silent_installer(installer_path: Path | str) -> None:
    """Launch verified Inno Setup installer with silent upgrade + relaunch flags."""
    cmd = [
        str(Path(installer_path).resolve()),
        "/VERYSILENT",
        "/SUPPRESSMSGBOXES",
        "/CLOSEAPPLICATIONS",
        "/RESTARTAPPLICATIONS",
    ]
    subprocess.Popen(cmd, close_fds=True)


# ----------------------------------------------------------------------
# Qt Worker Threads (imported lazily when running the GUI)
# ----------------------------------------------------------------------


def create_update_check_worker(repo: str, current_version: str = __version__):
    """Create a QThread that checks for updates silently without blocking UI."""
    from PySide6.QtCore import QThread, Signal

    class _UpdateCheckWorker(QThread):
        update_found = Signal(object)  # UpdateInfo
        no_update = Signal()
        check_failed = Signal(str)

        def run(self) -> None:
            try:
                info = check_for_update(repo, current_version)
                if info is not None:
                    self.update_found.emit(info)
                else:
                    self.no_update.emit()
            except Exception as exc:
                self.check_failed.emit(str(exc))

    return _UpdateCheckWorker()


def create_update_download_worker(info: UpdateInfo):
    """Create a QThread that downloads and SHA-256 verifies an update installer."""
    from PySide6.QtCore import QThread, Signal

    class _UpdateDownloadWorker(QThread):
        progress = Signal(int, int, float)  # downloaded, total, bytes_per_sec
        completed = Signal(str)  # verified installer path
        failed = Signal(str)
        cancelled = Signal()

        def __init__(self) -> None:
            super().__init__()
            self._cancel_event = threading.Event()

        def cancel(self) -> None:
            self._cancel_event.set()

        def run(self) -> None:
            try:
                path = download_and_verify_update(
                    info,
                    progress_cb=lambda d, t, s: self.progress.emit(d, t, s),
                    cancel_event=self._cancel_event,
                )
                self.completed.emit(str(path))
            except InterruptedError:
                self.cancelled.emit()
            except Exception as exc:
                self.failed.emit(str(exc))

    return _UpdateDownloadWorker()
