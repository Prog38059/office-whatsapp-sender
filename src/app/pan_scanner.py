"""Strict Indian PAN regex scanner and single-file auto-selection decision matrix."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable

from app.config import (
    DEFAULT_MAX_PDF_PAGES,
    DEFAULT_MAX_SCAN_MB,
    DEFAULT_MAX_TEXT_BYTES,
    PAN_SCAN_TIMEOUT_SEC,
)
from app.db import Client

# PRD reference regex patterns (word-boundary versions).
PAN_REGEX = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
PAN_STRICT_REGEX = re.compile(r"\b[A-Z]{3}[ABCFGHLJPT][A-Z][0-9]{4}[A-Z]\b")

# Scanning uses alphanumeric lookarounds instead of \b so underscore-delimited
# filenames like "ABCDE1234F_ITR.pdf" or "26AS_AAACE1234F_2025.pdf" match properly
# while still rejecting longer tokens like "XABCDE1234F" or "ABCDE1234F9".
_PAN_SCAN_STANDARD = re.compile(r"(?<![A-Z0-9])[A-Z]{5}[0-9]{4}[A-Z](?![A-Z0-9])")
_PAN_SCAN_STRICT = re.compile(
    r"(?<![A-Z0-9])[A-Z]{3}[ABCFGHLJPT][A-Z][0-9]{4}[A-Z](?![A-Z0-9])"
)

_TEXT_EXTENSIONS = {".txt", ".csv", ".json", ".xml", ".log", ".md"}
_EXCEL_EXTENSIONS = {".xlsx", ".xlsm"}
_DOCX_EXTENSIONS = {".docx"}
_PDF_EXTENSIONS = {".pdf"}


class ScanStatus(str, Enum):
    NO_FILES = "no_files"
    MULTI_FILE = "multi_file"
    NO_PAN = "no_pan"
    MULTI_PAN = "multi_pan"
    MATCHED_SINGLE_PAN = "matched_single_pan"
    UNMATCHED_SINGLE_PAN = "unmatched_single_pan"


@dataclass(slots=True)
class ScanResult:
    status: ScanStatus
    file_count: int
    detected_pans: list[str] = field(default_factory=list)
    auto_select: bool = False
    auto_send: bool = False  # Always False by safety invariant
    matched_client: Client | None = None
    unmatched_pan: str | None = None
    message: str = ""
    timed_out: bool = False
    warning: str = ""


def extract_pans_from_text(text: str, *, strict: bool = True) -> list[str]:
    """Extract unique uppercase PANs from text preserving first-seen order."""
    if not text:
        return []
    pattern = _PAN_SCAN_STRICT if strict else _PAN_SCAN_STANDARD
    upper_text = text.upper()
    seen: set[str] = set()
    ordered: list[str] = []
    for match in pattern.findall(upper_text):
        if match not in seen:
            seen.add(match)
            ordered.append(match)
    return ordered


def _extract_pdf_text(path: Path, deadline: float, max_pages: int) -> tuple[str, bool]:
    from pypdf import PdfReader

    chunks: list[str] = []
    timed_out = False
    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            # Attempt empty-password decrypt (common for read-only tax PDFs)
            reader.decrypt("")
        except Exception:
            return "", False

    page_count = min(len(reader.pages), max_pages)
    for idx in range(page_count):
        if time.monotonic() >= deadline:
            timed_out = True
            break
        try:
            text = reader.pages[idx].extract_text() or ""
            if text:
                chunks.append(text)
        except Exception:
            continue
    return "\n".join(chunks), timed_out


def _extract_excel_text(path: Path, deadline: float) -> tuple[str, bool]:
    from openpyxl import load_workbook

    chunks: list[str] = []
    timed_out = False
    wb = load_workbook(filename=str(path), read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            if time.monotonic() >= deadline:
                timed_out = True
                break
            for row in ws.iter_rows(values_only=True):
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                row_vals = [str(v) for v in row if v is not None]
                if row_vals:
                    chunks.append(" ".join(row_vals))
            if timed_out:
                break
    finally:
        wb.close()
    return "\n".join(chunks), timed_out


def _extract_docx_text(path: Path, deadline: float) -> tuple[str, bool]:
    from docx import Document

    chunks: list[str] = []
    timed_out = False
    doc = Document(str(path))
    for para in doc.paragraphs:
        if time.monotonic() >= deadline:
            timed_out = True
            break
        if para.text:
            chunks.append(para.text)
    if not timed_out:
        for table in doc.tables:
            if time.monotonic() >= deadline:
                timed_out = True
                break
            for row in table.rows:
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                for cell in row.cells:
                    if cell.text:
                        chunks.append(cell.text)
    return "\n".join(chunks), timed_out


def _extract_plain_text(path: Path, max_bytes: int) -> str:
    with path.open("rb") as f:
        raw = f.read(max_bytes)
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="ignore")


def scan_file_for_pans(
    file_path: Path | str,
    *,
    strict: bool = True,
    scan_content: bool = True,
    max_scan_mb: int = DEFAULT_MAX_SCAN_MB,
    timeout_sec: float = PAN_SCAN_TIMEOUT_SEC,
    max_pdf_pages: int = DEFAULT_MAX_PDF_PAGES,
) -> tuple[list[str], bool, str]:
    """Scan a single file's stem and supported content for unique PAN numbers.

    Returns (unique_pans, timed_out, warning_message).
    """
    path = Path(file_path)
    seen: set[str] = set()
    ordered: list[str] = []
    timed_out = False
    warning = ""

    def _add(pans: list[str]) -> None:
        for p in pans:
            if p not in seen:
                seen.add(p)
                ordered.append(p)

    # 1. Always scan filename stem first (instant).
    _add(extract_pans_from_text(path.stem, strict=strict))

    if not scan_content or not path.exists() or not path.is_file():
        return ordered, False, warning

    try:
        file_size = path.stat().st_size
    except OSError:
        return ordered, False, "Could not inspect file size"

    if file_size > max_scan_mb * 1024 * 1024:
        return ordered, False, f"File exceeds {max_scan_mb} MB content scan limit (scanned filename only)"

    suffix = path.suffix.lower()
    deadline = time.monotonic() + max(0.5, timeout_sec)
    content = ""

    try:
        if suffix in _PDF_EXTENSIONS:
            content, timed_out = _extract_pdf_text(path, deadline, max_pdf_pages)
        elif suffix in _EXCEL_EXTENSIONS:
            content, timed_out = _extract_excel_text(path, deadline)
        elif suffix in _DOCX_EXTENSIONS:
            content, timed_out = _extract_docx_text(path, deadline)
        elif suffix in _TEXT_EXTENSIONS:
            content = _extract_plain_text(path, DEFAULT_MAX_TEXT_BYTES)
        else:
            # Images or unsupported binaries: filename only.
            return ordered, False, ""
    except Exception as exc:
        warning = f"Content scan skipped ({exc.__class__.__name__})"
        return ordered, False, warning

    _add(extract_pans_from_text(content, strict=strict))
    if timed_out:
        warning = f"Content scan stopped at {timeout_sec:.0f}s timeout"
    return ordered, timed_out, warning


def evaluate_attached_files(
    files: list[Path | str],
    pan_lookup: Callable[[str], Client | None],
    *,
    strict: bool = True,
    scan_content: bool = True,
    max_scan_mb: int = DEFAULT_MAX_SCAN_MB,
    timeout_sec: float = PAN_SCAN_TIMEOUT_SEC,
) -> ScanResult:
    """Apply the strict PRD Section 5.4 PAN Auto-Selection Decision Matrix.

    Matrix:
      - 0 files                            -> NO_FILES, auto_select=False, auto_send=False
      - >= 2 files (regardless of PANs)    -> MULTI_FILE, auto_select=False, auto_send=False
      - 1 file, 0 unique PANs              -> NO_PAN, auto_select=False, auto_send=False
      - 1 file, >= 2 unique PANs           -> MULTI_PAN, auto_select=False, auto_send=False
      - 1 file, 1 unique PAN, found in DB  -> MATCHED_SINGLE_PAN, auto_select=True, auto_send=False
      - 1 file, 1 unique PAN, not in DB    -> UNMATCHED_SINGLE_PAN, auto_select=False, auto_send=False
    """
    count = len(files)
    if count == 0:
        return ScanResult(
            status=ScanStatus.NO_FILES,
            file_count=0,
            auto_select=False,
            auto_send=False,
            message="",
        )

    if count >= 2:
        return ScanResult(
            status=ScanStatus.MULTI_FILE,
            file_count=count,
            auto_select=False,
            auto_send=False,
            message=f"{count} files attached — manual client selection required",
        )

    # Exactly 1 file attached.
    pans, timed_out, warning = scan_file_for_pans(
        files[0],
        strict=strict,
        scan_content=scan_content,
        max_scan_mb=max_scan_mb,
        timeout_sec=timeout_sec,
    )

    if len(pans) == 0:
        return ScanResult(
            status=ScanStatus.NO_PAN,
            file_count=1,
            detected_pans=[],
            auto_select=False,
            auto_send=False,
            message="No PAN detected — search & select client",
            timed_out=timed_out,
            warning=warning,
        )

    if len(pans) >= 2:
        return ScanResult(
            status=ScanStatus.MULTI_PAN,
            file_count=1,
            detected_pans=pans,
            auto_select=False,
            auto_send=False,
            message=f"{len(pans)} different PANs found — please select client manually",
            timed_out=timed_out,
            warning=warning,
        )

    # Exactly 1 unique PAN found.
    single_pan = pans[0]
    matched_client = pan_lookup(single_pan)
    if matched_client is not None:
        return ScanResult(
            status=ScanStatus.MATCHED_SINGLE_PAN,
            file_count=1,
            detected_pans=[single_pan],
            auto_select=True,
            auto_send=False,  # NEVER auto-send
            matched_client=matched_client,
            message=f"Auto-selected via PAN {single_pan} — Review & click Send",
            timed_out=timed_out,
            warning=warning,
        )

    return ScanResult(
        status=ScanStatus.UNMATCHED_SINGLE_PAN,
        file_count=1,
        detected_pans=[single_pan],
        auto_select=False,
        auto_send=False,
        unmatched_pan=single_pan,
        message=f"PAN {single_pan} detected (not in database)",
        timed_out=timed_out,
        warning=warning,
    )
