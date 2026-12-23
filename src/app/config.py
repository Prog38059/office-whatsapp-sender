"""Application constants, paths, and runtime configuration."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "Office WhatsApp Sender"
APP_SHORT_NAME = "Office WhatsApp"
APP_DIR_NAME = "OfficeWhatsAppSender"
EXE_NAME = "OfficeWhatsAppSender.exe"

IPC_SERVER_NAME = "OfficeWhatsAppSender_IPC_v1"
IPC_DEBOUNCE_MS = 350

# Public GitHub repository slug used by the zero-token auto-updater.
# Can also be overridden in Settings without rebuilding.
DEFAULT_GITHUB_REPO = "Prog38059/office-whatsapp-sender"

# Strict portrait tablet geometry
WINDOW_DEFAULT_WIDTH = 460
WINDOW_DEFAULT_HEIGHT = 780
WINDOW_MIN_WIDTH = 400
WINDOW_MIN_HEIGHT = 620

# Scanner defaults
PAN_SCAN_TIMEOUT_SEC = 5.0
DEFAULT_MAX_SCAN_MB = 15
DEFAULT_MAX_PDF_PAGES = 15
DEFAULT_MAX_TEXT_BYTES = 2 * 1024 * 1024  # 2 MB cap for plain-text formats

# Sending safeguards
BATCH_CONFIRM_THRESHOLD = 5
DEFAULT_CLOUD_API_BASE_URL = "https://graph.facebook.com/v21.0"
EMAIL_MAX_ATTACHMENT_MB = 25
DEFAULT_EMAIL_SMTP_HOST = "smtp.mail.yahoo.com"
DEFAULT_EMAIL_SMTP_PORT = 465
DEFAULT_EMAIL_SMTP_SECURITY = "ssl"

# Auto-updater defaults
UPDATE_CHECK_DELAY_MS = 3000
UPDATE_TEMP_DIR_NAME = "OfficeWA_Update"
UPDATE_INSTALLER_PREFIX = "OfficeWhatsAppSender-Setup-"
UPDATE_CHECKSUMS_FILENAME = "SHA256SUMS.txt"

# Windows Explorer integration
REGISTRY_SHELL_KEY = r"Software\Classes\*\shell\OfficeWhatsAppSender"
CONTEXT_MENU_TEXT = "Send via Office WhatsApp"
SENDTO_LINK_NAME = "Office WhatsApp.lnk"


def is_frozen() -> bool:
    """Return True when running from a PyInstaller bundle."""
    return bool(getattr(sys, "frozen", False))


def get_app_data_dir() -> Path:
    """Return per-user writable application data directory and ensure it exists."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        path = Path(appdata) / APP_DIR_NAME
    else:
        path = Path.home() / f".{APP_DIR_NAME.lower()}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_default_db_path() -> Path:
    """Return default SQLite database file path."""
    return get_app_data_dir() / "data.db"


def get_project_root() -> Path:
    """Return project root when running from source, or bundle root when frozen."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parents[2]


def get_resource_path(relative: str) -> Path:
    """Resolve a bundled resource path (e.g., 'assets/app_icon.ico')."""
    candidate = get_project_root() / relative
    if candidate.exists():
        return candidate
    if is_frozen():
        exe_side = Path(sys.executable).resolve().parent / relative
        if exe_side.exists():
            return exe_side
    return candidate
