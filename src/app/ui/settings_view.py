"""Settings dialog: window, provider, DPAPI token, PAN scanner, DB path, Explorer menu, templates, updater."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.config import (
    DEFAULT_CLOUD_API_BASE_URL,
    DEFAULT_GITHUB_REPO,
    get_default_db_path,
)
from app.context_menu import (
    is_context_menu_registered,
    is_sendto_registered,
    register_context_menu,
    register_sendto_shortcut,
    remove_context_menu,
    remove_sendto_shortcut,
)
from app.db import Database, MessageTemplate
from app.updater import check_for_update, is_valid_repo_slug


class _TemplateEditorDialog(QDialog):
    def __init__(
        self,
        db: Database,
        *,
        template: MessageTemplate | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.template = template
        self.setWindowTitle("Edit Template" if template else "New Template")
        self.setMinimumWidth(380)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.title_input = QLineEdit(template.title if template else "")
        form.addRow("Title *:", self.title_input)

        self.body_input = QPlainTextEdit(template.body if template else "")
        self.body_input.setPlaceholderText(
            "Hello {name}, please find attached {file_count} file(s): {filename}. (PAN: {pan})"
        )
        self.body_input.setFixedHeight(90)
        form.addRow("Body *:", self.body_input)

        hint = QLabel("Placeholders: {name}, {pan}, {filename}, {file_count}, {date}")
        hint.setObjectName("MutedLabel")
        form.addRow("", hint)

        self.wa_name_input = QLineEdit(template.wa_approved_template_name if template else "")
        self.wa_name_input.setPlaceholderText("Optional Meta-approved template name")
        form.addRow("Cloud API Name:", self.wa_name_input)

        self.default_cb = QCheckBox("Set as default template")
        self.default_cb.setChecked(template.is_default if template else False)
        form.addRow("", self.default_cb)

        layout.addLayout(form)
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)
        save_btn = QPushButton("Save")
        save_btn.setObjectName("PrimaryButton")
        save_btn.clicked.connect(self._save)
        btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

    def _save(self) -> None:
        try:
            self.db.save_template(
                title=self.title_input.text(),
                body=self.body_input.toPlainText(),
                wa_approved_template_name=self.wa_name_input.text(),
                is_default=self.default_cb.isChecked(),
                template_id=self.template.id if self.template else None,
            )
            self.accept()
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid Template", str(exc))


class SettingsDialog(QDialog):
    """Scrollable compact Settings dialog covering all PRD configuration items."""

    def __init__(self, db: Database, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self.db_path_changed = False
        self.found_update_info = None

        self.setWindowTitle("Settings")
        self.resize(460, 720)
        self.setMinimumSize(400, 520)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(10, 10, 10, 10)
        root_layout.setSpacing(8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(2, 2, 6, 8)
        layout.setSpacing(10)

        # 1. Window & UX
        win_group = QGroupBox("Window && Behavior")
        win_form = QFormLayout(win_group)
        self.always_on_top_cb = QCheckBox("Keep window Always on Top by default")
        self.always_on_top_cb.setChecked(db.get_bool_setting("always_on_top", False))
        win_form.addRow(self.always_on_top_cb)

        self.dock_combo = QComboBox()
        self.dock_combo.addItem("Center on active monitor", "center")
        self.dock_combo.addItem("Snap to right edge", "right")
        cur_dock = db.get_setting("dock_position", "center")
        self.dock_combo.setCurrentIndex(1 if cur_dock == "right" else 0)
        win_form.addRow("Launch position:", self.dock_combo)
        layout.addWidget(win_group)

        # 2. WhatsApp Provider
        prov_group = QGroupBox("WhatsApp Sending Engine")
        prov_layout = QVBoxLayout(prov_group)
        prov_layout.setSpacing(6)

        self.mode_desktop_radio = QRadioButton(
            "Desktop / Web Assisted Queue (Zero API setup, safe)"
        )
        self.mode_cloud_radio = QRadioButton(
            "Official WhatsApp Business Cloud API (Meta Graph API)"
        )
        cur_mode = db.get_setting("provider_mode", "desktop_link")
        if cur_mode == "cloud_api":
            self.mode_cloud_radio.setChecked(True)
        else:
            self.mode_desktop_radio.setChecked(True)
        self.mode_desktop_radio.toggled.connect(self._toggle_cloud_fields)
        prov_layout.addWidget(self.mode_desktop_radio)
        prov_layout.addWidget(self.mode_cloud_radio)

        self.cloud_fields = QWidget()
        cf = QFormLayout(self.cloud_fields)
        cf.setContentsMargins(16, 4, 0, 0)
        self.phone_id_input = QLineEdit(db.get_setting("cloud_api_phone_id", ""))
        self.phone_id_input.setPlaceholderText("e.g., 123456789012345")
        cf.addRow("Phone Number ID:", self.phone_id_input)

        tok_row = QHBoxLayout()
        self.token_input = QLineEdit()
        self.token_input.setEchoMode(QLineEdit.EchoMode.Password)
        existing_token = db.get_cloud_api_token()
        if existing_token:
            self.token_input.setText(existing_token)
        self.token_input.setPlaceholderText("Permanent Meta System User Token")
        tok_row.addWidget(self.token_input, 1)
        clear_tok_btn = QPushButton("Clear")
        clear_tok_btn.clicked.connect(self.token_input.clear)
        tok_row.addWidget(clear_tok_btn)
        cf.addRow("Access Token:", tok_row)

        self.cloud_template_input = QLineEdit(
            db.get_setting("cloud_api_default_template", "")
        )
        self.cloud_template_input.setPlaceholderText("Optional approved template name")
        cf.addRow("Approved Template:", self.cloud_template_input)

        self.api_base_input = QLineEdit(
            db.get_setting("cloud_api_base_url", DEFAULT_CLOUD_API_BASE_URL)
        )
        cf.addRow("API Base URL:", self.api_base_input)

        compliance_note = QLabel(
            "ℹ Compliance: Access token is encrypted locally with Windows DPAPI. "
            "Business-initiated messages outside the 24-hour customer window require "
            "Meta-approved templates."
        )
        compliance_note.setWordWrap(True)
        compliance_note.setObjectName("MutedLabel")
        cf.addRow(compliance_note)
        prov_layout.addWidget(self.cloud_fields)
        layout.addWidget(prov_group)
        self._toggle_cloud_fields()

        # 3. PAN Scanner
        pan_group = QGroupBox("PAN Auto-Detection Scanner")
        pan_form = QFormLayout(pan_group)
        self.scan_content_cb = QCheckBox("Scan file contents (PDF, Excel, DOCX, TXT)")
        self.scan_content_cb.setChecked(db.get_bool_setting("scan_content_enabled", True))
        pan_form.addRow(self.scan_content_cb)

        self.strict_pan_cb = QCheckBox(
            "Use strict entity-type PAN filter (4th char: A,B,C,F,G,H,L,J,P,T)"
        )
        self.strict_pan_cb.setChecked(db.get_bool_setting("pan_strict_regex", True))
        pan_form.addRow(self.strict_pan_cb)

        self.max_scan_spin = QSpinBox()
        self.max_scan_spin.setRange(1, 100)
        try:
            self.max_scan_spin.setValue(int(db.get_setting("max_scan_mb", "15")))
        except ValueError:
            self.max_scan_spin.setValue(15)
        self.max_scan_spin.setSuffix(" MB")
        pan_form.addRow("Max scan file size:", self.max_scan_spin)
        layout.addWidget(pan_group)

        # 4. Database Path
        db_group = QGroupBox("Database Location")
        db_layout = QVBoxLayout(db_group)
        db_row = QHBoxLayout()
        self.db_path_input = QLineEdit(str(db.db_path))
        self.db_path_input.setReadOnly(True)
        db_row.addWidget(self.db_path_input, 1)
        browse_db_btn = QPushButton("Browse...")
        browse_db_btn.clicked.connect(self._browse_db_path)
        db_row.addWidget(browse_db_btn)
        reset_db_btn = QPushButton("Default")
        reset_db_btn.clicked.connect(self._reset_db_path)
        db_row.addWidget(reset_db_btn)
        db_layout.addLayout(db_row)

        db_note = QLabel(
            "Default local path: %APPDATA%\\OfficeWhatsAppSender\\data.db. "
            "You may point to a shared office LAN path (changes apply on next launch)."
        )
        db_note.setWordWrap(True)
        db_note.setObjectName("MutedLabel")
        db_layout.addWidget(db_note)
        layout.addWidget(db_group)

        # 5. Windows Explorer Integration
        win_int_group = QGroupBox("Windows Explorer Integration (No Admin Required)")
        int_layout = QVBoxLayout(win_int_group)
        self.ctx_status_label = QLabel("")
        self.ctx_status_label.setWordWrap(True)
        int_layout.addWidget(self.ctx_status_label)

        ctx_btn_row = QHBoxLayout()
        enable_ctx_btn = QPushButton("Enable / Repair Right-Click")
        enable_ctx_btn.clicked.connect(self._enable_context_menu)
        ctx_btn_row.addWidget(enable_ctx_btn)
        remove_ctx_btn = QPushButton("Remove Right-Click")
        remove_ctx_btn.clicked.connect(self._remove_context_menu)
        ctx_btn_row.addWidget(remove_ctx_btn)
        int_layout.addLayout(ctx_btn_row)

        sendto_btn_row = QHBoxLayout()
        enable_st_btn = QPushButton("Enable SendTo Shortcut")
        enable_st_btn.clicked.connect(self._enable_sendto)
        sendto_btn_row.addWidget(enable_st_btn)
        remove_st_btn = QPushButton("Remove SendTo")
        remove_st_btn.clicked.connect(self._remove_sendto)
        sendto_btn_row.addWidget(remove_st_btn)
        int_layout.addLayout(sendto_btn_row)

        win11_note = QLabel(
            "Windows 11 tip: Right-click menu appears under 'Show more options' (Shift+F10). "
            "SendTo works directly for multi-file selection on Windows 10 & 11."
        )
        win11_note.setWordWrap(True)
        win11_note.setObjectName("MutedLabel")
        int_layout.addWidget(win11_note)
        layout.addWidget(win_int_group)
        self._refresh_integration_status()

        # 6. Message Templates
        tpl_group = QGroupBox("Message Templates")
        tpl_layout = QVBoxLayout(tpl_group)
        self.tpl_list = QListWidget()
        self.tpl_list.setFixedHeight(96)
        tpl_layout.addWidget(self.tpl_list)
        tpl_btn_row = QHBoxLayout()
        add_tpl_btn = QPushButton("+ Add")
        add_tpl_btn.clicked.connect(self._add_template)
        tpl_btn_row.addWidget(add_tpl_btn)
        edit_tpl_btn = QPushButton("Edit")
        edit_tpl_btn.clicked.connect(self._edit_template)
        tpl_btn_row.addWidget(edit_tpl_btn)
        del_tpl_btn = QPushButton("Delete")
        del_tpl_btn.clicked.connect(self._delete_template)
        tpl_btn_row.addWidget(del_tpl_btn)
        tpl_btn_row.addStretch(1)
        tpl_layout.addLayout(tpl_btn_row)
        layout.addWidget(tpl_group)
        self._refresh_templates()

        # 7. Auto-Updater
        upd_group = QGroupBox(f"Auto-Updater (Current: v{__version__})")
        upd_form = QFormLayout(upd_group)
        self.repo_input = QLineEdit(db.get_setting("github_repo", DEFAULT_GITHUB_REPO))
        self.repo_input.setPlaceholderText("owner/office-whatsapp-sender")
        upd_form.addRow("Public GitHub Repo:", self.repo_input)

        self.auto_update_cb = QCheckBox("Check for updates on startup (no token required)")
        self.auto_update_cb.setChecked(db.get_bool_setting("auto_update_enabled", True))
        upd_form.addRow(self.auto_update_cb)

        self.silent_install_cb = QCheckBox("Auto-download && install update on exit")
        self.silent_install_cb.setChecked(
            db.get_bool_setting("auto_update_silent_install", False)
        )
        upd_form.addRow(self.silent_install_cb)

        upd_btn_row = QHBoxLayout()
        self.check_upd_btn = QPushButton("Check for Updates Now")
        self.check_upd_btn.clicked.connect(self._check_updates_now)
        upd_btn_row.addWidget(self.check_upd_btn)
        upd_btn_row.addStretch(1)
        upd_form.addRow(upd_btn_row)
        layout.addWidget(upd_group)

        layout.addStretch(1)
        scroll.setWidget(container)
        root_layout.addWidget(scroll, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        footer.addWidget(cancel_btn)
        save_btn = QPushButton("Save Settings")
        save_btn.setObjectName("PrimaryButton")
        save_btn.clicked.connect(self._save_settings)
        footer.addWidget(save_btn)
        root_layout.addLayout(footer)

    def _toggle_cloud_fields(self) -> None:
        self.cloud_fields.setEnabled(self.mode_cloud_radio.isChecked())

    def _refresh_integration_status(self) -> None:
        ctx_ok = is_context_menu_registered()
        st_ok = is_sendto_registered()
        ctx_txt = "✓ Registered" if ctx_ok else "○ Not registered"
        st_txt = "✓ Enabled" if st_ok else "○ Not enabled"
        self.ctx_status_label.setText(
            f"Right-Click Menu: <b>{ctx_txt}</b>  ·  SendTo Shortcut: <b>{st_txt}</b>"
        )

    def _enable_context_menu(self) -> None:
        ok, msg = register_context_menu()
        self._refresh_integration_status()
        if ok:
            QMessageBox.information(self, "Right-Click Menu", msg)
        else:
            QMessageBox.warning(self, "Right-Click Menu", msg)

    def _remove_context_menu(self) -> None:
        ok, msg = remove_context_menu()
        self._refresh_integration_status()
        if ok:
            QMessageBox.information(self, "Right-Click Menu", msg)
        else:
            QMessageBox.warning(self, "Right-Click Menu", msg)

    def _enable_sendto(self) -> None:
        ok, msg = register_sendto_shortcut()
        self._refresh_integration_status()
        if ok:
            QMessageBox.information(self, "SendTo Shortcut", msg)
        else:
            QMessageBox.warning(self, "SendTo Shortcut", msg)

    def _remove_sendto(self) -> None:
        ok, msg = remove_sendto_shortcut()
        self._refresh_integration_status()
        if ok:
            QMessageBox.information(self, "SendTo Shortcut", msg)
        else:
            QMessageBox.warning(self, "SendTo Shortcut", msg)

    def _browse_db_path(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Select or Create SQLite Database File",
            str(Path(self.db_path_input.text()).parent / "data.db"),
            "SQLite Database (*.db *.sqlite);;All Files (*.*)",
        )
        if path:
            self.db_path_input.setText(path)

    def _reset_db_path(self) -> None:
        self.db_path_input.setText(str(get_default_db_path()))

    def _refresh_templates(self) -> None:
        self.tpl_list.clear()
        for tpl in self.db.list_templates():
            label = f"★ {tpl.title}" if tpl.is_default else tpl.title
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, tpl)
            self.tpl_list.addItem(item)

    def _add_template(self) -> None:
        dlg = _TemplateEditorDialog(self.db, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._refresh_templates()

    def _edit_template(self) -> None:
        item = self.tpl_list.currentItem()
        if not item:
            return
        tpl: MessageTemplate = item.data(Qt.ItemDataRole.UserRole)
        dlg = _TemplateEditorDialog(self.db, template=tpl, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._refresh_templates()

    def _delete_template(self) -> None:
        item = self.tpl_list.currentItem()
        if not item:
            return
        tpl: MessageTemplate = item.data(Qt.ItemDataRole.UserRole)
        ans = QMessageBox.question(
            self,
            "Delete Template",
            f"Delete template '{tpl.title}'?",
        )
        if ans == QMessageBox.StandardButton.Yes:
            self.db.delete_template(tpl.id)
            self._refresh_templates()

    def _check_updates_now(self) -> None:
        repo = self.repo_input.text().strip()
        if not is_valid_repo_slug(repo):
            QMessageBox.information(
                self,
                "GitHub Repo Not Configured",
                "Enter your public GitHub repository slug (e.g. yourname/office-whatsapp-sender) first.",
            )
            return
        self.check_upd_btn.setEnabled(False)
        self.check_upd_btn.setText("Checking...")
        try:
            info = check_for_update(repo, __version__)
            if info is None:
                QMessageBox.information(
                    self,
                    "Up to Date",
                    f"You are already running the latest version (v{__version__}).",
                )
            else:
                self.found_update_info = info
                QMessageBox.information(
                    self,
                    "Update Available",
                    f"Version v{info.version} is available! Click Save or the update banner in the main window to install.",
                )
        except Exception as exc:
            QMessageBox.warning(self, "Update Check Failed", str(exc))
        finally:
            self.check_upd_btn.setEnabled(True)
            self.check_upd_btn.setText("Check for Updates Now")

    def _save_settings(self) -> None:
        self.db.set_bool_setting("always_on_top", self.always_on_top_cb.isChecked())
        self.db.set_setting("dock_position", self.dock_combo.currentData())
        self.db.set_setting(
            "provider_mode",
            "cloud_api" if self.mode_cloud_radio.isChecked() else "desktop_link",
        )
        self.db.set_setting("cloud_api_phone_id", self.phone_id_input.text().strip())
        try:
            self.db.set_cloud_api_token(self.token_input.text())
        except Exception as exc:
            QMessageBox.warning(self, "Token Encryption Failed", str(exc))
            return
        self.db.set_setting(
            "cloud_api_default_template",
            self.cloud_template_input.text().strip(),
        )
        self.db.set_setting(
            "cloud_api_base_url",
            self.api_base_input.text().strip() or DEFAULT_CLOUD_API_BASE_URL,
        )
        self.db.set_bool_setting("scan_content_enabled", self.scan_content_cb.isChecked())
        self.db.set_bool_setting("pan_strict_regex", self.strict_pan_cb.isChecked())
        self.db.set_setting("max_scan_mb", str(self.max_scan_spin.value()))
        self.db.set_setting("github_repo", self.repo_input.text().strip())
        self.db.set_bool_setting("auto_update_enabled", self.auto_update_cb.isChecked())
        self.db.set_bool_setting(
            "auto_update_silent_install",
            self.silent_install_cb.isChecked(),
        )

        chosen_db = self.db_path_input.text().strip()
        default_db = str(get_default_db_path())
        new_setting = "" if chosen_db == default_db else chosen_db
        old_setting = self.db.get_setting("db_path", "")
        if new_setting != old_setting:
            self.db.set_setting("db_path", new_setting)
            self.db_path_changed = True
            QMessageBox.information(
                self,
                "Database Path Updated",
                "Restart the application to open the new database file.",
            )
        self.accept()
