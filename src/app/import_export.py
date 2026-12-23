"""Excel (.xlsx) and CSV client import/export with validation and deduplication."""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill

from app.db import (
    Client,
    Database,
    DuplicateClientError,
    SendLogEntry,
    is_valid_email,
    normalize_email,
    normalize_indian_mobile,
    normalize_optional_mobile,
    normalize_pan,
)

CANONICAL_FIELDS: tuple[str, ...] = (
    "name",
    "pan",
    "mobile",
    "alt_mobile",
    "email",
    "group_tag",
    "notes",
)

FIELD_LABELS: dict[str, str] = {
    "name": "Name *",
    "pan": "PAN",
    "mobile": "Mobile *",
    "alt_mobile": "Alt Mobile",
    "email": "Email",
    "group_tag": "Group / Tag",
    "notes": "Notes",
}

_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "name": (
        "name",
        "client name",
        "client",
        "full name",
        "party name",
        "entity name",
        "assessee name",
    ),
    "pan": ("pan", "pan no", "pan number", "pan card", "permanent account number"),
    "mobile": (
        "mobile",
        "mobile no",
        "mobile number",
        "phone",
        "phone no",
        "phone number",
        "whatsapp",
        "whatsapp no",
        "whatsapp number",
        "contact",
        "contact no",
        "cell",
    ),
    "alt_mobile": (
        "alt mobile",
        "alternate mobile",
        "alt phone",
        "secondary mobile",
        "mobile 2",
        "phone 2",
        "secondary phone",
    ),
    "email": ("email", "email id", "email address", "e mail", "mail"),
    "group_tag": ("group", "group tag", "tag", "category", "type", "service", "department"),
    "notes": ("notes", "note", "remarks", "remark", "comment", "comments"),
}

_EXPORT_HEADERS: list[str] = [
    "Name",
    "PAN",
    "Mobile",
    "Alt Mobile",
    "Email",
    "Group",
    "Notes",
    "Active",
]


def _normalize_header(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (raw or "").strip().lower()).strip()


def _cell_to_str(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, float):
        # Excel stores numeric phone numbers as floats (e.g. 9876543210.0)
        if value.is_integer():
            return str(int(value))
        return f"{value:g}"
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def read_tabular_file(path: Path | str) -> tuple[list[str], list[list[str]]]:
    """Read headers and rows from an .xlsx, .xlsm, or .csv file."""
    file_path = Path(path)
    suffix = file_path.suffix.lower()

    if suffix in (".xlsx", ".xlsm"):
        wb = load_workbook(filename=str(file_path), read_only=True, data_only=True)
        try:
            ws = wb.active
            if ws is None:
                return [], []
            raw_rows = list(ws.iter_rows(values_only=True))
        finally:
            wb.close()
        if not raw_rows:
            return [], []
        headers = [_cell_to_str(c) for c in raw_rows[0]]
        width = len(headers)
        rows: list[list[str]] = []
        for raw_row in raw_rows[1:]:
            row = [_cell_to_str(c) for c in raw_row[:width]]
            if len(row) < width:
                row.extend([""] * (width - len(row)))
            if any(cell != "" for cell in row):
                rows.append(row)
        return headers, rows

    if suffix == ".csv":
        content = None
        for encoding in ("utf-8-sig", "utf-8", "latin-1"):
            try:
                content = file_path.read_text(encoding=encoding)
                break
            except UnicodeDecodeError:
                continue
        if content is None:
            raise ValueError(f"Unable to decode CSV file: {file_path.name}")
        reader = csv.reader(content.splitlines())
        all_rows = [r for r in reader if any(c.strip() for c in r)]
        if not all_rows:
            return [], []
        headers = [c.strip() for c in all_rows[0]]
        width = len(headers)
        rows = []
        for raw_row in all_rows[1:]:
            row = [c.strip() for c in raw_row[:width]]
            if len(row) < width:
                row.extend([""] * (width - len(row)))
            rows.append(row)
        return headers, rows

    raise ValueError(f"Unsupported file format '{suffix}'. Please use .xlsx or .csv.")


def auto_map_columns(headers: list[str]) -> dict[str, int | None]:
    """Guess column index mapping from spreadsheet headers."""
    normalized = [_normalize_header(h) for h in headers]
    mapping: dict[str, int | None] = {field: None for field in CANONICAL_FIELDS}
    used_indices: set[int] = set()

    # Exact alias match first
    for field_name in CANONICAL_FIELDS:
        aliases = _HEADER_ALIASES[field_name]
        for idx, norm_header in enumerate(normalized):
            if idx in used_indices:
                continue
            if norm_header in aliases:
                mapping[field_name] = idx
                used_indices.add(idx)
                break

    # Substring fallback for remaining fields
    for field_name in CANONICAL_FIELDS:
        if mapping[field_name] is not None:
            continue
        aliases = _HEADER_ALIASES[field_name]
        for idx, norm_header in enumerate(normalized):
            if idx in used_indices or not norm_header:
                continue
            if any(alias in norm_header for alias in aliases):
                # Avoid mapping 'alt mobile' to 'mobile'
                if field_name == "mobile" and ("alt" in norm_header or "2" in norm_header):
                    continue
                mapping[field_name] = idx
                used_indices.add(idx)
                break

    return mapping


@dataclass(slots=True)
class ImportRowPreview:
    row_number: int  # 1-based spreadsheet row number (header is row 1)
    status: str  # "valid_new", "duplicate_skip", "duplicate_update", "invalid"
    reason: str
    raw_values: list[str]
    cleaned: dict[str, str | None] = field(default_factory=dict)
    matched_client_id: int | None = None


@dataclass(slots=True)
class ImportPreview:
    headers: list[str]
    rows: list[ImportRowPreview]
    duplicate_strategy: str

    @property
    def valid_new_count(self) -> int:
        return sum(1 for r in self.rows if r.status == "valid_new")

    @property
    def duplicate_count(self) -> int:
        return sum(
            1 for r in self.rows if r.status in ("duplicate_skip", "duplicate_update")
        )

    @property
    def invalid_count(self) -> int:
        return sum(1 for r in self.rows if r.status == "invalid")

    @property
    def error_rows(self) -> list[ImportRowPreview]:
        return [r for r in self.rows if r.status == "invalid"]


@dataclass(slots=True)
class ImportResult:
    inserted: int
    updated: int
    skipped: int
    failed: int
    error_rows: list[ImportRowPreview]


def _extract_field(row: list[str], col_idx: int | None) -> str:
    if col_idx is None or col_idx < 0 or col_idx >= len(row):
        return ""
    return row[col_idx].strip()


def preview_import(
    db: Database,
    headers: list[str],
    rows: list[list[str]],
    column_map: dict[str, int | None],
    duplicate_strategy: str = "skip",
) -> ImportPreview:
    """Validate rows and detect duplicates against DB and within the batch."""
    if duplicate_strategy not in ("skip", "update"):
        raise ValueError("duplicate_strategy must be 'skip' or 'update'.")

    # Pre-index existing clients (including archived so PAN unique constraints are respected).
    all_existing = db.search_clients(include_archived=True, limit=1_000_000)
    by_pan: dict[str, Client] = {
        c.pan: c for c in all_existing if c.pan
    }
    by_mobile: dict[str, Client] = {}
    for c in all_existing:
        by_mobile.setdefault(c.mobile, c)

    seen_batch_pans: dict[str, int] = {}
    seen_batch_mobiles: dict[str, int] = {}

    preview_rows: list[ImportRowPreview] = []
    for offset, raw_row in enumerate(rows):
        row_num = offset + 2
        errors: list[str] = []

        raw_name = _extract_field(raw_row, column_map.get("name"))
        raw_pan = _extract_field(raw_row, column_map.get("pan"))
        raw_mobile = _extract_field(raw_row, column_map.get("mobile"))
        raw_alt_mobile = _extract_field(raw_row, column_map.get("alt_mobile"))
        raw_email = _extract_field(raw_row, column_map.get("email"))
        raw_group = _extract_field(raw_row, column_map.get("group_tag"))
        raw_notes = _extract_field(raw_row, column_map.get("notes"))

        if not raw_name:
            errors.append("Name is required")

        norm_pan: str | None = None
        if raw_pan:
            try:
                norm_pan = normalize_pan(raw_pan)
            except ValueError as exc:
                errors.append(str(exc))

        norm_mobile = ""
        try:
            norm_mobile = normalize_indian_mobile(raw_mobile)
        except ValueError as exc:
            errors.append(str(exc))

        norm_alt_mobile = ""
        if raw_alt_mobile:
            try:
                norm_alt_mobile = normalize_optional_mobile(raw_alt_mobile)
            except ValueError as exc:
                errors.append(f"Alt Mobile: {exc}")

        norm_email = normalize_email(raw_email)
        if not is_valid_email(norm_email):
            errors.append(f"Invalid email: '{raw_email}'")

        if errors:
            preview_rows.append(
                ImportRowPreview(
                    row_number=row_num,
                    status="invalid",
                    reason="; ".join(errors),
                    raw_values=list(raw_row),
                )
            )
            continue

        cleaned: dict[str, str | None] = {
            "name": raw_name,
            "pan": norm_pan,
            "mobile": norm_mobile,
            "alt_mobile": norm_alt_mobile,
            "email": norm_email,
            "group_tag": raw_group,
            "notes": raw_notes,
        }

        # Duplicate check against existing DB: match by PAN if provided, else Mobile.
        matched: Client | None = None
        match_desc = ""
        if norm_pan and norm_pan in by_pan:
            matched = by_pan[norm_pan]
            match_desc = f"PAN {norm_pan}"
        elif not norm_pan and norm_mobile in by_mobile:
            matched = by_mobile[norm_mobile]
            match_desc = f"Mobile {norm_mobile}"
        elif norm_pan and norm_mobile in by_mobile and not by_mobile[norm_mobile].pan:
            # Existing client had blank PAN and same mobile — safe match
            matched = by_mobile[norm_mobile]
            match_desc = f"Mobile {norm_mobile}"

        if matched is not None:
            status = "duplicate_update" if duplicate_strategy == "update" else "duplicate_skip"
            action = "Will update" if duplicate_strategy == "update" else "Will skip"
            preview_rows.append(
                ImportRowPreview(
                    row_number=row_num,
                    status=status,
                    reason=f"{action} existing '{matched.name}' (matched by {match_desc})",
                    raw_values=list(raw_row),
                    cleaned=cleaned,
                    matched_client_id=matched.id,
                )
            )
            continue

        # Duplicate check within the same uploaded file
        if norm_pan and norm_pan in seen_batch_pans:
            first_row = seen_batch_pans[norm_pan]
            preview_rows.append(
                ImportRowPreview(
                    row_number=row_num,
                    status="duplicate_skip",
                    reason=f"Duplicate PAN {norm_pan} inside file (same as row {first_row})",
                    raw_values=list(raw_row),
                    cleaned=cleaned,
                )
            )
            continue
        if not norm_pan and norm_mobile in seen_batch_mobiles:
            first_row = seen_batch_mobiles[norm_mobile]
            preview_rows.append(
                ImportRowPreview(
                    row_number=row_num,
                    status="duplicate_skip",
                    reason=f"Duplicate Mobile {norm_mobile} inside file (same as row {first_row})",
                    raw_values=list(raw_row),
                    cleaned=cleaned,
                )
            )
            continue

        if norm_pan:
            seen_batch_pans[norm_pan] = row_num
        else:
            seen_batch_mobiles[norm_mobile] = row_num

        preview_rows.append(
            ImportRowPreview(
                row_number=row_num,
                status="valid_new",
                reason="Ready to import",
                raw_values=list(raw_row),
                cleaned=cleaned,
            )
        )

    return ImportPreview(
        headers=list(headers),
        rows=preview_rows,
        duplicate_strategy=duplicate_strategy,
    )


def commit_import(db: Database, preview: ImportPreview) -> ImportResult:
    """Commit a validated ImportPreview to the database."""
    inserted = 0
    updated = 0
    skipped = 0
    error_rows: list[ImportRowPreview] = []

    for item in preview.rows:
        if item.status == "invalid":
            error_rows.append(item)
            continue
        if item.status == "duplicate_skip":
            skipped += 1
            continue

        data = item.cleaned
        try:
            if item.status == "valid_new":
                db.add_client(
                    name=data["name"] or "",
                    pan=data["pan"],
                    mobile=data["mobile"] or "",
                    alt_mobile=data["alt_mobile"],
                    email=data["email"],
                    group_tag=data["group_tag"],
                    notes=data["notes"],
                )
                inserted += 1
            elif item.status == "duplicate_update" and item.matched_client_id is not None:
                existing = db.get_client(item.matched_client_id)
                if existing is None:
                    db.add_client(
                        name=data["name"] or "",
                        pan=data["pan"],
                        mobile=data["mobile"] or "",
                        alt_mobile=data["alt_mobile"],
                        email=data["email"],
                        group_tag=data["group_tag"],
                        notes=data["notes"],
                    )
                    inserted += 1
                else:
                    # Preserve non-blank existing values when imported cell is blank.
                    db.update_client(
                        existing.id,
                        name=data["name"] or existing.name,
                        pan=data["pan"] if data["pan"] is not None else existing.pan,
                        mobile=data["mobile"] or existing.mobile,
                        alt_mobile=data["alt_mobile"] if data["alt_mobile"] else existing.alt_mobile,
                        email=data["email"] if data["email"] else existing.email,
                        group_tag=data["group_tag"] if data["group_tag"] else existing.group_tag,
                        notes=data["notes"] if data["notes"] else existing.notes,
                    )
                    updated += 1
        except (ValueError, DuplicateClientError) as exc:
            error_rows.append(
                ImportRowPreview(
                    row_number=item.row_number,
                    status="invalid",
                    reason=str(exc),
                    raw_values=item.raw_values,
                )
            )

    return ImportResult(
        inserted=inserted,
        updated=updated,
        skipped=skipped,
        failed=len(error_rows),
        error_rows=error_rows,
    )


def write_error_report_csv(
    headers: list[str],
    error_rows: Iterable[ImportRowPreview],
    out_path: Path | str,
) -> Path:
    """Write invalid/failed import rows with their reasons to a CSV file."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["Row #", *headers, "Error Reason"])
        for row in error_rows:
            writer.writerow([row.row_number, *row.raw_values, row.reason])
    return target


def _style_header_and_autofit(ws: object, header_count: int) -> None:
    header_fill = PatternFill(start_color="0D6E62", end_color="0D6E62", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF")
    for col_idx in range(1, header_count + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
    ws.freeze_panes = "A2"
    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            val_len = len(str(cell.value)) if cell.value is not None else 0
            if val_len > max_len:
                max_len = val_len
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 12), 48)


def export_clients(clients: Iterable[Client], out_path: Path | str) -> Path:
    """Export clients to .xlsx or .csv."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    suffix = target.suffix.lower()

    data_rows = [
        [
            c.name,
            c.pan or "",
            c.mobile,
            c.alt_mobile,
            c.email,
            c.group_tag,
            c.notes,
            "Yes" if c.is_active else "No",
        ]
        for c in clients
    ]

    if suffix == ".csv":
        with target.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(_EXPORT_HEADERS)
            writer.writerows(data_rows)
        return target

    if suffix == ".xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = "Clients"
        ws.append(_EXPORT_HEADERS)
        for row in data_rows:
            ws.append(row)
        _style_header_and_autofit(ws, len(_EXPORT_HEADERS))
        wb.save(str(target))
        return target

    raise ValueError(f"Unsupported export format '{suffix}'. Please use .xlsx or .csv.")


def export_send_logs(logs: Iterable[SendLogEntry], out_path: Path | str) -> Path:
    """Export send history logs to .xlsx or .csv."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    headers = [
        "Timestamp (UTC)",
        "Client Name",
        "PAN",
        "Mobile",
        "Files",
        "Message Preview",
        "Provider Mode",
        "Status",
        "Error Detail",
        "Windows User",
    ]
    data_rows = [
        [
            log.timestamp,
            log.client_name,
            log.pan or "",
            log.mobile,
            "; ".join(Path(p).name for p in log.files),
            log.message_preview,
            log.provider_mode,
            log.status,
            log.error_detail,
            log.windows_user,
        ]
        for log in logs
    ]

    suffix = target.suffix.lower()
    if suffix == ".csv":
        with target.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            writer.writerows(data_rows)
        return target

    if suffix == ".xlsx":
        wb = Workbook()
        ws = wb.active
        ws.title = "Send Logs"
        ws.append(headers)
        for row in data_rows:
            ws.append(row)
        _style_header_and_autofit(ws, len(headers))
        wb.save(str(target))
        return target

    raise ValueError(f"Unsupported export format '{suffix}'. Please use .xlsx or .csv.")


def generate_sample_template(out_path: Path | str) -> Path:
    """Create a clean ready-to-fill Client_Import_Template.xlsx with fictional rows."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    headers = ["Name", "PAN", "Mobile", "Alt Mobile", "Email", "Group", "Notes"]
    sample_rows = [
        [
            "Example Trading Co.",
            "AAACE1234F",
            "9876543210",
            "",
            "accounts@example.com",
            "GST",
            "Sample row - replace with your real client",
        ],
        [
            "Sample Individual",
            "ABCPE5678G",
            "+91-9123456789",
            "",
            "sample@example.com",
            "ITR",
            "Sample row - delete before importing",
        ],
    ]
    wb = Workbook()
    ws = wb.active
    ws.title = "Clients"
    ws.append(headers)
    for row in sample_rows:
        ws.append(row)
    _style_header_and_autofit(ws, len(headers))
    wb.save(str(target))
    return target
