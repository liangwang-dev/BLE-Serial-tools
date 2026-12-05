from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path

from app.config import application_dir


LOG_ERROR_PREFIX = "收发日志写入失败，已停止记录："


class TrafficLogger:
    """Write only actual BLE TX/RX traffic when explicitly enabled."""

    def __init__(self) -> None:
        self._enabled = False
        self._lock = threading.Lock()
        self._stream = None
        self._path: Path | None = None

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def path(self) -> Path | None:
        return self._path

    def set_enabled(self, enabled: bool) -> Path | None:
        with self._lock:
            if enabled == self._enabled:
                return self._path
            if enabled:
                directory = application_dir() / "logs"
                directory.mkdir(parents=True, exist_ok=True)
                path = directory / f"ble_traffic_{datetime.now():%Y%m%d}.jsonl"
                self._stream = path.open("a", encoding="utf-8")
                self._path = path
            else:
                self._close_stream()
            self._enabled = enabled
            return self._path

    def log(self, direction: str, characteristic: str, data: bytes, operation: str) -> str | None:
        with self._lock:
            if not self._enabled or self._stream is None:
                return None
            record = {
                "timestamp": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                "direction": direction,
                "characteristic": characteristic,
                "operation": operation,
                "length": len(data),
                "hex": data.hex(" ").upper(),
                "ascii": data.decode("utf-8", errors="backslashreplace"),
            }
            try:
                self._stream.write(json.dumps(record, ensure_ascii=False) + "\n")
                self._stream.flush()
            except OSError as exc:
                self._close_stream()
                return str(exc)
            return None

    def close(self) -> None:
        with self._lock:
            self._close_stream()

    def _close_stream(self) -> None:
        if self._stream is not None:
            try:
                self._stream.close()
            except OSError:
                pass
            self._stream = None
        self._enabled = False
