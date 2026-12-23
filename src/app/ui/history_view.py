"""Send logs audit trail viewer and export dialog."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.db import Database, SendLogEntry
from app.import_export import export_send_logs

_STATUS_BADGES: dict[str, tuple[str, str]] = {
    "SENT": ("✓ SENT", "#065F46"),
    "OPENED_DESKTOP": ("↗ OPENED", "#1E40AF"),
    "QUEUED": ("⋯ QUEUED", "#92400E"),
    "FAILED": ("✕ FAILED", "#991B1B"),
    "CANCELLED": ("⊘ CANCELLED", "#4B5563"),
}


class HistoryDialog(QDialog):
    """Compact send history viewer with search, status filter, and export."""

    def __init__(self, db: Database, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self._logs: list[SendLogEntry] = []

        self.setWindowTitle("Send History")
        self.resize(460, 680)
        self.setMinimumSize(400, 480)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        filter_row = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search client, PAN, mobile, file...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self.refresh)
        filter_row.addWidget(self.search_input, 1)

        self.status_combo = QComboBox()
        self.status_combo.addItems(
            ["ALL", "SENT", "OPENED_DESKTOP", "FAILED", "CANCELLED", "QUEUED"]
        )
        self.status_combo.currentTextChanged.connect(self.refresh)
        filter_row.addWidget(self.status_combo)
        layout.addLayout(filter_row)

        self.summary_label = QLabel("")
        self.summary_label.setObjectName("MutedLabel")
        layout.addWidget(self.summary_label)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Status", "Client / PAN", "Files", "Time (UTC)", "Mode"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.table, 1)

        self.detail_label = QLabel("Select a row to inspect message preview and error details.")
        self.detail_label.setWordWrap(True)
        self.detail_label.setStyleSheet(
            "background-color: #FFFFFF; border: 1px solid #CBD5E1; "
            "border-radius: 6px; padding: 7px; font-size: 8.3pt; color: #334155;"
        )
        layout.addWidget(self.detail_label)

        btn_row = QHBoxLayout()
        refresh_btn = QPushButton("Refresh")
        refresh_btn.clicked.connect(self.refresh)
        btn_row.addWidget(refresh_btn)

        export_btn = QPushButton("Export Logs...")
        export_btn.clicked.connect(self._export_logs)
        btn_row.addWidget(export_btn)

        btn_row.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        self.refresh()

    def refresh(self) -> None:
        query = self.search_input.text().strip()
        status = self.status_combo.currentText()
        self._logs = self.db.get_send_logs(query=query, status=status, limit=500)
        self.table.setRowCount(len(self._logs))

        for row_idx, log in enumerate(self._logs):
            badge_text, color_hex = _STATUS_BADGES.get(log.status, (log.status, "#374151"))
            st_item = QTableWidgetItem(badge_text)
            st_item.setForeground(QColor(color_hex))
            st_font = st_item.font()
            st_font.setBold(True)
            st_item.setFont(st_font)
            self.table.setItem(row_idx, 0, st_item)

            client_disp = log.client_name + (f"\n{log.pan}" if log.pan else "")
            self.table.setItem(row_idx, 1, QTableWidgetItem(client_disp))

            files_disp = f"{len(log.files)} file(s)" if log.files else "Text only"
            files_item = QTableWidgetItem(files_disp)
            files_item.setToolTip("\n".join(Path(p).name for p in log.files))
            self.table.setItem(row_idx, 2, files_item)

            ts_short = log.timestamp.replace("T", " ").replace("+00:00", "")
            self.table.setItem(row_idx, 3, QTableWidgetItem(ts_short))

            mode_labels = {
                "cloud_api": "Cloud",
                "email_smtp": "Email",
                "desktop_link": "Desktop",
            }
            mode_short = mode_labels.get(log.provider_mode, log.provider_mode or "Desktop")
            self.table.setItem(row_idx, 4, QTableWidgetItem(mode_short))

        self.table.resizeRowsToContents()
        self.summary_label.setText(f"Showing {len(self._logs)} log entry(s)")

    def _on_selection_changed(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        idx = rows[0].row()
        if idx < 0 or idx >= len(self._logs):
            return
        log = self._logs[idx]
        file_names = ", ".join(Path(p).name for p in log.files) or "None"
        parts = [
            f"<b>{log.client_name}</b> ({log.mobile}) · User: {log.windows_user}",
            f"<b>Files:</b> {file_names}",
            f"<b>Message:</b> {log.message_preview or '(empty)'}",
        ]
        if log.error_detail:
            parts.append(f"<b>Note/Error:</b> <span style='color:#991B1B;'>{log.error_detail}</span>")
        self.detail_label.setText("<br>".join(parts))

    def _export_logs(self) -> None:
        if not self._logs:
            QMessageBox.information(self, "No Logs", "There are no log entries to export.")
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Send History",
            "whatsapp_send_history.xlsx",
            "Excel Workbook (*.xlsx);;CSV File (*.csv)",
        )
        if not out_path:
            return
        try:
            saved = export_send_logs(self._logs, out_path)
            QMessageBox.information(self, "Export Complete", f"Saved send logs to:\n{saved}")
        except Exception as exc:
            QMessageBox.warning(self, "Export Failed", str(exc))
