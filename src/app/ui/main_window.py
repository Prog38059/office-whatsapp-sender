"""Main 460x780 vertical tablet-style PySide6 contact manager and WhatsApp sender."""

from __future__ import annotations

import os
import threading
from pathlib import Path

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QObject,
    QPoint,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QThread,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QIcon,
    QKeySequence,
    QPainter,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListView,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.config import (
    APP_SHORT_NAME,
    BATCH_CONFIRM_THRESHOLD,
    DEFAULT_CLOUD_API_BASE_URL,
    DEFAULT_EMAIL_SMTP_HOST,
    DEFAULT_EMAIL_SMTP_PORT,
    DEFAULT_EMAIL_SMTP_SECURITY,
    DEFAULT_MAX_SCAN_MB,
    EMAIL_MAX_ATTACHMENT_MB,
    PAN_SCAN_TIMEOUT_SEC,
    UPDATE_CHECK_DELAY_MS,
    WINDOW_DEFAULT_HEIGHT,
    WINDOW_DEFAULT_WIDTH,
    WINDOW_MIN_HEIGHT,
    WINDOW_MIN_WIDTH,
    get_resource_path,
)
from app.db import Client, Database, MessageTemplate, render_template, utc_now_iso
from app.pan_scanner import ScanResult, ScanStatus, evaluate_attached_files
from app.providers.base import STATUS_CANCELLED, SendResult, WhatsAppProvider
from app.providers.cloud_api import CloudAPIProvider
from app.providers.desktop_link import DesktopLinkProvider, copy_files_to_clipboard
from app.providers.email_smtp import EmailSMTPProvider, total_attachment_size_mb
from app.ui.client_manager import AddEditClientDialog, ClientManagerDialog
from app.ui.history_view import HistoryDialog
from app.ui.settings_view import SettingsDialog
from app.ui.update_dialog import UpdateDialog
from app.updater import (
    UpdateInfo,
    create_update_check_worker,
    create_update_download_worker,
    is_valid_repo_slug,
    launch_silent_installer,
)

AUTO_SELECTED_ROLE = Qt.ItemDataRole.UserRole + 1


# ----------------------------------------------------------------------
# Lightweight FlowLayout for wrapping file chips cleanly inside 460 px
# ----------------------------------------------------------------------


class FlowLayout(QLayout):
    def __init__(self, parent: QWidget | None = None, margin: int = 0, spacing: int = 5) -> None:
        super().__init__(parent)
        self.setContentsMargins(margin, margin, margin, margin)
        self._spacing = spacing
        self._items = []

    def __del__(self) -> None:
        while self._items:
            self.takeAt(0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0
        for item in self._items:
            sz = item.sizeHint()
            next_x = x + sz.width() + self._spacing
            if next_x - self._spacing > effective.right() + 1 and line_height > 0:
                x = effective.x()
                y = y + line_height + self._spacing
                next_x = x + sz.width() + self._spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), sz))
            x = next_x
            line_height = max(line_height, sz.height())
        return y + line_height - rect.y() + m.bottom()


# ----------------------------------------------------------------------
# Virtualized Client List Model & High-Contrast Card Delegate
# ----------------------------------------------------------------------


class ClientListModel(QAbstractListModel):
    selection_changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._clients: list[Client] = []
        self._selected_ids: set[int] = set()
        self._auto_selected_id: int | None = None

    def set_clients(self, clients: list[Client]) -> None:
        self.beginResetModel()
        self._clients = list(clients)
        self.endResetModel()

    def set_selected_ids(
        self,
        ids: set[int],
        *,
        auto_selected_id: int | None = None,
    ) -> None:
        self._selected_ids = set(ids)
        self._auto_selected_id = auto_selected_id
        if self._clients:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._clients) - 1, 0),
                [Qt.ItemDataRole.CheckStateRole, AUTO_SELECTED_ROLE],
            )
        self.selection_changed.emit()

    def selected_ids(self) -> set[int]:
        return set(self._selected_ids)

    def clear_selection(self) -> None:
        self._selected_ids.clear()
        self._auto_selected_id = None
        if self._clients:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._clients) - 1, 0),
                [Qt.ItemDataRole.CheckStateRole, AUTO_SELECTED_ROLE],
            )
        self.selection_changed.emit()

    def select_all_visible(self) -> None:
        for c in self._clients:
            self._selected_ids.add(c.id)
        if self._clients:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._clients) - 1, 0),
                [Qt.ItemDataRole.CheckStateRole],
            )
        self.selection_changed.emit()

    def toggle_row(self, row: int) -> None:
        if row < 0 or row >= len(self._clients):
            return
        cid = self._clients[row].id
        if cid in self._selected_ids:
            self._selected_ids.remove(cid)
            if self._auto_selected_id == cid:
                self._auto_selected_id = None
        else:
            self._selected_ids.add(cid)
        idx = self.index(row, 0)
        self.dataChanged.emit(
            idx, idx, [Qt.ItemDataRole.CheckStateRole, AUTO_SELECTED_ROLE]
        )
        self.selection_changed.emit()

    def row_for_client_id(self, client_id: int) -> int:
        for i, c in enumerate(self._clients):
            if c.id == client_id:
                return i
        return -1

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._clients)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._clients):
            return None
        client = self._clients[row]
        if role == Qt.ItemDataRole.UserRole:
            return client
        if role == AUTO_SELECTED_ROLE:
            return client.id == self._auto_selected_id
        if role == Qt.ItemDataRole.DisplayRole:
            return client.name
        if role == Qt.ItemDataRole.CheckStateRole:
            return (
                Qt.CheckState.Checked
                if client.id in self._selected_ids
                else Qt.CheckState.Unchecked
            )
        return None


class ClientCardDelegate(QStyledItemDelegate):
    ROW_HEIGHT = 58

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(option.rect.width(), self.ROW_HEIGHT)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        client: Client | None = index.data(Qt.ItemDataRole.UserRole)
        if client is None:
            return
        is_checked = index.data(Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
        is_auto = bool(index.data(AUTO_SELECTED_ROLE))
        is_current = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hover = bool(option.state & QStyle.StateFlag.State_MouseOver)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = option.rect

        # Row background
        if is_checked:
            bg = QColor("#ECFDF5")
        elif is_hover:
            bg = QColor("#F8FAFC")
        else:
            bg = QColor("#FFFFFF")
        painter.fillRect(rect, bg)

        # Left accent indicator for checked rows
        if is_checked:
            painter.fillRect(QRect(rect.left(), rect.top(), 4, rect.height()), QColor("#0D6E62"))

        # Subtle focus outline for keyboard navigation
        if is_current and not is_checked:
            painter.setPen(QPen(QColor("#94A3B8"), 1))
            painter.drawRect(rect.adjusted(1, 1, -2, -2))
        elif is_current and is_checked:
            painter.setPen(QPen(QColor("#0D6E62"), 1))
            painter.drawRect(rect.adjusted(1, 1, -2, -2))

        # Bottom divider
        painter.setPen(QPen(QColor("#E5E7EB"), 1))
        painter.drawLine(rect.left(), rect.bottom(), rect.right(), rect.bottom())

        # Checkbox (16x16 rounded)
        cb_size = 16
        cb_x = rect.left() + 12
        cb_y = rect.top() + (rect.height() - cb_size) // 2
        cb_rect = QRect(cb_x, cb_y, cb_size, cb_size)
        if is_checked:
            painter.setBrush(QColor("#0D6E62"))
            painter.setPen(QPen(QColor("#0A584E"), 1))
            painter.drawRoundedRect(cb_rect, 4, 4)
            painter.setPen(QPen(QColor("#FFFFFF"), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(cb_x + 4, cb_y + 8, cb_x + 7, cb_y + 11)
            painter.drawLine(cb_x + 7, cb_y + 11, cb_x + 12, cb_y + 5)
        else:
            painter.setBrush(QColor("#FFFFFF"))
            painter.setPen(QPen(QColor("#64748B"), 1.3))
            painter.drawRoundedRect(cb_rect, 4, 4)

        content_left = cb_x + cb_size + 11
        content_right = rect.right() - 10
        top_y = rect.top() + 8
        row_h = 20

        # Right-side PAN badge (+ optional AUTO tag)
        badge_x = content_right
        small_font = QFont(option.font)
        small_font.setPointSizeF(7.6)
        small_font.setBold(True)
        fm_small = QFontMetrics(small_font)

        if client.pan:
            pan_font = QFont("Consolas", 8)
            pan_font.setBold(True)
            fm_pan = QFontMetrics(pan_font)
            pan_w = fm_pan.horizontalAdvance(client.pan) + 12
            pan_rect = QRect(badge_x - pan_w, top_y + 1, pan_w, 18)
            painter.setBrush(QColor("#D1FAE5") if is_auto else QColor("#F1F5F9"))
            painter.setPen(QPen(QColor("#34D399") if is_auto else QColor("#CBD5E1"), 1))
            painter.drawRoundedRect(pan_rect, 4, 4)
            painter.setFont(pan_font)
            painter.setPen(QColor("#065F46") if is_auto else QColor("#1E293B"))
            painter.drawText(pan_rect, Qt.AlignmentFlag.AlignCenter, client.pan)
            badge_x = pan_rect.left() - 5

        if is_auto:
            auto_w = fm_small.horizontalAdvance("AUTO") + 10
            auto_rect = QRect(badge_x - auto_w, top_y + 1, auto_w, 18)
            painter.setBrush(QColor("#0D6E62"))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(auto_rect, 4, 4)
            painter.setFont(small_font)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(auto_rect, Qt.AlignmentFlag.AlignCenter, "AUTO")
            badge_x = auto_rect.left() - 6

        # Client Name (bold)
        name_font = QFont(option.font)
        name_font.setPointSizeF(9.5)
        name_font.setBold(True)
        painter.setFont(name_font)
        painter.setPen(QColor("#0F172A"))
        name_avail = max(40, badge_x - content_left - 4)
        elided_name = QFontMetrics(name_font).elidedText(
            client.name, Qt.TextElideMode.ElideRight, name_avail
        )
        painter.drawText(
            QRect(content_left, top_y, name_avail, row_h),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided_name,
        )

        # Row 2: Mobile · Email + right-aligned Group tag
        sub_y = top_y + 22
        sub_right = content_right
        if client.group_tag:
            grp_font = QFont(option.font)
            grp_font.setPointSizeF(7.4)
            grp_font.setBold(True)
            fm_grp = QFontMetrics(grp_font)
            grp_txt = fm_grp.elidedText(client.group_tag, Qt.TextElideMode.ElideRight, 76)
            grp_w = fm_grp.horizontalAdvance(grp_txt) + 10
            grp_rect = QRect(sub_right - grp_w, sub_y + 1, grp_w, 17)
            painter.setBrush(QColor("#EEF2FF"))
            painter.setPen(QPen(QColor("#C7D2FE"), 1))
            painter.drawRoundedRect(grp_rect, 4, 4)
            painter.setFont(grp_font)
            painter.setPen(QColor("#3730A3"))
            painter.drawText(grp_rect, Qt.AlignmentFlag.AlignCenter, grp_txt)
            sub_right = grp_rect.left() - 6

        sub_font = QFont(option.font)
        sub_font.setPointSizeF(8.3)
        painter.setFont(sub_font)
        painter.setPen(QColor("#475569"))
        meta = client.mobile + (f"  ·  {client.email}" if client.email else "")
        meta_avail = max(40, sub_right - content_left)
        elided_meta = QFontMetrics(sub_font).elidedText(
            meta, Qt.TextElideMode.ElideRight, meta_avail
        )
        painter.drawText(
            QRect(content_left, sub_y, meta_avail, 19),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            elided_meta,
        )

        painter.restore()


# ----------------------------------------------------------------------
# Background PAN Scan Worker (QThreadPool)
# ----------------------------------------------------------------------


class _ScanSignals(QObject):
    finished = Signal(int, object)  # token, ScanResult


class _PanScanRunnable(QRunnable):
    def __init__(
        self,
        *,
        token: int,
        files: list[str],
        db: Database,
        strict: bool,
        scan_content: bool,
        max_scan_mb: int,
        signals: _ScanSignals,
    ) -> None:
        super().__init__()
        self.token = token
        self.files = files
        self.db = db
        self.strict = strict
        self.scan_content = scan_content
        self.max_scan_mb = max_scan_mb
        self.signals = signals

    def run(self) -> None:
        result = evaluate_attached_files(
            self.files,
            pan_lookup=lambda pan: self.db.find_client_by_pan(pan),
            strict=self.strict,
            scan_content=self.scan_content,
            max_scan_mb=self.max_scan_mb,
            timeout_sec=PAN_SCAN_TIMEOUT_SEC,
        )
        self.signals.finished.emit(self.token, result)


# ----------------------------------------------------------------------
# Batch Progress Dialog (Cloud API & SMTP Email)
# ----------------------------------------------------------------------


class _BatchSendWorker(QThread):
    item_started = Signal(int, int, str)  # idx (1-based), total, client_name
    item_finished = Signal(object)  # SendResult
    all_done = Signal()

    def __init__(
        self,
        *,
        provider: WhatsAppProvider,
        clients: list[Client],
        files: list[Path],
        message_template: str,
        wa_template_name: str = "",
        subject_template: str = "",
    ) -> None:
        super().__init__()
        self.provider = provider
        self.clients = clients
        self.files = files
        self.message_template = message_template
        self.wa_template_name = wa_template_name
        self.subject_template = subject_template
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        total = len(self.clients)
        for idx, client in enumerate(self.clients, start=1):
            self.item_started.emit(idx, total, client.name)
            rendered_msg = render_template(self.message_template, client, self.files)
            if isinstance(self.provider, EmailSMTPProvider):
                rendered_subj = render_template(self.subject_template, client, self.files)
                result = self.provider.send_to_client(
                    client,
                    self.files,
                    rendered_msg,
                    subject=rendered_subj,
                    cancel_event=self.cancel_event,
                )
            else:
                result = self.provider.send_to_client(
                    client,
                    self.files,
                    rendered_msg,
                    wa_template_name=self.wa_template_name,
                    cancel_event=self.cancel_event,
                )
            self.item_finished.emit(result)
            if self.cancel_event.is_set() and result.status == STATUS_CANCELLED:
                for rem in self.clients[idx:]:
                    rem_msg = render_template(self.message_template, rem, self.files)
                    self.item_finished.emit(
                        SendResult(
                            client_id=rem.id,
                            client_name=rem.name,
                            pan=rem.pan,
                            mobile=rem.mobile,
                            status=STATUS_CANCELLED,
                            provider_mode=self.provider.mode_name,
                            message_preview=rem_msg[:500],
                            error_detail="Cancelled by user.",
                        )
                    )
                break
        self.all_done.emit()


class SendProgressDialog(QDialog):
    def __init__(
        self,
        *,
        db: Database,
        provider: WhatsAppProvider,
        clients: list[Client],
        files: list[Path],
        message_template: str,
        wa_template_name: str = "",
        subject_template: str = "",
        dialog_title: str = "Sending via WhatsApp Cloud API",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.files = files
        self._is_email = provider.mode_name == "email_smtp"
        self._email_by_id = {c.id: c.email for c in clients}
        self._sent = 0
        self._failed = 0
        self._cancelled = 0

        self.setWindowTitle(dialog_title)
        self.resize(420, 360)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)

        self.status_label = QLabel(f"Preparing {len(clients)} recipient(s)...")
        self.status_label.setStyleSheet("font-weight: 600;")
        layout.addWidget(self.status_label)

        self.progress = QProgressBar()
        self.progress.setRange(0, max(1, len(clients)))
        self.progress.setValue(0)
        layout.addWidget(self.progress)

        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        layout.addWidget(self.log_box, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.action_btn = QPushButton("Stop / Cancel")
        self.action_btn.clicked.connect(self._on_action_clicked)
        btn_row.addWidget(self.action_btn)
        layout.addLayout(btn_row)

        self._worker = _BatchSendWorker(
            provider=provider,
            clients=clients,
            files=files,
            message_template=message_template,
            wa_template_name=wa_template_name,
            subject_template=subject_template,
        )
        self._worker.item_started.connect(self._on_started)
        self._worker.item_finished.connect(self._on_finished)
        self._worker.all_done.connect(self._on_all_done)
        self._worker.start()

    def _on_started(self, idx: int, total: int, name: str) -> None:
        self.status_label.setText(f"Sending {idx} of {total}: {name}...")

    def _on_finished(self, result: SendResult) -> None:
        self.db.add_send_log(
            client_id=result.client_id,
            client_name=result.client_name,
            pan=result.pan,
            mobile=result.mobile,
            files=self.files,
            message_preview=result.message_preview,
            provider_mode=result.provider_mode,
            status=result.status,
            error_detail=result.error_detail,
        )
        self.progress.setValue(self.progress.value() + 1)
        target_addr = (
            self._email_by_id.get(result.client_id or -1, "") or result.mobile
            if self._is_email
            else result.mobile
        )
        if result.status == "SENT":
            self._sent += 1
            self.log_box.appendPlainText(f"✓ SENT — {result.client_name} ({target_addr})")
        elif result.status == "CANCELLED":
            self._cancelled += 1
            self.log_box.appendPlainText(f"⊘ CANCELLED — {result.client_name}")
        else:
            self._failed += 1
            self.log_box.appendPlainText(
                f"✕ FAILED — {result.client_name}: {result.error_detail}"
            )

    def _on_all_done(self) -> None:
        self.status_label.setText(
            f"Done: {self._sent} sent · {self._failed} failed · {self._cancelled} cancelled"
        )
        self.action_btn.setText("Close")

    def _on_action_clicked(self) -> None:
        if self._worker.isRunning():
            self._worker.cancel()
            self.action_btn.setEnabled(False)
            self.status_label.setText("Cancelling after current request...")
        else:
            self.accept()

    def closeEvent(self, event) -> None:
        if self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(2000)
        super().closeEvent(event)


# ----------------------------------------------------------------------
# Desktop / Web Assisted Queue Dialog
# ----------------------------------------------------------------------


class DesktopQueueDialog(QDialog):
    def __init__(
        self,
        *,
        db: Database,
        provider: DesktopLinkProvider,
        clients: list[Client],
        files: list[Path],
        message_template: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.provider = provider
        self.clients = clients
        self.files = files
        self.message_template = message_template
        self._index = 0
        self._opened_indices: set[int] = set()

        self.setWindowTitle("WhatsApp Desktop Assisted Queue")
        self.resize(430, 330)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(9)

        self.step_label = QLabel("")
        self.step_label.setStyleSheet("font-size: 10.5pt; font-weight: 700; color: #0F172A;")
        layout.addWidget(self.step_label)

        self.client_info_label = QLabel("")
        self.client_info_label.setWordWrap(True)
        self.client_info_label.setStyleSheet("font-weight: 600; color: #065F46;")
        layout.addWidget(self.client_info_label)

        self.clip_banner = QLabel("")
        self.clip_banner.setWordWrap(True)
        self.clip_banner.setStyleSheet(
            "background-color: #EFF6FF; border: 1px solid #93C5FD; "
            "border-radius: 6px; padding: 7px; color: #1E40AF; font-size: 8.6pt;"
        )
        layout.addWidget(self.clip_banner)

        self.msg_preview = QPlainTextEdit()
        self.msg_preview.setReadOnly(True)
        self.msg_preview.setFixedHeight(80)
        layout.addWidget(self.msg_preview)

        util_row = QHBoxLayout()
        reopen_btn = QPushButton("Open in WhatsApp Again")
        reopen_btn.clicked.connect(self._open_current)
        util_row.addWidget(reopen_btn)

        copy_btn = QPushButton("Copy Files Again")
        copy_btn.setEnabled(bool(files))
        copy_btn.clicked.connect(self._copy_files_again)
        util_row.addWidget(copy_btn)
        layout.addLayout(util_row)

        btn_row = QHBoxLayout()
        stop_btn = QPushButton("Stop Queue")
        stop_btn.clicked.connect(self._stop_queue)
        btn_row.addWidget(stop_btn)

        self.skip_btn = QPushButton("Skip")
        self.skip_btn.clicked.connect(self._skip_current)
        btn_row.addWidget(self.skip_btn)

        btn_row.addStretch(1)
        self.next_btn = QPushButton("Next →")
        self.next_btn.setObjectName("PrimaryButton")
        self.next_btn.clicked.connect(self._next_client)
        btn_row.addWidget(self.next_btn)
        layout.addLayout(btn_row)

        self._show_and_open_current()

    def _current_client(self) -> Client:
        return self.clients[self._index]

    def _show_and_open_current(self) -> None:
        total = len(self.clients)
        client = self._current_client()
        rendered = (
            render_template(self.message_template, client, self.files)
            if self.message_template.strip()
            else ""
        )
        self.step_label.setText(f"Client {self._index + 1} of {total} — Ready")
        pan_part = f" · PAN: {client.pan}" if client.pan else ""
        self.client_info_label.setText(f"{client.name} ({client.mobile}){pan_part}")
        self.msg_preview.setPlainText(rendered)
        self.msg_preview.setVisible(bool(rendered))

        is_last = self._index >= total - 1
        self.next_btn.setText("Finish ✓" if is_last else "Next →")
        self.skip_btn.setEnabled(not is_last)
        self._open_current()

    def _open_current(self) -> None:
        client = self._current_client()
        rendered = (
            render_template(self.message_template, client, self.files)
            if self.message_template.strip()
            else ""
        )
        result = self.provider.send_to_client(client, self.files, rendered)
        if self._index not in self._opened_indices:
            self.db.add_send_log(
                client_id=result.client_id,
                client_name=result.client_name,
                pan=result.pan,
                mobile=result.mobile,
                files=self.files,
                message_preview=result.message_preview,
                provider_mode=result.provider_mode,
                status=result.status,
                error_detail=result.error_detail,
            )
            self._opened_indices.add(self._index)

        if result.status == "FAILED":
            self.clip_banner.setText(f"⚠ {result.error_detail}")
        elif self.files:
            if result.error_detail:
                self.clip_banner.setText(f"⚠ {result.error_detail}")
            elif rendered:
                self.clip_banner.setText(
                    f"✓ {len(self.files)} file(s) copied to clipboard! "
                    "In WhatsApp Desktop, press Ctrl+V then Enter to send."
                )
            else:
                self.clip_banner.setText(
                    f"✓ {len(self.files)} file(s) copied to clipboard (no message — file only). "
                    "In WhatsApp Desktop, press Ctrl+V then Enter to send."
                )
        else:
            self.clip_banner.setText(
                "✓ Opened WhatsApp chat with pre-filled message. Review and press Enter to send."
            )

    def _copy_files_again(self) -> None:
        ok, msg = copy_files_to_clipboard(self.files)
        self.clip_banner.setText(("✓ " if ok else "⚠ ") + msg)

    def _next_client(self) -> None:
        if self._index < len(self.clients) - 1:
            self._index += 1
            self._show_and_open_current()
        else:
            self.accept()

    def _skip_current(self) -> None:
        if self._index < len(self.clients) - 1:
            self._index += 1
            self._show_and_open_current()
        else:
            self.accept()

    def _stop_queue(self) -> None:
        # Log any unopened remaining clients as CANCELLED.
        for idx in range(self._index + 1, len(self.clients)):
            if idx not in self._opened_indices:
                c = self.clients[idx]
                rendered = render_template(self.message_template, c, self.files)
                self.db.add_send_log(
                    client_id=c.id,
                    client_name=c.name,
                    pan=c.pan,
                    mobile=c.mobile,
                    files=self.files,
                    message_preview=rendered[:500],
                    provider_mode=self.provider.mode_name,
                    status=STATUS_CANCELLED,
                    error_detail="Queue stopped by user.",
                )
        self.reject()


# ----------------------------------------------------------------------
# Main Window (460 x 780 portrait tablet layout)
# ----------------------------------------------------------------------


class MainWindow(QMainWindow):
    def __init__(
        self,
        db: Database,
        *,
        initial_files: list[str] | None = None,
    ) -> None:
        super().__init__()
        self.db = db
        self._attached_files: list[str] = []
        self._all_clients_cache: list[Client] = []
        self._scan_token = 0
        self._active_signals: list[_ScanSignals] = []
        self._templates: list[MessageTemplate] = []
        self._pending_update: UpdateInfo | None = None
        self._staged_installer_path: str | None = None
        self._update_check_worker = None
        self._update_dl_worker = None
        self._selected_filter_only = False
        self._send_channel = self.db.get_setting("last_send_channel", "whatsapp")
        if self._send_channel not in ("whatsapp", "email"):
            self._send_channel = "whatsapp"
        self._wa_message_text = ""
        self._email_message_text = self.db.get_setting("email_default_body", "")
        self._wa_template_index = 0

        self.setWindowTitle(APP_SHORT_NAME)
        icon_path = get_resource_path("assets/app_icon.ico")
        if not icon_path.exists():
            icon_path = get_resource_path("assets/app_icon.png")
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        self.setMinimumSize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)
        self.resize(WINDOW_DEFAULT_WIDTH, WINDOW_DEFAULT_HEIGHT)
        self.setAcceptDrops(True)

        if self.db.get_bool_setting("always_on_top", False):
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        self._build_ui()
        self._position_window()
        self._load_templates()
        self._apply_channel_ui(save=False)
        self._refresh_groups()
        self._reload_clients()
        self._update_footer_summary()

        # Focus search input immediately on launch.
        QTimer.singleShot(0, self.search_input.setFocus)

        # Ctrl+F jumps to search bar from anywhere inside the window.
        find_sc = QShortcut(QKeySequence("Ctrl+F"), self)
        find_sc.activated.connect(self._focus_search)

        if initial_files:
            self.add_attached_files(initial_files, replace=True)

        # Silent startup update check after 3 seconds.
        if self.db.get_bool_setting("auto_update_enabled", True):
            QTimer.singleShot(UPDATE_CHECK_DELAY_MS, self._start_background_update_check)

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # 1. Top Bar
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(10, 8, 10, 8)
        top_layout.setSpacing(6)

        icon_label = QLabel()
        png_path = get_resource_path("assets/app_icon.png")
        if png_path.exists():
            pm = QIcon(str(png_path)).pixmap(24, 24)
            icon_label.setPixmap(pm)
        icon_label.setStyleSheet("background: transparent;")
        top_layout.addWidget(icon_label)

        title_label = QLabel(APP_SHORT_NAME)
        title_label.setObjectName("AppTitle")
        top_layout.addWidget(title_label)

        self.version_badge = QPushButton(f"v{__version__}")
        self.version_badge.setObjectName("VersionBadge")
        self.version_badge.setProperty("updateAvailable", "false")
        self.version_badge.setCursor(Qt.CursorShape.PointingHandCursor)
        self.version_badge.setToolTip("Current application version")
        self.version_badge.clicked.connect(self._on_version_badge_clicked)
        top_layout.addWidget(self.version_badge)

        top_layout.addStretch(1)

        self.pin_btn = QPushButton("📌")
        self.pin_btn.setObjectName("IconToolButton")
        self.pin_btn.setCheckable(True)
        self.pin_btn.setChecked(self.db.get_bool_setting("always_on_top", False))
        self.pin_btn.setToolTip("Toggle Always on Top")
        self.pin_btn.setFixedWidth(34)
        self.pin_btn.clicked.connect(self._toggle_always_on_top)
        top_layout.addWidget(self.pin_btn)

        self.menu_btn = QPushButton("☰")
        self.menu_btn.setObjectName("IconToolButton")
        self.menu_btn.setToolTip("Open Menu (Clients, History, Settings)")
        self.menu_btn.setFixedWidth(34)
        self._app_menu = QMenu(self)
        act_clients = QAction("Clients (Add / Import / Export)", self)
        act_clients.triggered.connect(self._open_clients_manager)
        self._app_menu.addAction(act_clients)

        act_history = QAction("Send History", self)
        act_history.triggered.connect(self._open_history)
        self._app_menu.addAction(act_history)

        self._app_menu.addSeparator()
        act_settings = QAction("Settings", self)
        act_settings.triggered.connect(self._open_settings)
        self._app_menu.addAction(act_settings)

        self.menu_btn.clicked.connect(
            lambda: self._app_menu.exec(
                self.menu_btn.mapToGlobal(QPoint(0, self.menu_btn.height()))
            )
        )
        top_layout.addWidget(self.menu_btn)
        root.addWidget(top_bar)

        # Update Banner (hidden until newer release detected)
        self.update_banner = QFrame()
        self.update_banner.setObjectName("UpdateBanner")
        self.update_banner.setVisible(False)
        ub_layout = QHBoxLayout(self.update_banner)
        ub_layout.setContentsMargins(10, 6, 10, 6)
        self.update_banner_label = QLabel("")
        self.update_banner_label.setObjectName("UpdateBannerLabel")
        ub_layout.addWidget(self.update_banner_label, 1)
        upd_now_btn = QPushButton("Update Now")
        upd_now_btn.setObjectName("UpdateNowButton")
        upd_now_btn.clicked.connect(self._open_update_dialog)
        ub_layout.addWidget(upd_now_btn)
        root.addWidget(self.update_banner)

        # Main vertical content body
        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(10, 8, 10, 8)
        body_layout.setSpacing(7)

        # 2. Attached Files Panel (always compactly reachable + expands when files attached)
        self.attached_panel = QFrame()
        self.attached_panel.setObjectName("AttachedPanel")
        att_layout = QVBoxLayout(self.attached_panel)
        att_layout.setContentsMargins(9, 7, 9, 7)
        att_layout.setSpacing(6)

        att_header = QHBoxLayout()
        self.attached_count_label = QLabel("No files attached (drop files here)")
        self.attached_count_label.setObjectName("SectionLabel")
        att_header.addWidget(self.attached_count_label, 1)

        attach_btn = QPushButton("+ Attach Files")
        attach_btn.setStyleSheet("padding: 3px 8px; font-size: 8.2pt;")
        attach_btn.clicked.connect(self._browse_attach_files)
        att_header.addWidget(attach_btn)

        self.clear_files_btn = QPushButton("Clear")
        self.clear_files_btn.setStyleSheet("padding: 3px 8px; font-size: 8.2pt;")
        self.clear_files_btn.setVisible(False)
        self.clear_files_btn.clicked.connect(self._clear_attached_files)
        att_header.addWidget(self.clear_files_btn)
        att_layout.addLayout(att_header)

        # Scrollable wrap area for file chips
        self.chips_scroll = QScrollArea()
        self.chips_scroll.setWidgetResizable(True)
        self.chips_scroll.setMaximumHeight(74)
        self.chips_scroll.setVisible(False)
        self.chips_container = QWidget()
        self.chips_container.setStyleSheet("background: transparent;")
        self.chips_flow = FlowLayout(self.chips_container, margin=0, spacing=5)
        self.chips_scroll.setWidget(self.chips_container)
        att_layout.addWidget(self.chips_scroll)

        # PAN Detection Status Banner (always icon + text)
        self.status_banner = QFrame()
        self.status_banner.setObjectName("StatusBanner")
        self.status_banner.setProperty("kind", "neutral")
        self.status_banner.setVisible(False)
        sb_layout = QHBoxLayout(self.status_banner)
        sb_layout.setContentsMargins(8, 5, 8, 5)
        sb_layout.setSpacing(6)
        self.status_banner_text = QLabel("")
        self.status_banner_text.setObjectName("StatusBannerText")
        self.status_banner_text.setProperty("kind", "neutral")
        self.status_banner_text.setWordWrap(True)
        sb_layout.addWidget(self.status_banner_text, 1)

        self.add_unmatched_pan_btn = QPushButton("+ Add")
        self.add_unmatched_pan_btn.setVisible(False)
        self.add_unmatched_pan_btn.setStyleSheet(
            "background-color: #92400E; color: #FFFFFF; border: none; "
            "border-radius: 4px; padding: 3px 8px; font-size: 8.1pt; font-weight: 700;"
        )
        self.add_unmatched_pan_btn.clicked.connect(self._quick_add_unmatched_pan)
        sb_layout.addWidget(self.add_unmatched_pan_btn)
        self._unmatched_pan_value = ""
        att_layout.addWidget(self.status_banner)

        body_layout.addWidget(self.attached_panel)

        # 3. Live Search Bar
        self.search_input = QLineEdit()
        self.search_input.setObjectName("SearchInput")
        self.search_input.setPlaceholderText("Search Name, PAN, Mobile, or Email...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._reload_clients)
        self.search_input.installEventFilter(self)
        body_layout.addWidget(self.search_input)

        # Quick filter chips row: All | Selected (N) | Group dropdown
        chip_row = QHBoxLayout()
        chip_row.setSpacing(5)
        self.chip_all = QPushButton("All")
        self.chip_all.setObjectName("FilterChip")
        self.chip_all.setCheckable(True)
        self.chip_all.setChecked(True)
        self.chip_all.clicked.connect(lambda: self._set_selected_filter(False))
        chip_row.addWidget(self.chip_all)

        self.chip_selected = QPushButton("Selected (0)")
        self.chip_selected.setObjectName("FilterChip")
        self.chip_selected.setCheckable(True)
        self.chip_selected.clicked.connect(lambda: self._set_selected_filter(True))
        chip_row.addWidget(self.chip_selected)

        chip_row.addStretch(1)
        self.group_combo = QComboBox()
        self.group_combo.setMinimumWidth(115)
        self.group_combo.setStyleSheet("padding: 3px 8px; font-size: 8.3pt;")
        self.group_combo.currentIndexChanged.connect(self._reload_clients)
        chip_row.addWidget(self.group_combo)
        body_layout.addLayout(chip_row)

        # 4. Scrollable Virtualized Client List
        self.client_model = ClientListModel(self)
        self.client_model.selection_changed.connect(self._on_client_selection_changed)

        self.client_list = QListView()
        self.client_list.setModel(self.client_model)
        self.client_list.setItemDelegate(ClientCardDelegate(self.client_list))
        self.client_list.setUniformItemSizes(True)
        self.client_list.setMouseTracking(True)
        self.client_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.client_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.client_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.client_list.clicked.connect(self._on_list_item_clicked)
        self.client_list.installEventFilter(self)
        body_layout.addWidget(self.client_list, 1)

        # List footer links
        list_footer = QHBoxLayout()
        list_footer.setContentsMargins(2, 0, 2, 0)
        self.showing_label = QLabel("0 clients")
        self.showing_label.setObjectName("MutedLabel")
        list_footer.addWidget(self.showing_label)
        list_footer.addStretch(1)

        self.select_all_btn = QPushButton("Select All Filtered")
        self.select_all_btn.setObjectName("LinkButton")
        self.select_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.select_all_btn.clicked.connect(self.client_model.select_all_visible)
        list_footer.addWidget(self.select_all_btn)

        sep = QLabel("·")
        sep.setObjectName("MutedLabel")
        list_footer.addWidget(sep)

        self.clear_sel_btn = QPushButton("Clear Selection")
        self.clear_sel_btn.setObjectName("LinkButton")
        self.clear_sel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_sel_btn.clicked.connect(self.client_model.clear_selection)
        list_footer.addWidget(self.clear_sel_btn)
        body_layout.addLayout(list_footer)

        # 5. Collapsible Message / Template Composer
        self.composer_toggle = QToolButton()
        self.composer_toggle.setObjectName("ComposerToggle")
        self.composer_toggle.setCheckable(True)
        self.composer_toggle.setChecked(False)
        self.composer_toggle.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.composer_toggle.setText("▸  Message (None — file only)")
        self.composer_toggle.toggled.connect(self._toggle_composer)
        body_layout.addWidget(self.composer_toggle)

        self.composer_panel = QFrame()
        self.composer_panel.setObjectName("SurfaceCard")
        self.composer_panel.setVisible(False)
        comp_layout = QVBoxLayout(self.composer_panel)
        comp_layout.setContentsMargins(8, 7, 8, 7)
        comp_layout.setSpacing(5)

        self.subject_row_widget = QWidget()
        self.subject_row_widget.setStyleSheet("background: transparent;")
        subj_row = QHBoxLayout(self.subject_row_widget)
        subj_row.setContentsMargins(0, 0, 0, 0)
        subj_row.addWidget(QLabel("Subject:"))
        self.email_subject_edit = QLineEdit(
            self.db.get_setting("email_default_subject", "")
        )
        self.email_subject_edit.setPlaceholderText(
            "Optional (leave blank for none; e.g. {filename})"
        )
        self.email_subject_edit.textChanged.connect(self._update_composer_toggle_label)
        subj_row.addWidget(self.email_subject_edit, 1)
        self.subject_row_widget.setVisible(False)
        comp_layout.addWidget(self.subject_row_widget)

        self.tpl_row_widget = QWidget()
        self.tpl_row_widget.setStyleSheet("background: transparent;")
        tpl_row = QHBoxLayout(self.tpl_row_widget)
        tpl_row.setContentsMargins(0, 0, 0, 0)
        tpl_row.addWidget(QLabel("Template:"))
        self.template_combo = QComboBox()
        self.template_combo.currentIndexChanged.connect(self._on_template_selected)
        tpl_row.addWidget(self.template_combo, 1)
        comp_layout.addWidget(self.tpl_row_widget)

        self.message_edit = QPlainTextEdit()
        self.message_edit.setFixedHeight(62)
        self.message_edit.setPlaceholderText(
            "Optional message (blank = file only). Placeholders: {name}, {pan}, {filename}, {file_count}, {date}"
        )
        self.message_edit.textChanged.connect(self._on_message_text_changed)
        comp_layout.addWidget(self.message_edit)

        self.preview_label = QLabel("")
        self.preview_label.setObjectName("MutedLabel")
        self.preview_label.setWordWrap(True)
        comp_layout.addWidget(self.preview_label)
        body_layout.addWidget(self.composer_panel)

        root.addWidget(body, 1)

        # 6. Sticky Action Footer
        footer = QFrame()
        footer.setObjectName("FooterBar")
        foot_layout = QVBoxLayout(footer)
        foot_layout.setContentsMargins(12, 8, 12, 10)
        foot_layout.setSpacing(6)

        channel_row = QHBoxLayout()
        channel_row.setSpacing(6)
        self.ch_whatsapp_btn = QPushButton("WhatsApp")
        self.ch_whatsapp_btn.setObjectName("ChannelTab")
        self.ch_whatsapp_btn.setProperty("channel", "whatsapp")
        self.ch_whatsapp_btn.setCheckable(True)
        self.ch_whatsapp_btn.setChecked(self._send_channel == "whatsapp")
        self.ch_whatsapp_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ch_whatsapp_btn.clicked.connect(lambda: self._switch_channel("whatsapp"))
        channel_row.addWidget(self.ch_whatsapp_btn, 1)

        self.ch_email_btn = QPushButton("✉ Email")
        self.ch_email_btn.setObjectName("ChannelTab")
        self.ch_email_btn.setProperty("channel", "email")
        self.ch_email_btn.setCheckable(True)
        self.ch_email_btn.setChecked(self._send_channel == "email")
        self.ch_email_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.ch_email_btn.clicked.connect(lambda: self._switch_channel("email"))
        channel_row.addWidget(self.ch_email_btn, 1)
        foot_layout.addLayout(channel_row)

        summary_row = QHBoxLayout()
        self.summary_label = QLabel("0 clients · 0 files selected")
        self.summary_label.setStyleSheet("font-weight: 600; font-size: 8.8pt; color: #1E293B; background: transparent;")
        summary_row.addWidget(self.summary_label, 1)

        self.provider_badge = QLabel("Desktop")
        self.provider_badge.setObjectName("ProviderBadge")
        summary_row.addWidget(self.provider_badge)
        foot_layout.addLayout(summary_row)

        self.email_warning_label = QLabel("")
        self.email_warning_label.setWordWrap(True)
        self.email_warning_label.setVisible(False)
        self.email_warning_label.setStyleSheet(
            "color: #92400E; font-size: 8.1pt; font-weight: 600; background: transparent;"
        )
        foot_layout.addWidget(self.email_warning_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.close)
        btn_row.addWidget(self.cancel_btn)

        self.send_btn = QPushButton("Send via WhatsApp")
        self.send_btn.setObjectName("PrimaryButton")
        self.send_btn.setProperty("channel", "whatsapp")
        self.send_btn.setEnabled(False)
        self.send_btn.clicked.connect(self._on_send_clicked)
        btn_row.addWidget(self.send_btn, 1)
        foot_layout.addLayout(btn_row)

        root.addWidget(footer)

    # ------------------------------------------------------------------
    # Window positioning & keyboard navigation
    # ------------------------------------------------------------------

    def _position_window(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        dock = self.db.get_setting("dock_position", "center")
        w, h = self.width(), self.height()
        if h > avail.height() - 24:
            h = max(WINDOW_MIN_HEIGHT, avail.height() - 24)
            self.resize(w, h)
        y = avail.top() + max(0, (avail.height() - h) // 2)
        if dock == "right":
            x = avail.right() - w - 12
        else:
            x = avail.left() + max(0, (avail.width() - w) // 2)
        self.move(x, y)

    def _focus_search(self) -> None:
        self.search_input.setFocus()
        self.search_input.selectAll()

    def _toggle_always_on_top(self, checked: bool) -> None:
        self.db.set_bool_setting("always_on_top", checked)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, checked)
        self.show()
        self.raise_()
        self.activateWindow()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if obj is self.search_input:
                if key == Qt.Key.Key_Escape:
                    if self.search_input.text():
                        self.search_input.clear()
                        return True
                elif key == Qt.Key.Key_Down and self.client_model.rowCount() > 0:
                    self.client_list.setFocus()
                    self.client_list.setCurrentIndex(self.client_model.index(0, 0))
                    return True
            elif obj is self.client_list:
                if key == Qt.Key.Key_Space:
                    idx = self.client_list.currentIndex()
                    if idx.isValid():
                        self.client_model.toggle_row(idx.row())
                        return True
                elif key == Qt.Key.Key_Escape and self.search_input.text():
                    self.search_input.clear()
                    self.search_input.setFocus()
                    return True
        return super().eventFilter(obj, event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).is_file():
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if url.isLocalFile() and Path(url.toLocalFile()).is_file()
        ]
        if paths:
            self.add_attached_files(paths, replace=False)
            event.acceptProposedAction()

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        self.search_input.setFocus()

    # ------------------------------------------------------------------
    # Files attachment & background PAN scanner
    # ------------------------------------------------------------------

    def _browse_attach_files(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Attach Files to Send")
        if files:
            self.add_attached_files(files, replace=False)

    def add_attached_files(self, paths: list[str], *, replace: bool = False) -> None:
        if replace:
            self._attached_files = []
        existing_keys = {os.path.normcase(os.path.abspath(p)) for p in self._attached_files}
        for raw in paths:
            if not raw:
                continue
            abs_path = os.path.abspath(raw)
            if not Path(abs_path).is_file():
                continue
            key = os.path.normcase(abs_path)
            if key not in existing_keys:
                self._attached_files.append(abs_path)
                existing_keys.add(key)

        self._rebuild_file_chips()
        self._update_footer_summary()
        self._update_message_preview()
        self._trigger_pan_scan()

    def _remove_attached_file(self, path_str: str) -> None:
        self._attached_files = [p for p in self._attached_files if p != path_str]
        self._rebuild_file_chips()
        self._update_footer_summary()
        self._update_message_preview()
        self._trigger_pan_scan()

    def _clear_attached_files(self) -> None:
        self._attached_files.clear()
        self._rebuild_file_chips()
        self._update_footer_summary()
        self._update_message_preview()
        self._trigger_pan_scan()

    def _rebuild_file_chips(self) -> None:
        while self.chips_flow.count():
            item = self.chips_flow.takeAt(0)
            w = item.widget() if item else None
            if w is not None:
                w.deleteLater()

        count = len(self._attached_files)
        if count == 0:
            self.attached_count_label.setText("No files attached (drop files here)")
            self.clear_files_btn.setVisible(False)
            self.chips_scroll.setVisible(False)
            self.status_banner.setVisible(False)
            self.add_unmatched_pan_btn.setVisible(False)
            return

        label_noun = "file" if count == 1 else "files"
        self.attached_count_label.setText(f"Attached ({count} {label_noun})")
        self.clear_files_btn.setVisible(True)
        self.chips_scroll.setVisible(True)

        for file_path in self._attached_files:
            chip = QFrame()
            chip.setObjectName("FileChip")
            chip_layout = QHBoxLayout(chip)
            chip_layout.setContentsMargins(8, 2, 4, 2)
            chip_layout.setSpacing(3)

            name = Path(file_path).name
            display_name = name if len(name) <= 28 else f"{name[:16]}…{name[-10:]}"
            lbl = QLabel(display_name)
            lbl.setObjectName("FileChipLabel")
            lbl.setToolTip(file_path)
            chip_layout.addWidget(lbl)

            rm_btn = QPushButton("×")
            rm_btn.setObjectName("FileChipClose")
            rm_btn.setToolTip(f"Remove {name}")
            rm_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            rm_btn.clicked.connect(lambda _checked=False, p=file_path: self._remove_attached_file(p))
            chip_layout.addWidget(rm_btn)

            self.chips_flow.addWidget(chip)

        self.chips_container.adjustSize()

    def _set_status_banner(
        self,
        kind: str,
        text: str,
        *,
        tooltip: str = "",
        show_add_pan: str = "",
    ) -> None:
        self.status_banner.setProperty("kind", kind)
        self.status_banner_text.setProperty("kind", kind)
        self.status_banner_text.setText(text)
        self.status_banner_text.setToolTip(tooltip)
        self.status_banner.style().unpolish(self.status_banner)
        self.status_banner.style().polish(self.status_banner)
        self.status_banner_text.style().unpolish(self.status_banner_text)
        self.status_banner_text.style().polish(self.status_banner_text)
        self._unmatched_pan_value = show_add_pan
        self.add_unmatched_pan_btn.setVisible(bool(show_add_pan))
        self.status_banner.setVisible(bool(text))

    def _trigger_pan_scan(self) -> None:
        self._scan_token += 1
        token = self._scan_token

        if not self._attached_files:
            self.status_banner.setVisible(False)
            self.add_unmatched_pan_btn.setVisible(False)
            return

        if len(self._attached_files) >= 2:
            # Immediate short-circuit: never keep a stale auto-selection for multiple files.
            if self.client_model._auto_selected_id is not None:
                self.client_model.clear_selection()
            self._set_status_banner(
                "info",
                f"ℹ {len(self._attached_files)} files attached — manual client selection required",
            )
            return

        self._set_status_banner("neutral", "⟳ Scanning file for PAN...")
        signals = _ScanSignals(self)
        signals.finished.connect(self._on_pan_scan_finished)
        self._active_signals.append(signals)

        try:
            max_mb = int(self.db.get_setting("max_scan_mb", str(DEFAULT_MAX_SCAN_MB)))
        except ValueError:
            max_mb = DEFAULT_MAX_SCAN_MB

        runnable = _PanScanRunnable(
            token=token,
            files=list(self._attached_files),
            db=self.db,
            strict=self.db.get_bool_setting("pan_strict_regex", True),
            scan_content=self.db.get_bool_setting("scan_content_enabled", True),
            max_scan_mb=max_mb,
            signals=signals,
        )
        QThreadPool.globalInstance().start(runnable)

    def _on_pan_scan_finished(self, token: int, result: ScanResult) -> None:
        sender = self.sender()
        if sender in self._active_signals:
            self._active_signals.remove(sender)  # type: ignore[arg-type]
        if token != self._scan_token:
            return

        warn_tip = result.warning or ""
        if result.status == ScanStatus.MATCHED_SINGLE_PAN and result.matched_client is not None:
            client = result.matched_client
            self._set_status_banner(
                "matched",
                f"✓ Auto-selected via PAN {result.detected_pans[0]} — Review & click Send",
                tooltip=warn_tip,
            )
            # Clear filters so the auto-selected client is always visible & scrolled to top.
            if self.search_input.text() or self.group_combo.currentIndex() > 0 or self._selected_filter_only:
                self.search_input.blockSignals(True)
                self.search_input.clear()
                self.search_input.blockSignals(False)
                self.group_combo.blockSignals(True)
                self.group_combo.setCurrentIndex(0)
                self.group_combo.blockSignals(False)
                self._selected_filter_only = False
                self.chip_all.setChecked(True)
                self.chip_selected.setChecked(False)
                self._reload_clients()

            # Check ONLY the matched client (never auto-send!).
            self.client_model.set_selected_ids({client.id}, auto_selected_id=client.id)
            row = self.client_model.row_for_client_id(client.id)
            if row >= 0:
                idx = self.client_model.index(row, 0)
                self.client_list.setCurrentIndex(idx)
                self.client_list.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtTop)

        elif result.status == ScanStatus.UNMATCHED_SINGLE_PAN and result.unmatched_pan:
            self._set_status_banner(
                "warning",
                f"⚠ PAN {result.unmatched_pan} detected (not in database)",
                tooltip=warn_tip,
                show_add_pan=result.unmatched_pan,
            )
        elif result.status == ScanStatus.MULTI_PAN:
            pans_list = ", ".join(result.detected_pans[:8])
            tip = f"Detected PANs: {pans_list}" + (f"\n{warn_tip}" if warn_tip else "")
            self._set_status_banner(
                "warning",
                f"⚠ {len(result.detected_pans)} different PANs found — please select client manually",
                tooltip=tip,
            )
        elif result.status == ScanStatus.NO_PAN:
            self._set_status_banner(
                "neutral",
                "○ No PAN detected — search & select client",
                tooltip=warn_tip,
            )
        elif result.status == ScanStatus.MULTI_FILE:
            self._set_status_banner(
                "info",
                f"ℹ {result.file_count} files attached — manual client selection required",
            )

    def _quick_add_unmatched_pan(self) -> None:
        if not self._unmatched_pan_value:
            return
        dlg = AddEditClientDialog(
            self.db,
            prefill_pan=self._unmatched_pan_value,
            parent=self,
        )
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.saved_client is not None:
            saved = dlg.saved_client
            self._refresh_groups()
            self._reload_clients()
            self.client_model.set_selected_ids({saved.id}, auto_selected_id=saved.id)
            row = self.client_model.row_for_client_id(saved.id)
            if row >= 0:
                idx = self.client_model.index(row, 0)
                self.client_list.setCurrentIndex(idx)
                self.client_list.scrollTo(idx, QAbstractItemView.ScrollHint.PositionAtTop)
            self._set_status_banner(
                "matched",
                f"✓ Added & selected via PAN {saved.pan} — Review & click Send",
            )

    # ------------------------------------------------------------------
    # Clients, Filters, Templates
    # ------------------------------------------------------------------

    def _refresh_groups(self) -> None:
        current_data = self.group_combo.currentData()
        self.group_combo.blockSignals(True)
        self.group_combo.clear()
        self.group_combo.addItem("All Groups", "")
        for g in self.db.get_groups():
            self.group_combo.addItem(g, g)
        if current_data:
            idx = self.group_combo.findData(current_data)
            if idx >= 0:
                self.group_combo.setCurrentIndex(idx)
        self.group_combo.blockSignals(False)

    def _set_selected_filter(self, selected_only: bool) -> None:
        self._selected_filter_only = selected_only
        self.chip_all.setChecked(not selected_only)
        self.chip_selected.setChecked(selected_only)
        self._reload_clients()

    def _reload_clients(self) -> None:
        query = self.search_input.text().strip()
        group = self.group_combo.currentData() or ""
        clients = self.db.search_clients(query=query, group_tag=group)
        if self._selected_filter_only:
            sel = self.client_model.selected_ids()
            clients = [c for c in clients if c.id in sel]
        self._all_clients_cache = clients
        self.client_model.set_clients(clients)
        self.showing_label.setText(
            f"{len(clients)} client" + ("" if len(clients) == 1 else "s")
        )
        self.select_all_btn.setEnabled(len(clients) > 0)

    def _on_list_item_clicked(self, index: QModelIndex) -> None:
        if index.isValid():
            self.client_model.toggle_row(index.row())

    def _on_client_selection_changed(self) -> None:
        sel_count = len(self.client_model.selected_ids())
        self.chip_selected.setText(f"Selected ({sel_count})")
        self.clear_sel_btn.setEnabled(sel_count > 0)
        if self._selected_filter_only:
            self._reload_clients()
        self._update_footer_summary()
        self._update_message_preview()

    def _selected_clients(self) -> list[Client]:
        ids = self.client_model.selected_ids()
        if not ids:
            return []
        all_active = self.db.search_clients(include_archived=False)
        return [c for c in all_active if c.id in ids]

    def _switch_channel(self, channel: str) -> None:
        if channel == self._send_channel:
            self.ch_whatsapp_btn.setChecked(channel == "whatsapp")
            self.ch_email_btn.setChecked(channel == "email")
            return
        # Save current composer text for the channel we are leaving.
        if self._send_channel == "whatsapp":
            self._wa_message_text = self.message_edit.toPlainText()
            self._wa_template_index = self.template_combo.currentIndex()
        else:
            self._email_message_text = self.message_edit.toPlainText()

        self._send_channel = channel
        self._apply_channel_ui(save=True)

    def _apply_channel_ui(self, *, save: bool = False) -> None:
        is_email = self._send_channel == "email"
        if save:
            self.db.set_setting("last_send_channel", self._send_channel)

        self.ch_whatsapp_btn.setChecked(not is_email)
        self.ch_email_btn.setChecked(is_email)
        self.subject_row_widget.setVisible(is_email)
        self.tpl_row_widget.setVisible(not is_email)

        self.message_edit.blockSignals(True)
        if is_email:
            self.message_edit.setPlainText(self._email_message_text)
        else:
            self.message_edit.setPlainText(self._wa_message_text)
            self.template_combo.blockSignals(True)
            if 0 <= self._wa_template_index < self.template_combo.count():
                self.template_combo.setCurrentIndex(self._wa_template_index)
            self.template_combo.blockSignals(False)
        self.message_edit.blockSignals(False)

        self.send_btn.setText("Send via Email" if is_email else "Send via WhatsApp")
        self.send_btn.setProperty("channel", "email" if is_email else "whatsapp")
        self.send_btn.style().unpolish(self.send_btn)
        self.send_btn.style().polish(self.send_btn)

        self._refresh_provider_badge()
        self._update_composer_toggle_label()
        self._update_message_preview()
        self._update_footer_summary()

    def _update_footer_summary(self) -> None:
        c_count = len(self.client_model.selected_ids())
        f_count = len(self._attached_files)
        c_word = "client" if c_count == 1 else "clients"
        f_word = "file" if f_count == 1 else "files"
        self.summary_label.setText(f"{c_count} {c_word} · {f_count} {f_word} selected")

        if self._send_channel == "email":
            selected = self._selected_clients()
            with_email = [c for c in selected if c.email.strip()]
            missing = len(selected) - len(with_email)
            if missing > 0:
                noun = "client has" if missing == 1 else "clients have"
                self.email_warning_label.setText(
                    f"⚠ {missing} selected {noun} no email address (will be skipped)"
                )
                self.email_warning_label.setVisible(True)
            else:
                self.email_warning_label.setVisible(False)
            self.send_btn.setEnabled(len(with_email) > 0)
        else:
            self.email_warning_label.setVisible(False)
            self.send_btn.setEnabled(c_count > 0)

    def _refresh_provider_badge(self) -> None:
        if self._send_channel == "email":
            host = self.db.get_setting("email_smtp_host", DEFAULT_EMAIL_SMTP_HOST).lower()
            self.provider_badge.setText("Yahoo SMTP" if "yahoo" in host else "SMTP Email")
            mode = "email_smtp"
        else:
            mode = self.db.get_setting("provider_mode", "desktop_link")
            if mode == "cloud_api":
                self.provider_badge.setText("Cloud API")
            else:
                self.provider_badge.setText("Desktop")
        self.provider_badge.setProperty("mode", mode)
        self.provider_badge.style().unpolish(self.provider_badge)
        self.provider_badge.style().polish(self.provider_badge)

    def _update_composer_toggle_label(self) -> None:
        arrow = "▾" if self.composer_toggle.isChecked() else "▸"
        if self._send_channel == "email":
            has_subj = bool(self.email_subject_edit.text().strip())
            has_body = bool(self.message_edit.toPlainText().strip())
            if not has_subj and not has_body:
                label = f"{arrow}  Email Subject & Message (Blank — file only)"
            elif has_subj and has_body:
                label = f"{arrow}  Email Subject & Message (Added)"
            elif has_subj:
                label = f"{arrow}  Email Subject & Message (Subject only)"
            else:
                label = f"{arrow}  Email Subject & Message (Body added)"
        else:
            data = self.template_combo.currentData()
            body = self.message_edit.toPlainText().strip()
            if not body:
                label = f"{arrow}  Message (None — file only)"
            elif isinstance(data, MessageTemplate):
                label = f"{arrow}  Message (Template: {data.title})"
            else:
                label = f"{arrow}  Message (Custom)"
        self.composer_toggle.setText(label)

    def _toggle_composer(self, expanded: bool) -> None:
        self.composer_panel.setVisible(expanded)
        self._update_composer_toggle_label()
        if expanded:
            self._update_message_preview()

    def _load_templates(self) -> None:
        self._templates = self.db.list_templates()
        self.template_combo.blockSignals(True)
        self.template_combo.clear()
        self.template_combo.addItem("None (file only — no message)", None)
        self.template_combo.addItem("Custom message", "__custom__")
        for tpl in self._templates:
            label = f"★ {tpl.title}" if tpl.is_default else tpl.title
            self.template_combo.addItem(label, tpl)
        self.template_combo.blockSignals(False)

        prefill = self.db.get_bool_setting("prefill_default_template", False)
        if prefill and self._templates:
            self._wa_template_index = 2
            self._wa_message_text = self._templates[0].body
        else:
            self._wa_template_index = 0
            self._wa_message_text = ""

        if self._send_channel == "whatsapp":
            self.template_combo.blockSignals(True)
            self.template_combo.setCurrentIndex(self._wa_template_index)
            self.template_combo.blockSignals(False)
            self.message_edit.blockSignals(True)
            self.message_edit.setPlainText(self._wa_message_text)
            self.message_edit.blockSignals(False)

        self._update_composer_toggle_label()
        self._update_message_preview()

    def _on_template_selected(self, idx: int) -> None:
        data = self.template_combo.itemData(idx)
        self._wa_template_index = idx
        self.message_edit.blockSignals(True)
        if data is None:
            self.message_edit.clear()
            self._wa_message_text = ""
        elif isinstance(data, MessageTemplate):
            self.message_edit.setPlainText(data.body)
            self._wa_message_text = data.body
        # When user selects "Custom message" ("__custom__"), keep current text.
        self.message_edit.blockSignals(False)
        self._update_composer_toggle_label()
        self._update_message_preview()

    def _on_message_text_changed(self) -> None:
        text = self.message_edit.toPlainText()
        if self._send_channel == "email":
            self._email_message_text = text
        else:
            self._wa_message_text = text
            cur_data = self.template_combo.currentData()
            # Automatically switch dropdown to Custom (or None if emptied) without wiping text.
            if not text.strip():
                if cur_data is not None:
                    self.template_combo.blockSignals(True)
                    self.template_combo.setCurrentIndex(0)
                    self.template_combo.blockSignals(False)
                    self._wa_template_index = 0
            elif cur_data is None or (
                isinstance(cur_data, MessageTemplate) and text != cur_data.body
            ):
                self.template_combo.blockSignals(True)
                self.template_combo.setCurrentIndex(1)
                self.template_combo.blockSignals(False)
                self._wa_template_index = 1
        self._update_composer_toggle_label()
        self._update_message_preview()

    def _update_message_preview(self) -> None:
        body = self.message_edit.toPlainText().strip()
        if not body:
            self.preview_label.setText("")
            return
        sample_clients = self._selected_clients()
        sample = sample_clients[0] if sample_clients else Client(
            id=0,
            name="Client Name",
            pan="ABCDE1234F",
            mobile="+919876543210",
            alt_mobile="",
            email="",
            group_tag="",
            notes="",
            is_active=True,
            created_at="",
            updated_at="",
        )
        rendered = render_template(body, sample, self._attached_files)
        prefix = f"Preview ({sample.name}): " if sample_clients else "Sample preview: "
        self.preview_label.setText(prefix + rendered)

    # ------------------------------------------------------------------
    # Sending flow (explicit user click ONLY — never auto-send)
    # ------------------------------------------------------------------

    def _on_send_clicked(self) -> None:
        clients = self._selected_clients()
        if not clients:
            return

        files = [Path(p) for p in self._attached_files]
        message_template = self.message_edit.toPlainText().strip()

        if self._send_channel == "email":
            self._send_via_email(clients, files, message_template)
            return

        if not files and not message_template:
            QMessageBox.information(
                self,
                "Nothing to Send",
                "Attach at least one file or enter a message in the Message Composer.",
            )
            return

        # Safeguard confirmation before sending to >= 5 clients in one batch.
        if len(clients) >= BATCH_CONFIRM_THRESHOLD:
            ans = QMessageBox.question(
                self,
                "Confirm Bulk Send",
                f"You are about to send {len(files)} file(s) to {len(clients)} clients.\n\nProceed?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        mode = self.db.get_setting("provider_mode", "desktop_link")
        if mode == "cloud_api":
            phone_id = self.db.get_setting("cloud_api_phone_id", "").strip()
            token = self.db.get_cloud_api_token().strip()
            if not phone_id or not token:
                QMessageBox.warning(
                    self,
                    "Cloud API Not Configured",
                    "Please enter your Phone Number ID and Access Token in Settings, "
                    "or switch to Desktop Assisted mode.",
                )
                return

            selected_data = self.template_combo.currentData()
            selected_tpl = (
                selected_data if isinstance(selected_data, MessageTemplate) else None
            )
            wa_tpl = (
                selected_tpl.wa_approved_template_name
                if selected_tpl and selected_tpl.wa_approved_template_name
                else self.db.get_setting("cloud_api_default_template", "")
            )
            provider = CloudAPIProvider(
                phone_number_id=phone_id,
                access_token=token,
                base_url=self.db.get_setting(
                    "cloud_api_base_url", DEFAULT_CLOUD_API_BASE_URL
                ),
            )
            dlg = SendProgressDialog(
                db=self.db,
                provider=provider,
                clients=clients,
                files=files,
                message_template=message_template,
                wa_template_name=wa_tpl,
                dialog_title="Sending via WhatsApp Cloud API",
                parent=self,
            )
            dlg.exec()
        else:
            provider = DesktopLinkProvider()
            dlg = DesktopQueueDialog(
                db=self.db,
                provider=provider,
                clients=clients,
                files=files,
                message_template=message_template,
                parent=self,
            )
            dlg.exec()

    def _send_via_email(
        self,
        clients: list[Client],
        files: list[Path],
        message_template: str,
    ) -> None:
        subject_template = self.email_subject_edit.text().strip()
        if not files and not subject_template and not message_template:
            QMessageBox.information(
                self,
                "Nothing to Send",
                "Attach at least one file or enter an email subject/message.",
            )
            return

        with_email = [c for c in clients if c.email.strip()]
        skipped = len(clients) - len(with_email)
        if not with_email:
            QMessageBox.warning(
                self,
                "No Email Addresses",
                "None of the selected clients have an email address saved.",
            )
            return

        host = self.db.get_setting("email_smtp_host", DEFAULT_EMAIL_SMTP_HOST).strip()
        try:
            port = int(self.db.get_setting("email_smtp_port", str(DEFAULT_EMAIL_SMTP_PORT)))
        except ValueError:
            port = DEFAULT_EMAIL_SMTP_PORT
        security = self.db.get_setting("email_smtp_security", DEFAULT_EMAIL_SMTP_SECURITY)
        from_addr = self.db.get_setting("email_from_address", "").strip()
        password = self.db.get_email_password().strip()
        if not host or not from_addr or not password:
            QMessageBox.warning(
                self,
                "Email Not Configured",
                "Please configure your Yahoo Mail / SMTP email address and "
                "App Password in Settings → Email Sending (Yahoo Mail / SMTP).",
            )
            return

        total_mb = total_attachment_size_mb(files)
        if total_mb > EMAIL_MAX_ATTACHMENT_MB:
            ans = QMessageBox.question(
                self,
                "Large Attachments Warning",
                f"Total attachment size is {total_mb:.1f} MB, which exceeds the "
                f"{EMAIL_MAX_ATTACHMENT_MB} MB limit for Yahoo Mail / Gmail.\n\n"
                "Try sending anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        if len(with_email) >= BATCH_CONFIRM_THRESHOLD:
            skip_note = f" ({skipped} without email will be skipped.)" if skipped else ""
            ans = QMessageBox.question(
                self,
                "Confirm Bulk Email",
                f"You are about to email {len(files)} file(s) individually to "
                f"{len(with_email)} clients.{skip_note}\n"
                "Each client receives a separate email (addresses stay private).\n\nProceed?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return

        provider = EmailSMTPProvider(
            host=host,
            port=port,
            security=security,
            from_address=from_addr,
            password=password,
            sender_name=self.db.get_setting("email_display_name", ""),
            default_bcc=self.db.get_setting("email_default_bcc", ""),
        )
        dlg = SendProgressDialog(
            db=self.db,
            provider=provider,
            clients=with_email,
            files=files,
            message_template=message_template,
            subject_template=subject_template,
            dialog_title=f"Sending via Email ({provider.display_name})",
            parent=self,
        )
        dlg.exec()

    # ------------------------------------------------------------------
    # Menu dialogs
    # ------------------------------------------------------------------

    def _open_clients_manager(self) -> None:
        dlg = ClientManagerDialog(self.db, parent=self)
        dlg.exec()
        if dlg.modified:
            self._refresh_groups()
            self._reload_clients()
            self._on_client_selection_changed()

    def _open_history(self) -> None:
        dlg = HistoryDialog(self.db, parent=self)
        dlg.exec()

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.db, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._email_message_text = self.db.get_setting("email_default_body", "")
            self.email_subject_edit.setText(
                self.db.get_setting("email_default_subject", "")
            )
            self._refresh_provider_badge()
            self._load_templates()
            if self._send_channel == "email":
                self.message_edit.blockSignals(True)
                self.message_edit.setPlainText(self._email_message_text)
                self.message_edit.blockSignals(False)
            self._update_composer_toggle_label()
            self._update_message_preview()
            if dlg.found_update_info is not None:
                self._show_update_available(dlg.found_update_info)

    # ------------------------------------------------------------------
    # Auto-updater integration
    # ------------------------------------------------------------------

    def _start_background_update_check(self) -> None:
        repo = self.db.get_setting("github_repo", "").strip()
        if not is_valid_repo_slug(repo):
            return
        self.db.set_setting("last_update_check", utc_now_iso())
        worker = create_update_check_worker(repo, __version__)
        worker.update_found.connect(self._on_update_found)
        # Fail silently when offline or unreachable (zero popup!).
        worker.check_failed.connect(lambda _err: None)
        self._update_check_worker = worker
        worker.start()

    def _on_update_found(self, info: UpdateInfo) -> None:
        self._show_update_available(info)
        if self.db.get_bool_setting("auto_update_silent_install", False):
            # Quietly download & SHA-256 verify in background to install on exit.
            dl_worker = create_update_download_worker(info)
            dl_worker.completed.connect(self._on_silent_update_staged)
            dl_worker.failed.connect(lambda _err: None)
            self._update_dl_worker = dl_worker
            dl_worker.start()

    def _on_silent_update_staged(self, verified_path: str) -> None:
        self._staged_installer_path = verified_path
        self.update_banner_label.setText(
            f"Update v{self._pending_update.version} ready — installs automatically on exit"
            if self._pending_update
            else "Verified update ready — installs on exit"
        )

    def _show_update_available(self, info: UpdateInfo) -> None:
        self._pending_update = info
        self.version_badge.setText(f"v{__version__} ↑")
        self.version_badge.setProperty("updateAvailable", "true")
        self.version_badge.style().unpolish(self.version_badge)
        self.version_badge.style().polish(self.version_badge)
        self.version_badge.setToolTip(f"Update available: v{info.version} — click to install")
        self.update_banner_label.setText(f"Update available: v{info.version}")
        self.update_banner.setVisible(True)

    def _on_version_badge_clicked(self) -> None:
        if self._pending_update is not None:
            self._open_update_dialog()
        else:
            QMessageBox.information(
                self,
                APP_SHORT_NAME,
                f"{APP_SHORT_NAME} v{__version__}\nNo newer update detected yet.",
            )

    def _open_update_dialog(self) -> None:
        if self._pending_update is None:
            return
        if self._staged_installer_path and Path(self._staged_installer_path).exists():
            try:
                launch_silent_installer(self._staged_installer_path)
                self._staged_installer_path = None
                QApplication.quit()
                return
            except Exception as exc:
                QMessageBox.warning(self, "Install Failed", str(exc))
        dlg = UpdateDialog(self._pending_update, parent=self)
        dlg.exec()
        if dlg.install_launched:
            self._staged_installer_path = None
            QApplication.quit()

    def closeEvent(self, event) -> None:
        if self._update_dl_worker is not None and self._update_dl_worker.isRunning():
            self._update_dl_worker.cancel()
            self._update_dl_worker.wait(1000)
        if self._staged_installer_path and Path(self._staged_installer_path).exists():
            try:
                launch_silent_installer(self._staged_installer_path)
            except Exception:
                pass
        super().closeEvent(event)
