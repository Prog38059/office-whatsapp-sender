"""WhatsApp Desktop / Web Assisted Queue provider (zero API setup)."""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import threading
import webbrowser
from ctypes import wintypes
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from app.db import Client, mobile_for_whatsapp
from app.providers.base import (
    STATUS_FAILED,
    STATUS_OPENED_DESKTOP,
    SendResult,
    WhatsAppProvider,
)

CF_HDROP = 15
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040


def build_whatsapp_url(e164_mobile: str, message: str = "") -> str:
    """Build whatsapp://send URL with normalized phone and optional URL-encoded message."""
    digits = mobile_for_whatsapp(e164_mobile)
    if not (message or "").strip():
        return f"whatsapp://send?phone={digits}"
    encoded_text = quote(message, safe="")
    return f"whatsapp://send?phone={digits}&text={encoded_text}"


def build_dropfiles_payload(files: list[Path]) -> bytes:
    """Build a Windows DROPFILES (Unicode) binary buffer for CF_HDROP clipboard."""
    # struct DROPFILES { DWORD pFiles; POINT pt; BOOL fNC; BOOL fWide; } = 20 bytes
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    paths_joined = "\0".join(str(Path(f).resolve()) for f in files) + "\0\0"
    return header + paths_joined.encode("utf-16le")


def copy_files_to_clipboard(files: list[Path]) -> tuple[bool, str]:
    """Copy one or more file paths to the Windows clipboard as CF_HDROP (Ctrl+V ready)."""
    existing = [Path(f).resolve() for f in files if Path(f).exists()]
    if not existing:
        return False, "No existing files to copy to clipboard."
    if sys.platform != "win32":
        return False, "Clipboard file drop is only supported on Windows."

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalFree.restype = wintypes.HGLOBAL

    payload = build_dropfiles_payload(existing)
    hglobal = kernel32.GlobalAlloc(GMEM_MOVEABLE | GMEM_ZEROINIT, len(payload))
    if not hglobal:
        return False, "Failed to allocate clipboard memory."

    ptr = kernel32.GlobalLock(hglobal)
    if not ptr:
        kernel32.GlobalFree(hglobal)
        return False, "Failed to lock clipboard memory."

    ctypes.memmove(ptr, payload, len(payload))
    kernel32.GlobalUnlock(hglobal)

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(hglobal)
        return False, "Could not open Windows clipboard (another app may hold it)."

    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(CF_HDROP, hglobal):
            kernel32.GlobalFree(hglobal)
            return False, "SetClipboardData(CF_HDROP) failed."
        # Clipboard now owns hglobal; do not call GlobalFree.
        return True, f"Copied {len(existing)} file(s) to clipboard. Press Ctrl+V in WhatsApp."
    finally:
        user32.CloseClipboard()


def _default_url_launcher(url: str) -> None:
    if sys.platform == "win32" and hasattr(os, "startfile"):
        os.startfile(url)  # type: ignore[attr-defined]
    else:
        webbrowser.open(url)


class DesktopLinkProvider(WhatsAppProvider):
    """Opens whatsapp:// link and places attached files on clipboard for Ctrl+V sending."""

    def __init__(
        self,
        *,
        url_launcher: Callable[[str], None] | None = None,
        clipboard_copier: Callable[[list[Path]], tuple[bool, str]] | None = None,
    ) -> None:
        self._url_launcher = url_launcher or _default_url_launcher
        self._clipboard_copier = clipboard_copier or copy_files_to_clipboard

    @property
    def mode_name(self) -> str:
        return "desktop_link"

    @property
    def display_name(self) -> str:
        return "WhatsApp Desktop (Assisted)"

    def send_to_client(
        self,
        client: Client,
        files: list[Path],
        message: str,
        *,
        wa_template_name: str = "",
        cancel_event: threading.Event | None = None,
    ) -> SendResult:
        del wa_template_name, cancel_event
        clip_note = ""
        if files:
            ok, clip_note = self._clipboard_copier(files)
            if not ok:
                clip_note = f"Clipboard notice: {clip_note}"

        url = build_whatsapp_url(client.mobile, message)
        try:
            self._url_launcher(url)
            return SendResult(
                client_id=client.id,
                client_name=client.name,
                pan=client.pan,
                mobile=client.mobile,
                status=STATUS_OPENED_DESKTOP,
                provider_mode=self.mode_name,
                message_preview=message[:500],
                error_detail=clip_note if clip_note.startswith("Clipboard notice:") else "",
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
                error_detail=f"Could not open WhatsApp Desktop link: {exc}",
            )
