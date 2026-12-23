"""Unit tests covering ALL 6 rows of the PAN Auto-Selection Decision Matrix."""

from __future__ import annotations

from pathlib import Path

from docx import Document
from openpyxl import Workbook

from app.db import Database
from app.pan_scanner import ScanStatus, evaluate_attached_files, extract_pans_from_text


def _write_minimal_pdf(path: Path, text: str) -> None:
    """Write a valid single-page PDF containing uncompressed ASCII text."""
    safe_text = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({safe_text}) Tj ET".encode("latin-1")
    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /Resources << /Font << /F1 4 0 R >> >> /MediaBox [0 0 612 792] /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(stream)} >> stream\n".encode("ascii")
        + stream
        + b"\nendstream endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    path.write_bytes(bytes(out))


def test_pan_regex_and_boundaries() -> None:
    # Underscore-delimited and hyphen-delimited filenames MUST match.
    assert extract_pans_from_text("ABCPE1234F_ITR_2025") == ["ABCPE1234F"]
    assert extract_pans_from_text("26AS-aaace1234f") == ["AAACE1234F"]
    # Longer alphanumeric tokens MUST NOT match.
    assert extract_pans_from_text("XABCPE1234F ABCPE1234F9 12ABCPE1234F00") == []
    # Strict entity-type 4th char filter rejects 'Z', standard accepts it.
    assert extract_pans_from_text("ABCZE1234F", strict=True) == []
    assert extract_pans_from_text("ABCZE1234F", strict=False) == ["ABCZE1234F"]
    # Deduplicates repeated occurrences.
    assert extract_pans_from_text("ABCPE1234F and again ABCPE1234F") == ["ABCPE1234F"]


def test_decision_matrix_row1_zero_files(tmp_path: Path) -> None:
    with Database(tmp_path / "m.db") as db:
        res = evaluate_attached_files([], db.find_client_by_pan)
        assert res.status == ScanStatus.NO_FILES
        assert res.auto_select is False
        assert res.auto_send is False


def test_decision_matrix_row2_multiple_files_same_pan(tmp_path: Path) -> None:
    with Database(tmp_path / "m.db") as db:
        db.add_client(name="Alpha Co", pan="AAACA1234F", mobile="9876543210")
        f1 = tmp_path / "AAACA1234F_ITR.txt"
        f2 = tmp_path / "AAACA1234F_26AS.txt"
        f1.write_text("PAN AAACA1234F", encoding="utf-8")
        f2.write_text("PAN AAACA1234F", encoding="utf-8")

        res = evaluate_attached_files([f1, f2], db.find_client_by_pan)
        assert res.status == ScanStatus.MULTI_FILE
        assert res.file_count == 2
        assert res.auto_select is False
        assert res.auto_send is False


def test_decision_matrix_row3_single_file_no_pan(tmp_path: Path) -> None:
    with Database(tmp_path / "m.db") as db:
        f = tmp_path / "Balance_Sheet_2026.txt"
        f.write_text("No tax identifiers here. Invoice ID: INV1234567", encoding="utf-8")

        res = evaluate_attached_files([f], db.find_client_by_pan)
        assert res.status == ScanStatus.NO_PAN
        assert res.detected_pans == []
        assert res.auto_select is False
        assert res.auto_send is False


def test_decision_matrix_row4_single_file_multiple_pans(tmp_path: Path) -> None:
    with Database(tmp_path / "m.db") as db:
        db.add_client(name="Alpha Co", pan="AAACA1234F", mobile="9876543210")
        f = tmp_path / "TDS_Summary.txt"
        f.write_text("Deductor: AAACA1234F, Deductee: BBBPB5678G", encoding="utf-8")

        res = evaluate_attached_files([f], db.find_client_by_pan)
        assert res.status == ScanStatus.MULTI_PAN
        assert res.detected_pans == ["AAACA1234F", "BBBPB5678G"]
        assert res.auto_select is False
        assert res.auto_send is False


def test_decision_matrix_row5_single_pan_repeated_matched(tmp_path: Path) -> None:
    with Database(tmp_path / "m.db") as db:
        client = db.add_client(name="Matched Client", pan="ABCPE1234F", mobile="9876543210")
        pdf = tmp_path / "ITR_Acknowledgement.pdf"
        _write_minimal_pdf(pdf, " ".join(["PAN: ABCPE1234F"] * 10))

        res = evaluate_attached_files([pdf], db.find_client_by_pan)
        assert res.status == ScanStatus.MATCHED_SINGLE_PAN
        assert res.detected_pans == ["ABCPE1234F"]
        assert res.auto_select is True
        assert res.auto_send is False  # NEVER auto-send
        assert res.matched_client is not None
        assert res.matched_client.id == client.id


def test_decision_matrix_row6_single_pan_unmatched(tmp_path: Path) -> None:
    with Database(tmp_path / "m.db") as db:
        f = tmp_path / "AAACP9999Z_Notice.txt"
        f.write_text("Assessment notice", encoding="utf-8")

        res = evaluate_attached_files([f], db.find_client_by_pan)
        assert res.status == ScanStatus.UNMATCHED_SINGLE_PAN
        assert res.unmatched_pan == "AAACP9999Z"
        assert res.auto_select is False
        assert res.auto_send is False


def test_xlsx_and_docx_content_scanning(tmp_path: Path) -> None:
    with Database(tmp_path / "fmt.db") as db:
        c = db.add_client(name="Excel Client", pan="AAACE4321K", mobile="9876543210")

        xlsx = tmp_path / "computation.xlsx"
        wb = Workbook()
        ws = wb.active
        ws["A1"] = "PAN Number"
        ws["B1"] = "AAACE4321K"
        wb.save(str(xlsx))
        res_x = evaluate_attached_files([xlsx], db.find_client_by_pan)
        assert res_x.status == ScanStatus.MATCHED_SINGLE_PAN
        assert res_x.matched_client.id == c.id

        docx_path = tmp_path / "letter.docx"
        doc = Document()
        doc.add_paragraph("Reference PAN: AAACE4321K")
        doc.save(str(docx_path))
        res_d = evaluate_attached_files([docx_path], db.find_client_by_pan)
        assert res_d.status == ScanStatus.MATCHED_SINGLE_PAN
        assert res_d.matched_client.id == c.id

        # Content scan disabled skips file body.
        res_off = evaluate_attached_files([docx_path], db.find_client_by_pan, scan_content=False)
        assert res_off.status == ScanStatus.NO_PAN
