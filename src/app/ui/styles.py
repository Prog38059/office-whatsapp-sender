"""High-contrast modern light QSS theme for Office WhatsApp Sender."""

from __future__ import annotations

LIGHT_STYLESHEET = """
QWidget {
    background-color: #F5F6F8;
    color: #111827;
    font-family: "Segoe UI", "Inter", sans-serif;
    font-size: 9.5pt;
}

QMainWindow, QDialog {
    background-color: #F5F6F8;
}

/* Header bar */
#TopBar {
    background-color: #FFFFFF;
    border-bottom: 1px solid #D0D7DE;
}

#AppTitle {
    font-size: 11.5pt;
    font-weight: 700;
    color: #0F172A;
    background: transparent;
}

#VersionBadge {
    background-color: #EEF2F6;
    color: #334155;
    border: 1px solid #CBD5E1;
    border-radius: 10px;
    padding: 2px 8px;
    font-size: 8pt;
    font-weight: 600;
}

#VersionBadge[updateAvailable="true"] {
    background-color: #DBEAFE;
    color: #1E3A8A;
    border: 1px solid #60A5FA;
}

#VersionBadge[updateAvailable="true"]:hover {
    background-color: #BFDBFE;
}

/* Update notification banner */
#UpdateBanner {
    background-color: #EFF6FF;
    border-bottom: 1px solid #93C5FD;
}

#UpdateBannerLabel {
    color: #1E3A8A;
    font-weight: 600;
    font-size: 8.8pt;
    background: transparent;
}

#UpdateNowButton {
    background-color: #1D4ED8;
    color: #FFFFFF;
    border: none;
    border-radius: 5px;
    padding: 4px 10px;
    font-size: 8.5pt;
    font-weight: 600;
}

#UpdateNowButton:hover {
    background-color: #1E40AF;
}

/* Cards & panels */
#SurfaceCard, #AttachedPanel, #FooterBar {
    background-color: #FFFFFF;
    border: 1px solid #D0D7DE;
    border-radius: 8px;
}

#FooterBar {
    border-radius: 0px;
    border-left: none;
    border-right: none;
    border-bottom: none;
    border-top: 1px solid #CBD5E1;
}

#SectionLabel {
    color: #374151;
    font-weight: 600;
    font-size: 8.8pt;
    background: transparent;
}

#MutedLabel {
    color: #4B5563;
    font-size: 8.4pt;
    background: transparent;
}

/* File chips */
#FileChip {
    background-color: #F1F5F9;
    border: 1px solid #CBD5E1;
    border-radius: 12px;
}

#FileChipLabel {
    color: #0F172A;
    font-size: 8.3pt;
    font-weight: 500;
    background: transparent;
}

#FileChipClose {
    background: transparent;
    border: none;
    color: #475569;
    font-weight: 700;
    font-size: 9pt;
    padding: 0px 4px;
    border-radius: 8px;
}

#FileChipClose:hover {
    background-color: #FEE2E2;
    color: #991B1B;
}

/* Status pills (always text + icon) */
#StatusBanner {
    border-radius: 6px;
    border: 1px solid #D1D5DB;
    background-color: #F3F4F6;
}

#StatusBanner[kind="matched"] {
    background-color: #ECFDF5;
    border: 1px solid #6EE7B7;
}

#StatusBanner[kind="info"] {
    background-color: #EFF6FF;
    border: 1px solid #93C5FD;
}

#StatusBanner[kind="warning"] {
    background-color: #FFFBEB;
    border: 1px solid #FCD34D;
}

#StatusBanner[kind="error"] {
    background-color: #FEF2F2;
    border: 1px solid #FCA5A5;
}

#StatusBanner[kind="neutral"] {
    background-color: #F3F4F6;
    border: 1px solid #CBD5E1;
}

#StatusBannerText {
    background: transparent;
    font-size: 8.5pt;
    font-weight: 600;
    color: #1F2937;
}

#StatusBannerText[kind="matched"] {
    color: #065F46;
}

#StatusBannerText[kind="info"] {
    color: #1E40AF;
}

#StatusBannerText[kind="warning"] {
    color: #92400E;
}

#StatusBannerText[kind="error"] {
    color: #991B1B;
}

/* Inputs */
QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {
    background-color: #FFFFFF;
    color: #111827;
    border: 1px solid #9CA3AF;
    border-radius: 6px;
    padding: 5px 8px;
    selection-background-color: #0D6E62;
    selection-color: #FFFFFF;
}

QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {
    border: 2px solid #0D6E62;
    padding: 4px 7px;
}

#SearchInput {
    font-size: 10pt;
    padding: 7px 10px;
    border: 1.5px solid #64748B;
    border-radius: 7px;
    background-color: #FFFFFF;
}

#SearchInput:focus {
    border: 2px solid #0D6E62;
    padding: 6px 9px;
}

QComboBox::drop-down {
    border: none;
    width: 22px;
}

/* Buttons */
QPushButton {
    background-color: #FFFFFF;
    color: #1F2937;
    border: 1px solid #9CA3AF;
    border-radius: 6px;
    padding: 5px 11px;
    font-weight: 600;
    font-size: 8.8pt;
}

QPushButton:hover {
    background-color: #F3F4F6;
    border-color: #6B7280;
}

QPushButton:pressed {
    background-color: #E5E7EB;
}

QPushButton:disabled {
    background-color: #F3F4F6;
    color: #9CA3AF;
    border-color: #D1D5DB;
}

#PrimaryButton {
    background-color: #0D6E62;
    color: #FFFFFF;
    border: 1px solid #0A584E;
    padding: 8px 16px;
    font-size: 9.5pt;
    font-weight: 700;
    border-radius: 7px;
}

#PrimaryButton:hover {
    background-color: #0A584E;
}

#PrimaryButton:pressed {
    background-color: #07443D;
}

#PrimaryButton:disabled {
    background-color: #9CA3AF;
    border-color: #9CA3AF;
    color: #F9FAFB;
}

#DangerButton {
    background-color: #FEF2F2;
    color: #991B1B;
    border: 1px solid #FCA5A5;
}

#DangerButton:hover {
    background-color: #FEE2E2;
}

#IconToolButton {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 9pt;
    font-weight: 600;
    color: #1F2937;
}

#IconToolButton:hover {
    background-color: #F1F5F9;
    border-color: #94A3B8;
}

#IconToolButton:checked {
    background-color: #ECFDF5;
    border: 1.5px solid #0D6E62;
    color: #065F46;
}

/* Filter chips */
QPushButton#FilterChip {
    background-color: #FFFFFF;
    color: #374151;
    border: 1px solid #CBD5E1;
    border-radius: 12px;
    padding: 3px 10px;
    font-size: 8.3pt;
    font-weight: 600;
}

QPushButton#FilterChip:hover {
    background-color: #F1F5F9;
}

QPushButton#FilterChip:checked {
    background-color: #0D6E62;
    color: #FFFFFF;
    border-color: #0A584E;
}

/* Link-style subtle buttons */
#LinkButton {
    background: transparent;
    border: none;
    color: #0D6E62;
    font-size: 8.4pt;
    font-weight: 600;
    padding: 2px 4px;
}

#LinkButton:hover {
    text-decoration: underline;
    color: #07443D;
}

#LinkButton:disabled {
    color: #9CA3AF;
}

/* Collapsible toggle */
QToolButton#ComposerToggle {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 5px 8px;
    color: #1F2937;
    font-weight: 600;
    font-size: 8.8pt;
    text-align: left;
}

QToolButton#ComposerToggle:hover {
    background-color: #F8FAFC;
    border-color: #94A3B8;
}

/* Provider badge */
#ProviderBadge {
    background-color: #EEF2F6;
    color: #334155;
    border: 1px solid #CBD5E1;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 7.8pt;
    font-weight: 600;
}

#ProviderBadge[mode="cloud_api"] {
    background-color: #ECFDF5;
    color: #065F46;
    border-color: #6EE7B7;
}

#ProviderBadge[mode="email_smtp"] {
    background-color: #EEF2FF;
    color: #3730A3;
    border-color: #A5B4FC;
}

/* Footer channel switcher */
QPushButton#ChannelTab {
    background-color: #F1F5F9;
    color: #334155;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 4px 10px;
    font-size: 8.6pt;
    font-weight: 600;
}

QPushButton#ChannelTab:hover {
    background-color: #E2E8F0;
}

QPushButton#ChannelTab[channel="whatsapp"]:checked {
    background-color: #ECFDF5;
    color: #065F46;
    border: 1.5px solid #0D6E62;
}

QPushButton#ChannelTab[channel="email"]:checked {
    background-color: #EEF2FF;
    color: #3730A3;
    border: 1.5px solid #4338CA;
}

#PrimaryButton[channel="email"] {
    background-color: #4338CA;
    border: 1px solid #3730A3;
}

#PrimaryButton[channel="email"]:hover {
    background-color: #3730A3;
}

#PrimaryButton[channel="email"]:pressed {
    background-color: #312E81;
}

#PrimaryButton[channel="email"]:disabled {
    background-color: #9CA3AF;
    border-color: #9CA3AF;
    color: #F9FAFB;
}

/* List / Table views */
QListView, QTableWidget, QTableView {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 7px;
    outline: none;
}

QHeaderView::section {
    background-color: #F1F5F9;
    color: #1E293B;
    border: none;
    border-bottom: 1px solid #CBD5E1;
    border-right: 1px solid #E2E8F0;
    padding: 5px 6px;
    font-weight: 700;
    font-size: 8.5pt;
}

QGroupBox {
    background-color: #FFFFFF;
    border: 1px solid #D0D7DE;
    border-radius: 8px;
    margin-top: 10px;
    padding: 12px 10px 10px 10px;
    font-weight: 700;
    color: #0F172A;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 5px;
    background-color: #F5F6F8;
    border-radius: 3px;
}

QGroupBox QWidget {
    background-color: transparent;
}

QGroupBox QLineEdit, QGroupBox QPlainTextEdit, QGroupBox QComboBox, QGroupBox QSpinBox {
    background-color: #FFFFFF;
}

QProgressBar {
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    background-color: #E2E8F0;
    text-align: center;
    font-size: 8.2pt;
    font-weight: 600;
    color: #0F172A;
    min-height: 18px;
}

QProgressBar::chunk {
    background-color: #0D6E62;
    border-radius: 5px;
}

QScrollBar:vertical {
    background: #F1F5F9;
    width: 10px;
    margin: 0px;
}

QScrollBar::handle:vertical {
    background: #94A3B8;
    min-height: 24px;
    border-radius: 4px;
    margin: 2px;
}

QScrollBar::handle:vertical:hover {
    background: #64748B;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QMenu {
    background-color: #FFFFFF;
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    padding: 4px;
}

QMenu::item {
    padding: 6px 18px;
    border-radius: 4px;
}

QMenu::item:selected {
    background-color: #ECFDF5;
    color: #065F46;
}

QTabWidget::pane {
    border: 1px solid #CBD5E1;
    border-radius: 6px;
    background-color: #FFFFFF;
}

QTabBar::tab {
    background-color: #E2E8F0;
    color: #334155;
    padding: 6px 12px;
    border-top-left-radius: 5px;
    border-top-right-radius: 5px;
    margin-right: 2px;
    font-weight: 600;
}

QTabBar::tab:selected {
    background-color: #FFFFFF;
    color: #0D6E62;
    border: 1px solid #CBD5E1;
    border-bottom: none;
}

QCheckBox, QRadioButton {
    spacing: 6px;
}

QScrollArea {
    border: none;
    background: transparent;
}
"""
