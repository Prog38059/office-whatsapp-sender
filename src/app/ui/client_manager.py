"""Client add/edit dialog, Excel/CSV import wizard, and client manager view."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.db import (
    Client,
    Database,
    DuplicateClientError,
    is_valid_email,
    is_valid_pan,
    normalize_indian_mobile,
)
from app.import_export import (
    CANONICAL_FIELDS,
    FIELD_LABELS,
    ImportPreview,
    auto_map_columns,
    commit_import,
    export_clients,
    generate_sample_template,
    preview_import,
    read_tabular_file,
    write_error_report_csv,
)


class AddEditClientDialog(QDialog):
    """Inline compact form to add or edit a client with live PAN & mobile validation."""

    def __init__(
        self,
        db: Database,
        *,
        client: Client | None = None,
        prefill_pan: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.existing = client
        self.saved_client: Client | None = None

        self.setWindowTitle("Edit Client" if client else "Add Client")
        self.setMinimumWidth(380)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        form = QFormLayout()
        form.setSpacing(8)

        self.name_input = QLineEdit(client.name if client else "")
        self.name_input.setPlaceholderText("e.g., Sharma & Associates Pvt Ltd")
        form.addRow("Name *:", self.name_input)

        pan_box = QVBoxLayout()
        pan_box.setSpacing(2)
        self.pan_input = QLineEdit((client.pan or "") if client else prefill_pan.upper())
        self.pan_input.setPlaceholderText("ABCDE1234F (optional)")
        self.pan_input.setMaxLength(10)
        self.pan_input.textChanged.connect(self._on_pan_changed)
        pan_box.addWidget(self.pan_input)
        self.pan_hint = QLabel("")
        self.pan_hint.setStyleSheet("font-size: 7.9pt; color: #4B5563;")
        pan_box.addWidget(self.pan_hint)
        form.addRow("PAN:", pan_box)

        mob_box = QVBoxLayout()
        mob_box.setSpacing(2)
        self.mobile_input = QLineEdit(client.mobile if client else "")
        self.mobile_input.setPlaceholderText("9876543210 or +91-9876543210")
        self.mobile_input.textChanged.connect(self._on_mobile_changed)
        mob_box.addWidget(self.mobile_input)
        self.mobile_hint = QLabel("")
        self.mobile_hint.setStyleSheet("font-size: 7.9pt; color: #4B5563;")
        mob_box.addWidget(self.mobile_hint)
        form.addRow("Mobile *:", mob_box)

        self.alt_mobile_input = QLineEdit(client.alt_mobile if client else "")
        self.alt_mobile_input.setPlaceholderText("Optional secondary WhatsApp number")
        form.addRow("Alt Mobile:", self.alt_mobile_input)

        self.email_input = QLineEdit(client.email if client else "")
        self.email_input.setPlaceholderText("client@example.com")
        form.addRow("Email:", self.email_input)

        self.group_combo = QComboBox()
        self.group_combo.setEditable(True)
        existing_groups = self.db.get_groups(include_archived=True)
        preset_groups = ["", "ITR", "GST", "Audit", "Company", "TDS"]
        seen: set[str] = set()
        for g in [*existing_groups, *preset_groups]:
            if g not in seen:
                self.group_combo.addItem(g)
                seen.add(g)
        self.group_combo.setCurrentText(client.group_tag if client else "")
        form.addRow("Group / Tag:", self.group_combo)

        self.notes_input = QPlainTextEdit(client.notes if client else "")
        self.notes_input.setPlaceholderText("Optional remarks...")
        self.notes_input.setFixedHeight(66)
        form.addRow("Notes:", self.notes_input)

        layout.addLayout(form)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        self.save_btn = QPushButton("Save Client")
        self.save_btn.setObjectName("PrimaryButton")
        self.save_btn.clicked.connect(self._on_save)
        btn_row.addWidget(self.save_btn)
        layout.addLayout(btn_row)

        self._on_pan_changed(self.pan_input.text())
        self._on_mobile_changed(self.mobile_input.text())
        self.name_input.setFocus()

    def _on_pan_changed(self, text: str) -> None:
        cleaned = text.strip().upper()
        if cleaned != text:
            pos = self.pan_input.cursorPosition()
            self.pan_input.blockSignals(True)
            self.pan_input.setText(cleaned)
            self.pan_input.setCursorPosition(min(pos, len(cleaned)))
            self.pan_input.blockSignals(False)
        if not cleaned:
            self.pan_hint.setText("Leave blank if client has no PAN.")
            self.pan_hint.setStyleSheet("font-size: 7.9pt; color: #4B5563;")
        elif is_valid_pan(cleaned):
            self.pan_hint.setText("✓ Valid PAN format")
            self.pan_hint.setStyleSheet("font-size: 7.9pt; color: #065F46; font-weight: 600;")
        else:
            self.pan_hint.setText("Expected 10 chars: 5 letters, 4 digits, 1 letter")
            self.pan_hint.setStyleSheet("font-size: 7.9pt; color: #92400E;")

    def _on_mobile_changed(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            self.mobile_hint.setText("Required. Normalized automatically to +91XXXXXXXXXX.")
            self.mobile_hint.setStyleSheet("font-size: 7.9pt; color: #4B5563;")
            return
        try:
            normalized = normalize_indian_mobile(cleaned)
            self.mobile_hint.setText(f"✓ Will save as {normalized}")
            self.mobile_hint.setStyleSheet("font-size: 7.9pt; color: #065F46; font-weight: 600;")
        except ValueError as exc:
            self.mobile_hint.setText(f"✕ {exc}")
            self.mobile_hint.setStyleSheet("font-size: 7.9pt; color: #991B1B;")

    def _on_save(self) -> None:
        email = self.email_input.text().strip()
        if not is_valid_email(email):
            QMessageBox.warning(self, "Invalid Email", f"Please check the email address: {email}")
            self.email_input.setFocus()
            return
        try:
            if self.existing is None:
                self.saved_client = self.db.add_client(
                    name=self.name_input.text(),
                    pan=self.pan_input.text(),
                    mobile=self.mobile_input.text(),
                    alt_mobile=self.alt_mobile_input.text(),
                    email=email,
                    group_tag=self.group_combo.currentText(),
                    notes=self.notes_input.toPlainText(),
                )
            else:
                self.saved_client = self.db.update_client(
                    self.existing.id,
                    name=self.name_input.text(),
                    pan=self.pan_input.text(),
                    mobile=self.mobile_input.text(),
                    alt_mobile=self.alt_mobile_input.text(),
                    email=email,
                    group_tag=self.group_combo.currentText(),
                    notes=self.notes_input.toPlainText(),
                )
            self.accept()
        except (ValueError, DuplicateClientError) as exc:
            QMessageBox.warning(self, "Validation Error", str(exc))


class ImportClientsDialog(QDialog):
    """Multi-step Excel/CSV import dialog with column mapping, duplicate rules, and preview."""

    def __init__(self, db: Database, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self._headers: list[str] = []
        self._rows: list[list[str]] = []
        self._preview: ImportPreview | None = None
        self._map_combos: dict[str, QComboBox] = {}
        self.committed_changes = False

        self.setWindowTitle("Import Clients (.xlsx / .csv)")
        self.resize(460, 690)
        self.setMinimumSize(420, 540)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # Step 1: file picker
        file_row = QHBoxLayout()
        self.file_path_input = QLineEdit()
        self.file_path_input.setReadOnly(True)
        self.file_path_input.setPlaceholderText("Choose an Excel (.xlsx) or CSV (.csv) file...")
        file_row.addWidget(self.file_path_input, 1)
        browse_btn = QPushButton("Browse...")
        browse_btn.clicked.connect(self._browse_file)
        file_row.addWidget(browse_btn)
        layout.addLayout(file_row)

        # Step 2: column mapping
        map_group = QGroupBox("Column Mapping")
        map_grid = QGridLayout(map_group)
        map_grid.setSpacing(6)
        for idx, field_name in enumerate(CANONICAL_FIELDS):
            label = QLabel(FIELD_LABELS[field_name])
            combo = QComboBox()
            combo.addItem("— Skip —", None)
            combo.currentIndexChanged.connect(self._rebuild_preview)
            self._map_combos[field_name] = combo
            r, c = divmod(idx, 2)
            map_grid.addWidget(label, r, c * 2)
            map_grid.addWidget(combo, r, c * 2 + 1)
        layout.addWidget(map_group)

        # Step 3: duplicate strategy
        dup_group = QGroupBox("Duplicate Handling (match by PAN, or Mobile if PAN blank)")
        dup_layout = QHBoxLayout(dup_group)
        self.skip_radio = QRadioButton("Skip existing")
        self.skip_radio.setChecked(True)
        self.skip_radio.toggled.connect(self._rebuild_preview)
        self.update_radio = QRadioButton("Update existing")
        self.update_radio.toggled.connect(self._rebuild_preview)
        dup_layout.addWidget(self.skip_radio)
        dup_layout.addWidget(self.update_radio)
        dup_layout.addStretch(1)
        layout.addWidget(dup_group)

        # Step 4: summary + preview table
        self.summary_label = QLabel("Pick a file to preview validation results.")
        self.summary_label.setWordWrap(True)
        self.summary_label.setStyleSheet(
            "background-color: #FFFFFF; border: 1px solid #CBD5E1; "
            "border-radius: 6px; padding: 6px 8px; font-weight: 600; font-size: 8.6pt;"
        )
        layout.addWidget(self.summary_label)

        self.preview_table = QTableWidget(0, 4)
        self.preview_table.setHorizontalHeaderLabels(["Row", "Status", "Name / PAN", "Details"])
        self.preview_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.preview_table.verticalHeader().setVisible(False)
        hdr = self.preview_table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.preview_table, 1)

        btn_row = QHBoxLayout()
        self.error_report_btn = QPushButton("Save Error Report (.csv)")
        self.error_report_btn.setEnabled(False)
        self.error_report_btn.clicked.connect(self._save_error_report)
        btn_row.addWidget(self.error_report_btn)

        btn_row.addStretch(1)
        cancel_btn = QPushButton("Close")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        self.commit_btn = QPushButton("Commit Import")
        self.commit_btn.setObjectName("PrimaryButton")
        self.commit_btn.setEnabled(False)
        self.commit_btn.clicked.connect(self._commit_import)
        btn_row.addWidget(self.commit_btn)
        layout.addLayout(btn_row)

    def _browse_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select Client Spreadsheet",
            "",
            "Spreadsheets (*.xlsx *.xlsm *.csv)",
        )
        if not path:
            return
        try:
            headers, rows = read_tabular_file(path)
        except Exception as exc:
            QMessageBox.warning(self, "Could Not Read File", str(exc))
            return

        if not headers:
            QMessageBox.information(self, "Empty File", "No header row found in the selected file.")
            return

        self.file_path_input.setText(path)
        self._headers = headers
        self._rows = rows

        auto_map = auto_map_columns(headers)
        for field_name, combo in self._map_combos.items():
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("— Skip —", None)
            for idx, h in enumerate(headers):
                combo.addItem(f"{h or f'Column {idx + 1}'}", idx)
            mapped_idx = auto_map.get(field_name)
            if mapped_idx is not None:
                combo.setCurrentIndex(mapped_idx + 1)
            combo.blockSignals(False)

        self._rebuild_preview()

    def _current_map(self) -> dict[str, int | None]:
        return {
            field_name: combo.currentData()
            for field_name, combo in self._map_combos.items()
        }

    def _rebuild_preview(self) -> None:
        if not self._headers:
            return
        strategy = "update" if self.update_radio.isChecked() else "skip"
        col_map = self._current_map()
        if col_map.get("name") is None or col_map.get("mobile") is None:
            self._preview = None
            self.summary_label.setText("⚠ Please map at least 'Name *' and 'Mobile *' columns.")
            self.preview_table.setRowCount(0)
            self.commit_btn.setEnabled(False)
            self.error_report_btn.setEnabled(False)
            return

        self._preview = preview_import(self.db, self._headers, self._rows, col_map, strategy)
        p = self._preview
        dup_word = "to update" if strategy == "update" else "to skip"
        self.summary_label.setText(
            f"✓ Valid New: {p.valid_new_count}  ·  "
            f"↻ Duplicate ({dup_word}): {p.duplicate_count}  ·  "
            f"✕ Invalid: {p.invalid_count}"
        )

        # Show up to 200 rows prioritizing invalid/duplicate first for easy review
        ordered = sorted(
            p.rows,
            key=lambda r: (
                0 if r.status == "invalid" else (1 if r.status != "valid_new" else 2),
                r.row_number,
            ),
        )[:200]
        self.preview_table.setRowCount(len(ordered))
        status_labels = {
            "valid_new": ("✓ New", "#065F46"),
            "duplicate_skip": ("⊘ Skip", "#4B5563"),
            "duplicate_update": ("↻ Update", "#1E40AF"),
            "invalid": ("✕ Invalid", "#991B1B"),
        }
        name_idx = col_map.get("name")
        pan_idx = col_map.get("pan")
        for r_idx, item in enumerate(ordered):
            self.preview_table.setItem(r_idx, 0, QTableWidgetItem(str(item.row_number)))
            st_txt, st_color = status_labels.get(item.status, (item.status, "#111827"))
            st_item = QTableWidgetItem(st_txt)
            st_item.setForeground(QColor(st_color))
            self.preview_table.setItem(r_idx, 1, st_item)

            nm = item.raw_values[name_idx] if name_idx is not None and name_idx < len(item.raw_values) else ""
            pn = item.raw_values[pan_idx] if pan_idx is not None and pan_idx < len(item.raw_values) else ""
            self.preview_table.setItem(r_idx, 2, QTableWidgetItem(f"{nm}\n{pn}" if pn else nm))
            self.preview_table.setItem(r_idx, 3, QTableWidgetItem(item.reason))

        self.preview_table.resizeRowsToContents()
        has_actionable = p.valid_new_count > 0 or (
            strategy == "update" and p.duplicate_count > 0
        )
        self.commit_btn.setEnabled(has_actionable)
        self.error_report_btn.setEnabled(p.invalid_count > 0)

    def _save_error_report(self) -> None:
        if self._preview is None or not self._preview.error_rows:
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Invalid Rows Report",
            "import_errors.csv",
            "CSV File (*.csv)",
        )
        if not out_path:
            return
        try:
            saved = write_error_report_csv(self._preview.headers, self._preview.error_rows, out_path)
            QMessageBox.information(self, "Error Report Saved", f"Saved error report to:\n{saved}")
        except Exception as exc:
            QMessageBox.warning(self, "Save Failed", str(exc))

    def _commit_import(self) -> None:
        if self._preview is None:
            return
        result = commit_import(self.db, self._preview)
        self.committed_changes = True
        msg = (
            f"Import complete!\n\n"
            f"• Inserted: {result.inserted}\n"
            f"• Updated: {result.updated}\n"
            f"• Skipped: {result.skipped}\n"
            f"• Invalid / Failed: {result.failed}"
        )
        if result.error_rows:
            box = QMessageBox(self)
            box.setWindowTitle("Import Summary")
            box.setIcon(QMessageBox.Icon.Information)
            box.setText(msg)
            save_btn = box.addButton("Save Error Report (.csv)", QMessageBox.ButtonRole.ActionRole)
            box.addButton(QMessageBox.StandardButton.Ok)
            box.exec()
            if box.clickedButton() == save_btn:
                out_path, _ = QFileDialog.getSaveFileName(
                    self,
                    "Save Invalid Rows Report",
                    "import_errors.csv",
                    "CSV File (*.csv)",
                )
                if out_path:
                    write_error_report_csv(self._preview.headers, result.error_rows, out_path)
        else:
            QMessageBox.information(self, "Import Summary", msg)
        self.accept()


class ClientManagerDialog(QDialog):
    """Full client management dialog: Add/Edit/Archive, Import, Export, Sample Template."""

    def __init__(self, db: Database, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self.modified = False
        self._clients: list[Client] = []

        self.setWindowTitle("Manage Clients")
        self.resize(460, 700)
        self.setMinimumSize(400, 500)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        # Toolbar row 1: add / edit / archive
        act_row = QHBoxLayout()
        add_btn = QPushButton("+ Add")
        add_btn.setObjectName("PrimaryButton")
        add_btn.setStyleSheet("padding: 5px 12px;")
        add_btn.clicked.connect(self._add_client)
        act_row.addWidget(add_btn)

        self.edit_btn = QPushButton("Edit")
        self.edit_btn.setEnabled(False)
        self.edit_btn.clicked.connect(self._edit_selected)
        act_row.addWidget(self.edit_btn)

        self.archive_btn = QPushButton("Archive")
        self.archive_btn.setEnabled(False)
        self.archive_btn.clicked.connect(self._toggle_archive_selected)
        act_row.addWidget(self.archive_btn)
        act_row.addStretch(1)
        layout.addLayout(act_row)

        # Toolbar row 2: import / export / sample template
        io_row = QHBoxLayout()
        import_btn = QPushButton("Import Excel/CSV")
        import_btn.clicked.connect(self._open_import)
        io_row.addWidget(import_btn)

        export_btn = QPushButton("Export...")
        export_btn.clicked.connect(self._export_clients)
        io_row.addWidget(export_btn)

        tpl_btn = QPushButton("Sample Template")
        tpl_btn.clicked.connect(self._save_sample_template)
        io_row.addWidget(tpl_btn)
        layout.addLayout(io_row)

        # Search + show archived
        search_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter clients by Name, PAN, Mobile, Email...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self.refresh)
        search_row.addWidget(self.search_input, 1)

        self.archived_cb = QCheckBox("Archived")
        self.archived_cb.toggled.connect(self.refresh)
        search_row.addWidget(self.archived_cb)
        layout.addLayout(search_row)

        self.count_label = QLabel("")
        self.count_label.setObjectName("MutedLabel")
        layout.addWidget(self.count_label)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Name", "PAN", "Mobile", "Group"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.doubleClicked.connect(self._edit_selected)
        layout.addWidget(self.table, 1)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        close_btn = QPushButton("Done")
        close_btn.clicked.connect(self.accept)
        close_row.addWidget(close_btn)
        layout.addLayout(close_row)

        self.refresh()

    def refresh(self) -> None:
        query = self.search_input.text().strip()
        inc_arch = self.archived_cb.isChecked()
        self._clients = self.db.search_clients(query=query, include_archived=inc_arch)
        self.table.setRowCount(len(self._clients))
        for idx, c in enumerate(self._clients):
            name_txt = c.name if c.is_active else f"{c.name} (Archived)"
            name_item = QTableWidgetItem(name_txt)
            if not c.is_active:
                name_item.setForeground(QColor("#6B7280"))
            self.table.setItem(idx, 0, name_item)
            self.table.setItem(idx, 1, QTableWidgetItem(c.pan or "—"))
            self.table.setItem(idx, 2, QTableWidgetItem(c.mobile))
            self.table.setItem(idx, 3, QTableWidgetItem(c.group_tag))
        self.count_label.setText(f"{len(self._clients)} client(s)")
        self._on_selection_changed()

    def _selected_client(self) -> Client | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        idx = rows[0].row()
        if 0 <= idx < len(self._clients):
            return self._clients[idx]
        return None

    def _on_selection_changed(self) -> None:
        c = self._selected_client()
        self.edit_btn.setEnabled(c is not None)
        self.archive_btn.setEnabled(c is not None)
        if c is not None:
            self.archive_btn.setText("Archive" if c.is_active else "Restore")

    def _add_client(self) -> None:
        dlg = AddEditClientDialog(self.db, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.modified = True
            self.refresh()

    def _edit_selected(self) -> None:
        c = self._selected_client()
        if c is None:
            return
        dlg = AddEditClientDialog(self.db, client=c, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.modified = True
            self.refresh()

    def _toggle_archive_selected(self) -> None:
        c = self._selected_client()
        if c is None:
            return
        new_active = not c.is_active
        self.db.set_client_active(c.id, new_active)
        self.modified = True
        self.refresh()

    def _open_import(self) -> None:
        dlg = ImportClientsDialog(self.db, parent=self)
        dlg.exec()
        if dlg.committed_changes:
            self.modified = True
            self.refresh()

    def _export_clients(self) -> None:
        if not self._clients:
            QMessageBox.information(self, "No Clients", "There are no clients to export.")
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Clients",
            "office_clients_export.xlsx",
            "Excel Workbook (*.xlsx);;CSV File (*.csv)",
        )
        if not out_path:
            return
        try:
            saved = export_clients(self._clients, out_path)
            QMessageBox.information(self, "Export Complete", f"Exported {len(self._clients)} clients to:\n{saved}")
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", str(exc))

    def _save_sample_template(self) -> None:
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Sample Import Template",
            "Client_Import_Template.xlsx",
            "Excel Workbook (*.xlsx)",
        )
        if not out_path:
            return
        try:
            saved = generate_sample_template(out_path)
            QMessageBox.information(self, "Template Saved", f"Created sample template:\n{saved}")
        except Exception as exc:
            QMessageBox.warning(self, "Save Failed", str(exc))
