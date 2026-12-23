"""Single-instance IPC multi-file coalescer using QLocalServer / QLocalSocket."""

from __future__ import annotations

import ctypes
import json
import os
import random
import sys
import time
from ctypes import wintypes

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QAbstractSocket, QLocalServer, QLocalSocket
from shiboken6 import isValid

from app.config import IPC_DEBOUNCE_MS, IPC_SERVER_NAME

_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_ERROR_PIPE_BUSY = 231


def _normalize_path_key(path_str: str) -> str:
    return os.path.normcase(os.path.abspath(path_str))


def _win32_send_to_named_pipe(
    server_name: str,
    encoded: bytes,
    timeout_ms: int,
) -> bool:
    """Synchronously write to QLocalServer's Windows named pipe.

    Avoids Qt6's overlapped QWindowsPipeWriter::waitForBytesWritten() race on Windows
    when secondary instances (or worker threads) forward paths and exit immediately.
    """
    pipe_name = (
        server_name if server_name.startswith("\\\\.\\pipe\\") else rf"\\.\pipe\{server_name}"
    )
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    k32.WaitNamedPipeW.restype = wintypes.BOOL
    k32.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD]
    k32.WriteFile.restype = wintypes.BOOL
    k32.WriteFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    k32.FlushFileBuffers.restype = wintypes.BOOL
    k32.FlushFileBuffers.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    deadline = time.monotonic() + (timeout_ms / 1000.0)
    handle = None
    while True:
        h = k32.CreateFileW(
            pipe_name, _GENERIC_WRITE, 0, None, _OPEN_EXISTING, 0, None
        )
        if h and h != _INVALID_HANDLE_VALUE:
            handle = h
            break
        err = ctypes.get_last_error()
        if err != _ERROR_PIPE_BUSY or time.monotonic() >= deadline:
            return False
        remaining = max(20, int((deadline - time.monotonic()) * 1000))
        k32.WaitNamedPipeW(pipe_name, remaining)

    try:
        offset = 0
        total = len(encoded)
        while offset < total:
            chunk = encoded[offset:]
            written = wintypes.DWORD(0)
            ok = k32.WriteFile(handle, chunk, len(chunk), ctypes.byref(written), None)
            if not ok or written.value == 0:
                return False
            offset += int(written.value)
        k32.FlushFileBuffers(handle)
        return True
    finally:
        k32.CloseHandle(handle)


def try_send_to_existing_instance(
    files: list[str],
    *,
    server_name: str = IPC_SERVER_NAME,
    timeout_ms: int = 800,
) -> bool:
    """Attempt to forward CLI file paths (or focus signal) to an existing instance.

    Returns True if delivered to a running instance, False otherwise.
    """
    payload = {
        "action": "send" if files else "focus",
        "files": [os.path.abspath(f) for f in files if f],
    }
    encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")

    if sys.platform == "win32":
        return _win32_send_to_named_pipe(server_name, encoded, timeout_ms)

    socket = QLocalSocket()
    socket.connectToServer(server_name)
    if not socket.waitForConnected(timeout_ms):
        return False
    written = socket.write(encoded)
    if written <= 0:
        socket.disconnectFromServer()
        return False
    socket.flush()
    delivered = socket.waitForBytesWritten(timeout_ms) if socket.bytesToWrite() > 0 else True
    socket.disconnectFromServer()
    if socket.state() != QLocalSocket.LocalSocketState.UnconnectedState:
        socket.waitForDisconnected(300)
    return bool(delivered)


class IPCServer(QObject):
    """Receives file paths from secondary instances and coalesces them via debounce timer."""

    files_received = Signal(list)
    activate_requested = Signal()

    def __init__(
        self,
        *,
        server_name: str = IPC_SERVER_NAME,
        debounce_ms: int = IPC_DEBOUNCE_MS,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.server_name = server_name
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._on_new_connection)
        self._buffers: dict[QLocalSocket, bytearray] = {}

        self._pending_files: list[str] = []
        self._pending_keys: set[str] = set()
        self._pending_activate = False

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.setInterval(debounce_ms)
        self._debounce_timer.timeout.connect(self._flush_pending)

    def start(self) -> bool:
        """Start listening on the local IPC socket. Removes stale sockets safely."""
        if self._server.listen(self.server_name):
            return True

        # Only clear a stale socket if nothing is actually accepting connections.
        if self._server.serverError() == QAbstractSocket.SocketError.AddressInUseError:
            probe = QLocalSocket()
            probe.connectToServer(self.server_name)
            if probe.waitForConnected(200):
                probe.disconnectFromServer()
                return False
            QLocalServer.removeServer(self.server_name)
            return self._server.listen(self.server_name)

        return False

    def stop(self) -> None:
        self._debounce_timer.stop()
        self._buffers.clear()
        if self._server.isListening():
            self._server.close()

    def enqueue_local_files(self, files: list[str]) -> None:
        """Add initial files from instance #1 into the same coalescing buffer."""
        added = False
        for path in files:
            if not path:
                continue
            abs_path = os.path.abspath(path)
            key = _normalize_path_key(abs_path)
            if key not in self._pending_keys:
                self._pending_keys.add(key)
                self._pending_files.append(abs_path)
                added = True
        if added:
            self._debounce_timer.start()

    def _on_new_connection(self) -> None:
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            if socket is None:
                continue
            self._buffers[socket] = bytearray()
            socket.readyRead.connect(self._on_ready_read)
            socket.disconnected.connect(self._on_disconnected)
            # Handle bytes that already arrived before signal hookup
            if socket.bytesAvailable() > 0:
                self._read_from_socket(socket)

    def _on_ready_read(self) -> None:
        socket = self.sender()
        if isinstance(socket, QLocalSocket) and isValid(socket):
            self._read_from_socket(socket)

    def _read_from_socket(self, socket: QLocalSocket) -> None:
        buf = self._buffers.get(socket)
        if buf is None:
            return
        buf.extend(bytes(socket.readAll()))
        while b"\n" in buf:
            idx = buf.index(b"\n")
            line = bytes(buf[:idx])
            del buf[: idx + 1]
            self._process_message(line)

    def _on_disconnected(self) -> None:
        socket = self.sender()
        if not isinstance(socket, QLocalSocket):
            return
        buf = self._buffers.pop(socket, None)
        if buf:
            self._process_message(bytes(buf))
        if isValid(socket):
            socket.deleteLater()

    def _process_message(self, raw_line: bytes) -> None:
        text = raw_line.decode("utf-8", errors="ignore").strip()
        if not text:
            return
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            return
        if not isinstance(payload, dict):
            return

        files = payload.get("files") or []
        if isinstance(files, list) and files:
            for item in files:
                if not isinstance(item, str) or not item.strip():
                    continue
                abs_path = os.path.abspath(item)
                key = _normalize_path_key(abs_path)
                if key not in self._pending_keys:
                    self._pending_keys.add(key)
                    self._pending_files.append(abs_path)
            self._pending_activate = True
            self._debounce_timer.start()
        else:
            self._pending_activate = True
            self._debounce_timer.start()

    def _flush_pending(self) -> None:
        files = list(self._pending_files)
        should_activate = self._pending_activate
        self._pending_files.clear()
        self._pending_keys.clear()
        self._pending_activate = False

        if files:
            self.files_received.emit(files)
        elif should_activate:
            self.activate_requested.emit()


def acquire_single_instance(
    files: list[str],
    *,
    server_name: str = IPC_SERVER_NAME,
    debounce_ms: int = IPC_DEBOUNCE_MS,
) -> IPCServer | None:
    """Become the primary instance or forward files to the running instance.

    Handles simultaneous Windows Explorer multi-file launches by retrying
    handoff vs bind with short jitter when racing on socket creation.
    Returns an active IPCServer if this process is the primary instance,
    or None if arguments were handed off to an existing instance.
    """
    for attempt in range(4):
        if try_send_to_existing_instance(files, server_name=server_name, timeout_ms=600):
            return None

        server = IPCServer(server_name=server_name, debounce_ms=debounce_ms)
        if server.start():
            return server

        server.deleteLater()
        # Brief jittered pause before retrying handoff in case instance #1 is still binding.
        time.sleep(0.05 + random.uniform(0.01, 0.06) * (attempt + 1))

    # Final delivery attempt after retries
    if try_send_to_existing_instance(files, server_name=server_name, timeout_ms=1000):
        return None
    return None
