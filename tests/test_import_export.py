"""Unit tests for Excel/CSV import-export, deduplication, and error reporting."""

from __future__ import annotations

import csv
from pathlib import Path

from openpyxl import Workbook

from app.db import Database
from app.import_export import (
    auto_map_columns,
    commit_import,
    export_clients,
    export_send_logs,
    generate_sample_template,
    preview_import,
    read_tabular_file,
    write_error_report_csv,
)


def _create_sample_import_xlsx(path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.append(["Client Name", "PAN No", "WhatsApp Number", "Email ID", "Category", "Remarks"])
    # Valid new client (numeric float mobile like Excel often writes)
    ws.append(["New Alpha LLP", "aaafa1111a", 9876543210.0, "ALPHA@TEST.COM", "GST", "Monthly"])
    # Duplicate by PAN against existing DB client
    ws.append(["Existing Updated Name", "AAACE1234F", "9111111111", "new@existing.com", "Audit", ""])
    # Intra-file duplicate PAN of row 2
    ws.append(["Alpha Dup In File", "AAAFA1111A", "9999999999", "dup@test.com", "GST", ""])
    # Valid PAN-less client
    ws.append(["No PAN Client", "", "+91-9222233333", "", "ITR", ""])
    # Invalid mobile & PAN
    ws.append(["Bad Row Client", "BADPAN", "12345", "bad-email", "ITR", ""])
    # Duplicate by mobile (existing PAN-less client)
    ws.append(["Dup Mobile Blank PAN", "", "09333344444", "dup@mob.com", "ITR", ""])
    wb.save(str(path))


def test_import_skip_and_update_strategies(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "import.xlsx"
    _create_sample_import_xlsx(xlsx_path)

    headers, rows = read_tabular_file(xlsx_path)
    col_map = auto_map_columns(headers)
    assert col_map["name"] == 0
    assert col_map["pan"] == 1
    assert col_map["mobile"] == 2
    assert col_map["email"] == 3
    assert col_map["group_tag"] == 4
    assert col_map["notes"] == 5

    # Strategy 1: SKIP existing
    with Database(tmp_path / "skip.db") as db:
        db.add_client(name="Existing Co", pan="AAACE1234F", mobile="9000000001", email="old@existing.com")
        db.add_client(name="Existing NoPAN", pan=None, mobile="9333344444")

        preview = preview_import(db, headers, rows, col_map, duplicate_strategy="skip")
        assert preview.valid_new_count == 2  # New Alpha LLP + No PAN Client
        assert preview.duplicate_count == 3  # Existing PAN + intra-file PAN + Existing Mobile
        assert preview.invalid_count == 1  # Bad Row Client

        result = commit_import(db, preview)
        assert result.inserted == 2
        assert result.updated == 0
        assert result.skipped == 3
        assert result.failed == 1
        assert db.find_client_by_pan("AAACE1234F").name == "Existing Co"
        assert db.find_client_by_pan("AAAFA1111A").mobile == "+919876543210"

        err_csv = write_error_report_csv(headers, result.error_rows, tmp_path / "errors.csv")
        assert err_csv.exists()
        with err_csv.open(encoding="utf-8-sig") as f:
            err_rows = list(csv.reader(f))
        assert len(err_rows) == 2  # Header + 1 invalid row
        assert err_rows[0][-1] == "Error Reason"

    # Strategy 2: UPDATE existing
    with Database(tmp_path / "update.db") as db:
        db.add_client(name="Existing Co", pan="AAACE1234F", mobile="9000000001", email="old@existing.com")
        db.add_client(name="Existing NoPAN", pan=None, mobile="9333344444")

        preview = preview_import(db, headers, rows, col_map, duplicate_strategy="update")
        result = commit_import(db, preview)
        assert result.inserted == 2
        assert result.updated == 2  # Existing PAN + Existing Mobile
        assert result.skipped == 1  # Intra-file dup row
        assert result.failed == 1
        updated = db.find_client_by_pan("AAACE1234F")
        assert updated.name == "Existing Updated Name"
        assert updated.email == "new@existing.com"
        assert updated.mobile == "+919111111111"


def test_export_and_sample_template_roundtrip(tmp_path: Path) -> None:
    tpl_path = generate_sample_template(tmp_path / "Client_Import_Template.xlsx")
    tpl_headers, tpl_rows = read_tabular_file(tpl_path)
    assert "Name" in tpl_headers and "PAN" in tpl_headers and "Mobile" in tpl_headers
    assert len(tpl_rows) == 2

    with Database(tmp_path / "exp.db") as db:
        c = db.add_client(name="Beta Traders", pan="AABCB9999K", mobile="9876500000", email="b@beta.in")
        db.add_send_log(
            client_id=c.id,
            client_name=c.name,
            pan=c.pan,
            mobile=c.mobile,
            files=[Path("C:/a.pdf")],
            message_preview="Hello Beta",
            provider_mode="cloud_api",
            status="SENT",
        )
        clients = db.search_clients()
        logs = db.get_send_logs()

        xlsx_out = export_clients(clients, tmp_path / "clients.xlsx")
        csv_out = export_clients(clients, tmp_path / "clients.csv")
        assert xlsx_out.exists() and csv_out.exists()

        h_x, r_x = read_tabular_file(xlsx_out)
        h_c, r_c = read_tabular_file(csv_out)
        assert h_x == h_c
        assert len(r_x) == 1 and len(r_c) == 1
        assert r_x[0][0] == "Beta Traders" and r_x[0][1] == "AABCB9999K"

        log_xlsx = export_send_logs(logs, tmp_path / "logs.xlsx")
        log_csv = export_send_logs(logs, tmp_path / "logs.csv")
        assert log_xlsx.exists() and log_csv.exists()
