"""Unit tests for single-instance QLocalServer/QLocalSocket multi-file coalescing."""

from __future__ import annotations

import threading
import uuid

from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

from app.ipc import IPCServer, try_send_to_existing_instance


def test_ipc_coalesces_five_files_into_one_batch() -> None:
    app = QCoreApplication.instance() or QCoreApplication([])
    del app
    server_name = f"OfficeWATest_{uuid.uuid4().hex}"
    server = IPCServer(server_name=server_name, debounce_ms=200)
    assert server.start()

    received_batches: list[list[str]] = []
    send_results: list[bool] = []
    loop = QEventLoop()

    def _on_files(files: list[str]) -> None:
        received_batches.append(files)
        loop.quit()

    def _send_secondary_instances() -> None:
        for i in range(2, 6):
            ok = try_send_to_existing_instance(
                [rf"C:\test\file{i}.pdf"], server_name=server_name, timeout_ms=800
            )
            send_results.append(ok)
        # Duplicate path must be deduplicated.
        send_results.append(
            try_send_to_existing_instance(
                [r"C:\test\file3.pdf"], server_name=server_name, timeout_ms=800
            )
        )

    server.files_received.connect(_on_files)
    server.enqueue_local_files([r"C:\test\file1.pdf"])
    sender = threading.Thread(target=_send_secondary_instances, daemon=True)
    sender.start()

    # Safety timeout so test never hangs.
    QTimer.singleShot(2500, loop.quit)
    loop.exec()
    sender.join(timeout=1.0)
    server.stop()

    assert send_results == [True, True, True, True, True]
    assert len(received_batches) == 1
    assert len(received_batches[0]) == 5
