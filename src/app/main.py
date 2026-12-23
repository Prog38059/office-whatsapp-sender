"""Application entry point, CLI parser (--send), and single-instance IPC wiring."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# Support running directly as `python src/app/main.py` in addition to `-m app.main`.
_SRC_ROOT = str(Path(__file__).resolve().parents[1])
if _SRC_ROOT not in sys.path:
    sys.path.insert(0, _SRC_ROOT)

from PySide6.QtWidgets import QApplication, QMessageBox

from app import __app_name__, __version__
from app.config import get_default_db_path
from app.db import Database
from app.ipc import acquire_single_instance
from app.ui.main_window import MainWindow
from app.ui.styles import LIGHT_STYLESHEET


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="OfficeWhatsAppSender",
        description="Compact office client contact manager and WhatsApp sender",
    )
    parser.add_argument(
        "--send",
        nargs="+",
        default=[],
        metavar="FILE",
        help="File path(s) to attach and open in the contact manager",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{__app_name__} v{__version__}",
    )
    # Also accept positional file paths (e.g., Windows SendTo passes files positionally).
    parser.add_argument("files", nargs="*", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def _collect_input_files(args: argparse.Namespace) -> list[str]:
    raw = [*args.send, *args.files]
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        cleaned = item.strip().strip('"')
        if not cleaned:
            continue
        abs_path = os.path.abspath(cleaned)
        key = os.path.normcase(abs_path)
        if key not in seen and Path(abs_path).is_file():
            seen.add(key)
            result.append(abs_path)
    return result


def _open_configured_database() -> Database:
    """Open default DB first to check whether a custom LAN DB path is configured."""
    default_path = get_default_db_path()
    default_db = Database(default_path)
    custom_path_str = default_db.get_setting("db_path", "").strip()
    if not custom_path_str:
        return default_db

    custom_path = Path(custom_path_str)
    if custom_path.resolve() == default_path.resolve():
        return default_db

    try:
        custom_db = Database(custom_path)
        default_db.close()
        return custom_db
    except Exception as exc:
        QMessageBox.warning(
            None,
            "Custom Database Unavailable",
            f"Could not open configured database:\n{custom_path}\n\n"
            f"Error: {exc}\n\nFalling back to default local database.",
        )
        return default_db


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    files = _collect_input_files(args)

    app = QApplication(sys.argv if argv is None else [sys.argv[0], *argv])
    app.setApplicationName(__app_name__)
    app.setApplicationVersion(__version__)
    app.setStyle("Fusion")
    app.setStyleSheet(LIGHT_STYLESHEET)

    # Single-instance multi-file coalescing: secondary instances forward paths & exit.
    ipc_server = acquire_single_instance(files)
    if ipc_server is None:
        return 0

    db = _open_configured_database()
    # Route initial CLI files through the IPC debounce buffer so simultaneous
    # multi-file Explorer launches never flash a single-file PAN auto-selection.
    window = MainWindow(db, initial_files=None)

    ipc_server.files_received.connect(
        lambda incoming: (window.add_attached_files(incoming, replace=False), window.bring_to_front())
    )
    ipc_server.activate_requested.connect(window.bring_to_front)

    if files:
        ipc_server.enqueue_local_files(files)

    window.show()
    try:
        return app.exec()
    finally:
        ipc_server.stop()
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
