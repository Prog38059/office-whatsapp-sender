"""Unit tests for SQLite schema, normalization, CRUD, templates, logs, and 5k-row perf."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

from app.db import (
    Database,
    DuplicateClientError,
    mobile_for_whatsapp,
    normalize_indian_mobile,
    normalize_pan,
    render_template,
)
from app.security import protect_secret, unprotect_secret


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("9876543210", "+919876543210"),
        ("09876543210", "+919876543210"),
        ("919876543210", "+919876543210"),
        ("+91-9876543210", "+919876543210"),
        ("+91 98765 43210", "+919876543210"),
        ("0091 (98765) 43210", "+919876543210"),
        ("6123456789", "+916123456789"),
    ],
)
def test_normalize_indian_mobile_valid(raw: str, expected: str) -> None:
    assert normalize_indian_mobile(raw) == expected
    assert mobile_for_whatsapp(expected) == expected.lstrip("+")


@pytest.mark.parametrize(
    "raw",
    ["", "12345", "5876543210", "987654321099", "98765abcde", "+1-555-123-4567"],
)
def test_normalize_indian_mobile_invalid(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_indian_mobile(raw)


def test_normalize_pan() -> None:
    assert normalize_pan(" abcde1234f ") == "ABCDE1234F"
    assert normalize_pan("") is None
    assert normalize_pan(None) is None
    with pytest.raises(ValueError):
        normalize_pan("INVALIDPAN")


def test_client_crud_and_pan_uniqueness(tmp_path: Path) -> None:
    db_file = tmp_path / "test.db"
    with Database(db_file) as db:
        c1 = db.add_client(
            name="Acme Pvt Ltd",
            pan="aaaca1234f",
            mobile="9876543210",
            email="ACME@Example.COM ",
            group_tag="GST",
            notes="Priority",
        )
        assert c1.pan == "AAACA1234F"
        assert c1.mobile == "+919876543210"
        assert c1.email == "acme@example.com"

        # Multiple PAN-less clients are allowed under UNIQUE(pan) with NULL.
        c2 = db.add_client(name="Walk-in One", mobile="9123456789", pan="")
        c3 = db.add_client(name="Walk-in Two", mobile="9234567890", pan=None)
        assert c2.pan is None and c3.pan is None

        # Duplicate PAN raises DuplicateClientError.
        with pytest.raises(DuplicateClientError):
            db.add_client(name="Duplicate Co", mobile="9345678901", pan="AAACA1234F")

        # Update works and persists.
        updated = db.update_client(
            c1.id,
            name="Acme India Pvt Ltd",
            pan="AAACA1234F",
            mobile="09876543210",
            email="billing@acme.in",
            group_tag="Audit",
        )
        assert updated.name == "Acme India Pvt Ltd"
        assert updated.group_tag == "Audit"
        assert db.find_client_by_pan("aaaca1234f").id == c1.id

        # Soft-delete (archive) hides client from active searches.
        db.set_client_active(c1.id, False)
        assert db.find_client_by_pan("AAACA1234F") is None
        assert db.count_clients() == 2
        assert db.count_clients(include_archived=True) == 3

        # Restore brings it back.
        db.set_client_active(c1.id, True)
        assert db.count_clients() == 3


def test_template_rendering_and_logs(tmp_path: Path) -> None:
    with Database(tmp_path / "test.db") as db:
        c = db.add_client(name="Rao & Sons", pan="AABFR1234K", mobile="9876543210")
        rendered = render_template(
            "Hello {name}, {file_count} file(s): {filename} (PAN {pan}) on {date} {unknown}",
            c,
            [Path("C:/docs/ITR_2025.pdf")],
            date_str="23-Dec-2026",
        )
        assert rendered == "Hello Rao & Sons, 1 file(s): ITR_2025.pdf (PAN AABFR1234K) on 23-Dec-2026 {unknown}"

        log_id = db.add_send_log(
            client_id=c.id,
            client_name=c.name,
            pan=c.pan,
            mobile=c.mobile,
            files=[Path("C:/docs/ITR_2025.pdf")],
            message_preview=rendered,
            provider_mode="desktop_link",
            status="OPENED_DESKTOP",
        )
        assert log_id > 0
        logs = db.get_send_logs(query="AABFR1234K", status="OPENED_DESKTOP")
        assert len(logs) == 1
        assert logs[0].client_name == "Rao & Sons"
        assert logs[0].files == ["C:\\docs\\ITR_2025.pdf"]


def test_search_performance_5000_clients(tmp_path: Path) -> None:
    with Database(tmp_path / "perf.db") as db:
        records = []
        for i in range(5000):
            # Unique PAN per client using base-26 suffix letters
            c1 = chr(ord("A") + (i // 676) % 26)
            c2 = chr(ord("A") + (i // 26) % 26)
            c3 = chr(ord("A") + (i % 26))
            pan = f"{c1}{c2}{c3}PA{i % 10000:04d}Z"
            records.append(
                {
                    "name": f"Client Entity {i:04d} Pvt Ltd",
                    "pan": pan,
                    "mobile": f"9{i:09d}"[:10],
                    "email": f"client{i}@example.com",
                    "group_tag": ["GST", "ITR", "Audit", "TDS"][i % 4],
                    "notes": "",
                }
            )
        assert db.bulk_insert_clients(records) == 5000

        t0 = time.perf_counter()
        hits = db.search_clients(query="client4999@example.com")
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert len(hits) == 1
        assert elapsed_ms < 50.0, f"Search took {elapsed_ms:.2f} ms (expected < 50 ms)"

        t1 = time.perf_counter()
        hits_name = db.search_clients(query="Entity 3210")
        elapsed_name_ms = (time.perf_counter() - t1) * 1000
        assert len(hits_name) == 1
        assert elapsed_name_ms < 50.0, f"Name search took {elapsed_name_ms:.2f} ms"


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows-only")
def test_dpapi_secret_roundtrip(tmp_path: Path) -> None:
    secret = "EAAGm0PX4ZCps_test_token_123456"
    enc = protect_secret(secret)
    assert enc.startswith("dpapi:")
    assert secret not in enc
    assert unprotect_secret(enc) == secret

    with Database(tmp_path / "sec.db") as db:
        db.set_cloud_api_token(secret)
        raw_stored = db.get_setting("cloud_api_token_encrypted")
        assert raw_stored.startswith("dpapi:")
        assert db.get_cloud_api_token() == secret

        # Default v1.1.0 settings: file-only launch & Yahoo Mail SSL preset
        assert db.get_bool_setting("prefill_default_template", True) is False
        assert db.get_setting("email_preset") == "yahoo"
        assert db.get_setting("email_smtp_host") == "smtp.mail.yahoo.com"
        assert db.get_setting("email_smtp_port") == "465"
        assert db.get_setting("email_smtp_security") == "ssl"
        assert db.get_setting("email_default_body") == ""

        # Yahoo/Google 16-char app passwords strip spaces and encrypt via DPAPI
        db.set_email_password("abcd efgh ijkl mnop")
        raw_epw = db.get_setting("email_password_encrypted")
        assert raw_epw.startswith("dpapi:")
        assert "abcd" not in raw_epw
        assert db.get_email_password() == "abcdefghijklmnop"
