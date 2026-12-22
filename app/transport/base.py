from __future__ import annotations

from PySide6.QtCore import QObject, QThread, Signal


class TransportWorker(QObject):
    ready = Signal()
    scanning_changed = Signal(bool)
    devices_updated = Signal(object)
    scan_finished = Signal()
    connection_busy = Signal(bool)
    connected = Signal(bool, str, str)
    services_ready = Signal(object)
    value_updated = Signal(str, bytes, str)
    subscription_changed = Signal(str, bool)
    write_result = Signal(str, bool, str, bytes)
    error = Signal(str)

    def run(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def start_scan(self) -> None:
        raise NotImplementedError

    def connect_device(self, address: str, options: dict | None = None) -> None:
        raise NotImplementedError

    def disconnect_device(self) -> None:
        raise NotImplementedError

    def read(self, characteristic: str) -> None:
        raise NotImplementedError

    def subscribe(self, characteristic: str) -> None:
        raise NotImplementedError

    def unsubscribe(self, characteristic: str) -> None:
        raise NotImplementedError

    def write(self, characteristic: str, data: bytes, response: bool) -> None:
        raise NotImplementedError


class WorkerThread(QThread):
    def __init__(self, worker: TransportWorker) -> None:
        super().__init__()
        self._worker = worker
        self.setObjectName(type(worker).__name__)

    def run(self) -> None:
        self._worker.run()
