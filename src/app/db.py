"""SQLite database layer, normalization helpers, and CRUD operations."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from app.config import (
    DEFAULT_CLOUD_API_BASE_URL,
    DEFAULT_EMAIL_SMTP_HOST,
    DEFAULT_EMAIL_SMTP_PORT,
    DEFAULT_EMAIL_SMTP_SECURITY,
    DEFAULT_GITHUB_REPO,
    DEFAULT_MAX_SCAN_MB,
    get_default_db_path,
)
from app.security import protect_secret, unprotect_secret

PAN_FULL_REGEX = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_EMAIL_SIMPLE_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_NON_DIGIT_REGEX = re.compile(r"\D+")
_PHONE_LIKE_QUERY_REGEX = re.compile(r"^[+\d\s\-().]+$")

VALID_SEND_STATUSES = ("SENT", "QUEUED", "FAILED", "OPENED_DESKTOP", "CANCELLED")


class DuplicateClientError(ValueError):
    """Raised when attempting to insert/update a client with a duplicate PAN."""


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def normalize_pan(raw: str | None) -> str | None:
    """Normalize and validate an Indian PAN. Returns None if blank."""
    if raw is None:
        return None
    cleaned = raw.strip().upper().replace(" ", "")
    if not cleaned:
        return None
    if not PAN_FULL_REGEX.match(cleaned):
        raise ValueError(f"Invalid PAN format: '{raw}'. Expected format: ABCDE1234F.")
    return cleaned


def is_valid_pan(raw: str | None) -> bool:
    """Return True if raw string matches strict 10-character PAN format."""
    if not raw:
        return False
    return bool(PAN_FULL_REGEX.match(raw.strip().upper().replace(" ", "")))


def normalize_indian_mobile(raw: str) -> str:
    """Normalize an Indian mobile number to E.164 format (+91XXXXXXXXXX).

    Accepts:
      - 9876543210
      - 09876543210
      - 919876543210
      - +91-9876543210
      - 0091 98765 43210
    """
    if raw is None:
        raise ValueError("Mobile number is required.")
    text = str(raw).strip()
    if not text:
        raise ValueError("Mobile number is required.")
    # Reject strings containing alphabetic characters
    if re.search(r"[A-Za-z]", text):
        raise ValueError(f"Invalid mobile number: '{raw}'.")

    digits = _NON_DIGIT_REGEX.sub("", text)
    if len(digits) == 14 and digits.startswith("0091"):
        digits = digits[4:]
    elif len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]

    if len(digits) != 10 or digits[0] not in "6789":
        raise ValueError(
            f"Invalid Indian mobile number: '{raw}'. Expected a 10-digit number starting with 6-9."
        )
    return f"+91{digits}"


def normalize_optional_mobile(raw: str | None) -> str:
    """Normalize an optional secondary mobile number; blank returns ''."""
    if raw is None or not str(raw).strip():
        return ""
    return normalize_indian_mobile(str(raw))


def mobile_for_whatsapp(e164_mobile: str) -> str:
    """Return digits-only mobile number (e.g. '919876543210') for WhatsApp URLs/API."""
    digits = _NON_DIGIT_REGEX.sub("", e164_mobile or "")
    if len(digits) == 10:
        return f"91{digits}"
    return digits


def normalize_email(raw: str | None) -> str:
    """Return trimmed lowercase email address."""
    if raw is None:
        return ""
    return str(raw).strip().lower()


def is_valid_email(raw: str | None) -> bool:
    """Light sanity check for optional email addresses (blank is valid)."""
    if raw is None or not str(raw).strip():
        return True
    return bool(_EMAIL_SIMPLE_REGEX.match(str(raw).strip()))


def current_windows_user() -> str:
    """Return current OS username for audit logs."""
    return os.environ.get("USERNAME") or os.environ.get("USER") or "unknown"


def _escape_like(value: str) -> str:
    """Escape SQL LIKE wildcard characters."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@dataclass(slots=True)
class Client:
    id: int
    name: str
    pan: str | None
    mobile: str
    alt_mobile: str
    email: str
    group_tag: str
    notes: str
    is_active: bool
    created_at: str
    updated_at: str


@dataclass(slots=True)
class SendLogEntry:
    id: int
    timestamp: str
    client_id: int | None
    client_name: str
    pan: str | None
    mobile: str
    files: list[str]
    message_preview: str
    provider_mode: str
    status: str
    error_detail: str
    windows_user: str


@dataclass(slots=True)
class MessageTemplate:
    id: int
    title: str
    body: str
    wa_approved_template_name: str
    is_default: bool


DEFAULT_TEMPLATES: tuple[tuple[str, str, str, int], ...] = (
    (
        "General Document Share",
        "Hello {name}, please find attached {file_count} file(s): {filename}. (PAN: {pan})",
        "",
        1,
    ),
    (
        "Acknowledge Receipt",
        "Dear {name}, sharing your document ({filename}) dated {date}. Kindly acknowledge receipt.",
        "",
        0,
    ),
    (
        "Tax / Compliance Filing",
        "Hi {name}, attached are your tax/compliance documents ({filename}). Please reach out for any queries.",
        "",
        0,
    ),
)

DEFAULT_SETTINGS: dict[str, str] = {
    "app_theme": "light",
    "db_path": "",
    "always_on_top": "0",
    "dock_position": "center",
    "provider_mode": "desktop_link",
    "cloud_api_phone_id": "",
    "cloud_api_token_encrypted": "",
    "cloud_api_base_url": DEFAULT_CLOUD_API_BASE_URL,
    "cloud_api_default_template": "",
    "auto_update_enabled": "1",
    "auto_update_silent_install": "0",
    "github_repo": DEFAULT_GITHUB_REPO,
    "scan_content_enabled": "1",
    "pan_strict_regex": "1",
    "max_scan_mb": str(DEFAULT_MAX_SCAN_MB),
    "last_update_check": "",
    "prefill_default_template": "0",
    "last_send_channel": "whatsapp",
    "email_preset": "yahoo",
    "email_smtp_host": DEFAULT_EMAIL_SMTP_HOST,
    "email_smtp_port": str(DEFAULT_EMAIL_SMTP_PORT),
    "email_smtp_security": DEFAULT_EMAIL_SMTP_SECURITY,
    "email_from_address": "",
    "email_display_name": "",
    "email_password_encrypted": "",
    "email_default_bcc": "",
    "email_default_subject": "",
    "email_default_body": "",
}


def render_template(
    body: str,
    client: Client,
    files: Iterable[Path | str],
    *,
    date_str: str | None = None,
) -> str:
    """Substitute supported placeholders in a message template.

    Supported: {name}, {pan}, {filename}, {file_count}, {date}.
    Unknown placeholders are left intact instead of raising KeyError.
    """
    names = [Path(f).name for f in files]
    file_count = len(names)
    if file_count == 0:
        filename_display = "no file"
    elif file_count == 1:
        filename_display = names[0]
    elif file_count <= 3:
        filename_display = ", ".join(names)
    else:
        filename_display = f"{names[0]}, {names[1]} (+{file_count - 2} more)"

    values = {
        "name": client.name,
        "pan": client.pan or "N/A",
        "filename": filename_display,
        "file_count": str(file_count),
        "date": date_str or datetime.now().strftime("%d-%b-%Y"),
    }

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        return values.get(key, match.group(0))

    return re.sub(r"\{([a-z_]+)\}", _replace, body or "")


class Database:
    """SQLite database manager with WAL mode and indexed client search."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path else get_default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._configure_pragmas()
        self._init_schema()
        self._seed_defaults()

    def _configure_pragmas(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON;")
            self._conn.execute("PRAGMA busy_timeout = 5000;")
            try:
                self._conn.execute("PRAGMA journal_mode = WAL;")
            except sqlite3.OperationalError:
                # Some SMB/LAN shares do not support WAL locking cleanly.
                self._conn.execute("PRAGMA journal_mode = DELETE;")
            self._conn.execute("PRAGMA synchronous = NORMAL;")

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS clients (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    pan TEXT UNIQUE,
                    mobile TEXT NOT NULL,
                    alt_mobile TEXT NOT NULL DEFAULT '',
                    email TEXT NOT NULL DEFAULT '',
                    group_tag TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_clients_search
                    ON clients(name, pan, mobile, email);
                CREATE INDEX IF NOT EXISTS idx_clients_pan
                    ON clients(pan);
                CREATE INDEX IF NOT EXISTS idx_clients_mobile
                    ON clients(mobile);
                CREATE INDEX IF NOT EXISTS idx_clients_email
                    ON clients(email);
                CREATE INDEX IF NOT EXISTS idx_clients_active_name
                    ON clients(is_active, name COLLATE NOCASE);

                CREATE TABLE IF NOT EXISTS send_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    client_id INTEGER,
                    client_name TEXT NOT NULL,
                    pan TEXT,
                    mobile TEXT NOT NULL,
                    files_json TEXT NOT NULL,
                    message_preview TEXT NOT NULL,
                    provider_mode TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error_detail TEXT NOT NULL DEFAULT '',
                    windows_user TEXT NOT NULL,
                    FOREIGN KEY (client_id) REFERENCES clients(id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_send_logs_timestamp
                    ON send_logs(timestamp DESC);
                CREATE INDEX IF NOT EXISTS idx_send_logs_status
                    ON send_logs(status);

                CREATE TABLE IF NOT EXISTS templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    body TEXT NOT NULL,
                    wa_approved_template_name TEXT NOT NULL DEFAULT '',
                    is_default INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def _seed_defaults(self) -> None:
        with self._lock:
            existing_templates = self._conn.execute(
                "SELECT COUNT(*) FROM templates"
            ).fetchone()[0]
            if existing_templates == 0:
                self._conn.executemany(
                    """
                    INSERT INTO templates (title, body, wa_approved_template_name, is_default)
                    VALUES (?, ?, ?, ?)
                    """,
                    DEFAULT_TEMPLATES,
                )

            for key, value in DEFAULT_SETTINGS.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, value),
                )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def _row_to_client(row: sqlite3.Row) -> Client:
        return Client(
            id=int(row["id"]),
            name=row["name"],
            pan=row["pan"],
            mobile=row["mobile"],
            alt_mobile=row["alt_mobile"] or "",
            email=row["email"] or "",
            group_tag=row["group_tag"] or "",
            notes=row["notes"] or "",
            is_active=bool(row["is_active"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_to_log(row: sqlite3.Row) -> SendLogEntry:
        try:
            files = json.loads(row["files_json"] or "[]")
            if not isinstance(files, list):
                files = []
        except json.JSONDecodeError:
            files = []
        return SendLogEntry(
            id=int(row["id"]),
            timestamp=row["timestamp"],
            client_id=int(row["client_id"]) if row["client_id"] is not None else None,
            client_name=row["client_name"],
            pan=row["pan"],
            mobile=row["mobile"],
            files=[str(f) for f in files],
            message_preview=row["message_preview"] or "",
            provider_mode=row["provider_mode"] or "",
            status=row["status"] or "",
            error_detail=row["error_detail"] or "",
            windows_user=row["windows_user"] or "",
        )

    @staticmethod
    def _row_to_template(row: sqlite3.Row) -> MessageTemplate:
        return MessageTemplate(
            id=int(row["id"]),
            title=row["title"],
            body=row["body"],
            wa_approved_template_name=row["wa_approved_template_name"] or "",
            is_default=bool(row["is_default"]),
        )

    # ------------------------------------------------------------------
    # Client CRUD & Search
    # ------------------------------------------------------------------

    def add_client(
        self,
        *,
        name: str,
        mobile: str,
        pan: str | None = None,
        alt_mobile: str | None = None,
        email: str | None = None,
        group_tag: str | None = None,
        notes: str | None = None,
    ) -> Client:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Client name is required.")
        clean_pan = normalize_pan(pan)
        clean_mobile = normalize_indian_mobile(mobile)
        clean_alt_mobile = normalize_optional_mobile(alt_mobile)
        clean_email = normalize_email(email)
        if not is_valid_email(clean_email):
            raise ValueError(f"Invalid email address: '{email}'.")
        clean_group = (group_tag or "").strip()
        clean_notes = (notes or "").strip()
        now = utc_now_iso()

        with self._lock:
            try:
                cur = self._conn.execute(
                    """
                    INSERT INTO clients
                        (name, pan, mobile, alt_mobile, email, group_tag, notes, is_active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        clean_name,
                        clean_pan,
                        clean_mobile,
                        clean_alt_mobile,
                        clean_email,
                        clean_group,
                        clean_notes,
                        now,
                        now,
                    ),
                )
                self._conn.commit()
                new_id = int(cur.lastrowid)
            except sqlite3.IntegrityError as exc:
                raise DuplicateClientError(
                    f"A client with PAN '{clean_pan}' already exists."
                ) from exc
            row = self._conn.execute(
                "SELECT * FROM clients WHERE id = ?", (new_id,)
            ).fetchone()
            return self._row_to_client(row)

    def update_client(
        self,
        client_id: int,
        *,
        name: str,
        mobile: str,
        pan: str | None = None,
        alt_mobile: str | None = None,
        email: str | None = None,
        group_tag: str | None = None,
        notes: str | None = None,
    ) -> Client:
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("Client name is required.")
        clean_pan = normalize_pan(pan)
        clean_mobile = normalize_indian_mobile(mobile)
        clean_alt_mobile = normalize_optional_mobile(alt_mobile)
        clean_email = normalize_email(email)
        if not is_valid_email(clean_email):
            raise ValueError(f"Invalid email address: '{email}'.")
        clean_group = (group_tag or "").strip()
        clean_notes = (notes or "").strip()
        now = utc_now_iso()

        with self._lock:
            try:
                cur = self._conn.execute(
                    """
                    UPDATE clients
                    SET name = ?, pan = ?, mobile = ?, alt_mobile = ?, email = ?,
                        group_tag = ?, notes = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_name,
                        clean_pan,
                        clean_mobile,
                        clean_alt_mobile,
                        clean_email,
                        clean_group,
                        clean_notes,
                        now,
                        client_id,
                    ),
                )
                if cur.rowcount == 0:
                    raise ValueError(f"Client ID {client_id} not found.")
                self._conn.commit()
            except sqlite3.IntegrityError as exc:
                raise DuplicateClientError(
                    f"Another client already uses PAN '{clean_pan}'."
                ) from exc
            row = self._conn.execute(
                "SELECT * FROM clients WHERE id = ?", (client_id,)
            ).fetchone()
            return self._row_to_client(row)

    def set_client_active(self, client_id: int, is_active: bool) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                "UPDATE clients SET is_active = ?, updated_at = ? WHERE id = ?",
                (1 if is_active else 0, now, client_id),
            )
            self._conn.commit()

    def delete_client_permanently(self, client_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM clients WHERE id = ?", (client_id,))
            self._conn.commit()

    def get_client(self, client_id: int) -> Client | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM clients WHERE id = ?", (client_id,)
            ).fetchone()
            return self._row_to_client(row) if row else None

    def find_client_by_pan(
        self, pan: str, *, include_archived: bool = False
    ) -> Client | None:
        if not pan:
            return None
        cleaned = pan.strip().upper().replace(" ", "")
        sql = "SELECT * FROM clients WHERE pan = ?"
        params: list[object] = [cleaned]
        if not include_archived:
            sql += " AND is_active = 1"
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
            return self._row_to_client(row) if row else None

    def find_client_by_mobile(
        self, mobile: str, *, include_archived: bool = False
    ) -> Client | None:
        if not mobile:
            return None
        try:
            normalized = normalize_indian_mobile(mobile)
        except ValueError:
            return None
        sql = "SELECT * FROM clients WHERE mobile = ?"
        params: list[object] = [normalized]
        if not include_archived:
            sql += " AND is_active = 1"
        sql += " ORDER BY id ASC LIMIT 1"
        with self._lock:
            row = self._conn.execute(sql, params).fetchone()
            return self._row_to_client(row) if row else None

    def search_clients(
        self,
        query: str = "",
        group_tag: str = "",
        *,
        include_archived: bool = False,
        limit: int = 10000,
    ) -> list[Client]:
        clauses: list[str] = []
        params: list[object] = []

        if not include_archived:
            clauses.append("is_active = 1")

        clean_group = (group_tag or "").strip()
        if clean_group:
            clauses.append("group_tag = ?")
            params.append(clean_group)

        clean_query = (query or "").strip()
        if clean_query:
            pattern = f"%{_escape_like(clean_query.lower())}%"
            subclauses = [
                "LOWER(name) LIKE ? ESCAPE '\\'",
                "LOWER(COALESCE(pan, '')) LIKE ? ESCAPE '\\'",
                "LOWER(mobile) LIKE ? ESCAPE '\\'",
                "LOWER(COALESCE(alt_mobile, '')) LIKE ? ESCAPE '\\'",
                "LOWER(COALESCE(email, '')) LIKE ? ESCAPE '\\'",
                "LOWER(COALESCE(group_tag, '')) LIKE ? ESCAPE '\\'",
            ]
            params.extend([pattern] * 6)

            # Support formatted phone queries like "98765 43210" or "+91-98765"
            if _PHONE_LIKE_QUERY_REGEX.match(clean_query):
                digits_only = _NON_DIGIT_REGEX.sub("", clean_query)
                if len(digits_only) >= 4:
                    digit_pattern = f"%{digits_only}%"
                    subclauses.append("mobile LIKE ?")
                    subclauses.append("COALESCE(alt_mobile, '') LIKE ?")
                    params.extend([digit_pattern, digit_pattern])

            clauses.append("(" + " OR ".join(subclauses) + ")")

        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            f"SELECT * FROM clients{where_sql} "
            "ORDER BY name COLLATE NOCASE ASC, id ASC LIMIT ?"
        )
        params.append(limit)

        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_client(r) for r in rows]

    def get_groups(self, *, include_archived: bool = False) -> list[str]:
        sql = "SELECT DISTINCT group_tag FROM clients WHERE TRIM(group_tag) != ''"
        if not include_archived:
            sql += " AND is_active = 1"
        sql += " ORDER BY group_tag COLLATE NOCASE ASC"
        with self._lock:
            return [str(r[0]) for r in self._conn.execute(sql).fetchall()]

    def count_clients(self, *, include_archived: bool = False) -> int:
        sql = "SELECT COUNT(*) FROM clients"
        if not include_archived:
            sql += " WHERE is_active = 1"
        with self._lock:
            return int(self._conn.execute(sql).fetchone()[0])

    def bulk_insert_clients(self, records: Iterable[dict[str, str | None]]) -> int:
        """Fast transactional batch insert (useful for testing/benchmarking)."""
        now = utc_now_iso()
        payload = []
        for rec in records:
            payload.append(
                (
                    (rec.get("name") or "").strip(),
                    normalize_pan(rec.get("pan")),
                    normalize_indian_mobile(rec.get("mobile") or ""),
                    normalize_optional_mobile(rec.get("alt_mobile")),
                    normalize_email(rec.get("email")),
                    (rec.get("group_tag") or "").strip(),
                    (rec.get("notes") or "").strip(),
                    now,
                    now,
                )
            )
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO clients
                    (name, pan, mobile, alt_mobile, email, group_tag, notes, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                payload,
            )
            self._conn.commit()
        return len(payload)

    # ------------------------------------------------------------------
    # Send Logs (Audit Trail)
    # ------------------------------------------------------------------

    def add_send_log(
        self,
        *,
        client_id: int | None,
        client_name: str,
        pan: str | None,
        mobile: str,
        files: Iterable[Path | str],
        message_preview: str,
        provider_mode: str,
        status: str,
        error_detail: str = "",
        windows_user: str | None = None,
    ) -> int:
        if status not in VALID_SEND_STATUSES:
            raise ValueError(f"Invalid send log status: {status}")
        files_list = [str(f) for f in files]
        preview = (message_preview or "")[:500]
        user = windows_user or current_windows_user()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO send_logs
                    (timestamp, client_id, client_name, pan, mobile, files_json,
                     message_preview, provider_mode, status, error_detail, windows_user)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utc_now_iso(),
                    client_id,
                    client_name,
                    pan,
                    mobile,
                    json.dumps(files_list, ensure_ascii=False),
                    preview,
                    provider_mode,
                    status,
                    error_detail or "",
                    user,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_send_logs(
        self,
        query: str = "",
        status: str = "",
        *,
        limit: int = 500,
    ) -> list[SendLogEntry]:
        clauses: list[str] = []
        params: list[object] = []

        if status and status.upper() != "ALL":
            clauses.append("status = ?")
            params.append(status.upper())

        clean_query = (query or "").strip().lower()
        if clean_query:
            pattern = f"%{_escape_like(clean_query)}%"
            clauses.append(
                "("
                "LOWER(client_name) LIKE ? ESCAPE '\\' OR "
                "LOWER(COALESCE(pan, '')) LIKE ? ESCAPE '\\' OR "
                "LOWER(mobile) LIKE ? ESCAPE '\\' OR "
                "LOWER(files_json) LIKE ? ESCAPE '\\' OR "
                "LOWER(message_preview) LIKE ? ESCAPE '\\' OR "
                "LOWER(windows_user) LIKE ? ESCAPE '\\'"
                ")"
            )
            params.extend([pattern] * 6)

        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM send_logs{where_sql} ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [self._row_to_log(r) for r in rows]

    # ------------------------------------------------------------------
    # Message Templates
    # ------------------------------------------------------------------

    def list_templates(self) -> list[MessageTemplate]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM templates ORDER BY is_default DESC, id ASC"
            ).fetchall()
            return [self._row_to_template(r) for r in rows]

    def get_default_template(self) -> MessageTemplate | None:
        templates = self.list_templates()
        return templates[0] if templates else None

    def save_template(
        self,
        *,
        title: str,
        body: str,
        wa_approved_template_name: str = "",
        is_default: bool = False,
        template_id: int | None = None,
    ) -> MessageTemplate:
        clean_title = (title or "").strip()
        if not clean_title:
            raise ValueError("Template title is required.")
        clean_body = (body or "").strip()
        if not clean_body:
            raise ValueError("Template body is required.")
        clean_wa = (wa_approved_template_name or "").strip()

        with self._lock:
            if is_default:
                self._conn.execute("UPDATE templates SET is_default = 0")
            if template_id is None:
                cur = self._conn.execute(
                    """
                    INSERT INTO templates (title, body, wa_approved_template_name, is_default)
                    VALUES (?, ?, ?, ?)
                    """,
                    (clean_title, clean_body, clean_wa, 1 if is_default else 0),
                )
                target_id = int(cur.lastrowid)
            else:
                self._conn.execute(
                    """
                    UPDATE templates
                    SET title = ?, body = ?, wa_approved_template_name = ?, is_default = ?
                    WHERE id = ?
                    """,
                    (clean_title, clean_body, clean_wa, 1 if is_default else 0, template_id),
                )
                target_id = template_id
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM templates WHERE id = ?", (target_id,)
            ).fetchone()
            return self._row_to_template(row)

    def delete_template(self, template_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM templates WHERE id = ?", (template_id,))
            self._conn.commit()

    # ------------------------------------------------------------------
    # Settings (Key-Value)
    # ------------------------------------------------------------------

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            if row is None:
                return DEFAULT_SETTINGS.get(key, default)
            return str(row["value"])

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, "" if value is None else str(value)),
            )
            self._conn.commit()

    def get_bool_setting(self, key: str, default: bool = False) -> bool:
        raw = self.get_setting(key, "1" if default else "0").strip().lower()
        return raw in ("1", "true", "yes", "on")

    def set_bool_setting(self, key: str, value: bool) -> None:
        self.set_setting(key, "1" if value else "0")

    def get_all_settings(self) -> dict[str, str]:
        with self._lock:
            result = dict(DEFAULT_SETTINGS)
            for row in self._conn.execute("SELECT key, value FROM settings").fetchall():
                result[str(row["key"])] = str(row["value"])
            return result

    def get_cloud_api_token(self) -> str:
        stored = self.get_setting("cloud_api_token_encrypted", "")
        if not stored:
            return ""
        try:
            return unprotect_secret(stored)
        except Exception:
            return ""

    def set_cloud_api_token(self, plaintext: str) -> None:
        encrypted = protect_secret(plaintext.strip()) if plaintext.strip() else ""
        self.set_setting("cloud_api_token_encrypted", encrypted)

    def get_email_password(self) -> str:
        stored = self.get_setting("email_password_encrypted", "")
        if not stored:
            return ""
        try:
            return unprotect_secret(stored)
        except Exception:
            return ""

    def set_email_password(self, plaintext: str) -> None:
        # Remove spaces often shown when copying 16-char Yahoo/Google App Passwords.
        cleaned = (plaintext or "").replace(" ", "").strip()
        encrypted = protect_secret(cleaned) if cleaned else ""
        self.set_setting("email_password_encrypted", encrypted)
