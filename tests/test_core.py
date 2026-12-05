from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.ble.models import DeviceInfo
from app.core.data_utils import bytes_to_hex, parse_payload
from app.core.device_filter import matches_name_filter
from app.core.traffic_logger import TrafficLogger


class DataUtilsTests(unittest.TestCase):
    def test_hex_formats(self) -> None:
        expected = bytes.fromhex("AABBCC01")
        for value in ("AA BB CC 01", "aa-bb-cc-01", "AA,BB,CC,01", "0xAA 0xBB 0xCC 0x01", "AABBCC01"):
            with self.subTest(value=value):
                self.assertEqual(parse_payload(value, "十六进制"), expected)

    def test_utf8(self) -> None:
        self.assertEqual(parse_payload("你好", "UTF-8 文本"), "你好".encode())

    def test_invalid_hex(self) -> None:
        for value in ("GG", "A", "AA BB ZZ", "A0xB", "0x0xAA", "0xAA0xBB"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_payload(value, "十六进制")

    def test_hex_preview(self) -> None:
        self.assertEqual(bytes_to_hex(b"\xaa\xbb"), "AA BB")


class DeviceFilterTests(unittest.TestCase):
    def test_filter_is_case_insensitive_and_sorts_signal(self) -> None:
        devices = [
            DeviceInfo("1", "Sensor-A", -80),
            DeviceInfo("2", "sensor-b", -40),
            DeviceInfo("3", "Other", -20),
        ]
        result = matches_name_filter(devices, "SENSOR")
        self.assertEqual([device.address for device in result], ["2", "1"])


class TrafficLoggerTests(unittest.TestCase):
    def test_disabled_by_default_and_only_records_traffic(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("app.core.traffic_logger.application_dir", return_value=root):
                logger = TrafficLogger()
                self.assertFalse(logger.enabled)
                logger.log("RX", "test", b"ignored", "notify")
                self.assertFalse((root / "logs").exists())
                path = logger.set_enabled(True)
                logger.log("TX", "char-1", b"\x01\x02", "write")
                logger.log("RX", "char-1", b"\x03", "notify")
                logger.set_enabled(False)
                logger.log("RX", "char-1", b"ignored", "read")
                logger.close()
            records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([record["direction"] for record in records], ["TX", "RX"])
            self.assertEqual(records[0]["hex"], "01 02")

    def test_log_io_error_disables_logging_without_raising(self) -> None:
        class FailingStream:
            def __init__(self) -> None:
                self.closed = False

            def write(self, _text: str) -> None:
                raise OSError("disk full")

            def flush(self) -> None:
                pass

            def close(self) -> None:
                self.closed = True

        logger = TrafficLogger()
        stream = FailingStream()
        logger._stream = stream
        logger._enabled = True
        error = logger.log("RX", "char-1", b"OK", "notify")
        self.assertEqual(error, "disk full")
        self.assertFalse(logger.enabled)
        self.assertTrue(stream.closed)


if __name__ == "__main__":
    unittest.main()
