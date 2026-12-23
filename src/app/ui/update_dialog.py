"""Compact auto-update notification, download progress, and SHA-256 verification dialog."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.updater import (
    UpdateInfo,
    create_update_download_worker,
    launch_silent_installer,
)


def _format_bytes(num_bytes: float) -> str:
    if num_bytes < 1024:
        return f"{num_bytes:.0f} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


class UpdateDialog(QDialog):
    """Shows release notes, downloads installer, verifies SHA-256, and triggers silent upgrade."""

    def __init__(
        self,
        info: UpdateInfo,
        *,
        auto_start: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.info = info
        self._worker = None
        self.install_launched = False

        self.setWindowTitle(f"Update Available — v{info.version}")
        self.setMinimumWidth(400)
        self.resize(430, 380)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        title = QLabel(f"New version ready: v{__version__}  →  v{info.version}")
        title.setStyleSheet("font-size: 11pt; font-weight: 700; color: #0F172A;")
        layout.addWidget(title)

        sub = QLabel(
            "The installer will be verified with SHA-256 before running. "
            "Your client database and settings will be preserved."
        )
        sub.setWordWrap(True)
        sub.setObjectName("MutedLabel")
        layout.addWidget(sub)

        notes_label = QLabel("Release Notes:")
        notes_label.setObjectName("SectionLabel")
        layout.addWidget(notes_label)

        self.notes_box = QPlainTextEdit()
        self.notes_box.setReadOnly(True)
        self.notes_box.setPlainText(info.release_notes or "No release notes provided.")
        self.notes_box.setMinimumHeight(130)
        layout.addWidget(self.notes_box, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        self.status_label = QLabel(
            f"Installer: {info.installer_name}"
            + (f" ({_format_bytes(info.installer_size)})" if info.installer_size > 0 else "")
        )
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("MutedLabel")
        layout.addWidget(self.status_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.cancel_btn = QPushButton("Later")
        self.cancel_btn.clicked.connect(self._on_cancel_clicked)
        btn_row.addWidget(self.cancel_btn)

        self.action_btn = QPushButton("Download && Install")
        self.action_btn.setObjectName("PrimaryButton")
        self.action_btn.clicked.connect(self.start_download)
        btn_row.addWidget(self.action_btn)
        layout.addLayout(btn_row)

        if auto_start:
            self.start_download()

    def start_download(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            return
        self.action_btn.setEnabled(False)
        self.cancel_btn.setText("Cancel Download")
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.status_label.setText("Fetching SHA256SUMS.txt and starting download...")

        self._worker = create_update_download_worker(self.info)
        self._worker.progress.connect(self._on_progress)
        self._worker.completed.connect(self._on_completed)
        self._worker.failed.connect(self._on_failed)
        self._worker.cancelled.connect(self._on_cancelled)
        self._worker.start()

    def _on_progress(self, downloaded: int, total: int, bytes_per_sec: float) -> None:
        if total > 0:
            pct = int(min(100, (downloaded * 100) / total))
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(pct)
            self.status_label.setText(
                f"Downloading: {_format_bytes(downloaded)} / {_format_bytes(total)} "
                f"({_format_bytes(bytes_per_sec)}/s)"
            )
        else:
            self.progress_bar.setRange(0, 0)
            self.status_label.setText(
                f"Downloading: {_format_bytes(downloaded)} ({_format_bytes(bytes_per_sec)}/s)"
            )

    def _on_completed(self, verified_path: str) -> None:
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.status_label.setText("✓ SHA-256 verified! Launching installer and restarting...")
        try:
            launch_silent_installer(verified_path)
            self.install_launched = True
            self.accept()
        except Exception as exc:
            self.action_btn.setEnabled(True)
            self.cancel_btn.setText("Close")
            QMessageBox.critical(
                self,
                "Install Failed",
                f"The update was verified but could not launch the installer:\n{exc}",
            )

    def _on_failed(self, error_msg: str) -> None:
        self.progress_bar.setVisible(False)
        self.action_btn.setEnabled(True)
        self.cancel_btn.setText("Close")
        self.status_label.setText(f"✕ Update failed: {error_msg}")
        QMessageBox.warning(self, "Update Failed", error_msg)

    def _on_cancelled(self) -> None:
        self.progress_bar.setVisible(False)
        self.action_btn.setEnabled(True)
        self.cancel_btn.setText("Close")
        self.status_label.setText("Update download cancelled.")

    def _on_cancel_clicked(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(1500)
        else:
            self.reject()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(1500)
        super().closeEvent(event)
