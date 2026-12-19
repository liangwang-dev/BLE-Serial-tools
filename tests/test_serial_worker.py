from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.core.traffic_logger import TrafficLogger
from app.transport.serial_worker import SerialWorker


class FakeSerial:
    def __init__(self, max_write: int | None = None) -> None:
        self.is_open = True
        self.in_waiting = 0
        self.written = b""
        self.read_data = b""
        self.max_write = max_write

    def write(self, data: bytes) -> int:
        chunk = bytes(data if self.max_write is None else data[:self.max_write])
        self.written += chunk
        return len(chunk)

    def flush(self) -> None:
        pass

    def reset_input_buffer(self) -> None:
        self.read_data = b""

    def read(self, size: int) -> bytes:
        return self.read_data[:size]

    def close(self) -> None:
        self.is_open = False


class SerialWorkerTests(unittest.TestCase):
    def test_refresh_ports_maps_port_details(self) -> None:
        worker = SerialWorker(TrafficLogger())
        updates = []
        worker.devices_updated.connect(updates.append)
        ports = [SimpleNamespace(device="COM3", description="USB-SERIAL CH340", product=None)]
        with patch("app.transport.serial_worker.list_ports.comports", return_value=ports):
            worker._refresh_ports()
        self.assertEqual(updates[-1][0].address, "COM3")
        self.assertEqual(updates[-1][0].display_name, "USB-SERIAL CH340")

    def test_connect_write_and_read_loopback(self) -> None:
        worker = SerialWorker(TrafficLogger())
        fake = FakeSerial()
        fake.read_data = b"stale"
        connected = []
        writes = []
        reads = []
        worker.connected.connect(lambda *args: connected.append(args))
        worker.write_result.connect(lambda *args: writes.append(args))
        worker.value_updated.connect(lambda *args: reads.append(args))
        with patch("app.transport.serial_worker.serial.Serial", return_value=fake):
            worker._connect("COM3", {"baudrate": 9600, "bytesize": 8, "parity": "N", "stopbits": 1})
            self.assertEqual(fake.read_data, b"")
            worker._write(b"AB")
            fake.read_data = b"OK"
            fake.in_waiting = 2
            worker._read_available()
        self.assertEqual(connected, [(True, "COM3", "COM3")])
        self.assertEqual(writes[0][3], b"AB")
        self.assertEqual(reads[0], ("SERIAL", b"OK", "read"))

    def test_partial_write_retries_until_all_bytes_are_sent(self) -> None:
        worker = SerialWorker(TrafficLogger())
        fake = FakeSerial(max_write=1)
        writes = []
        worker.write_result.connect(lambda *args: writes.append(args))
        with patch("app.transport.serial_worker.serial.Serial", return_value=fake):
            worker._connect("COM3", {"baudrate": 9600, "bytesize": 8, "parity": "N", "stopbits": 1})
            worker._write(b"ABC")
        self.assertEqual(fake.written, b"ABC")
        self.assertEqual(writes[0][3], b"ABC")

    def test_duplicate_connect_does_not_reopen_open_port(self) -> None:
        worker = SerialWorker(TrafficLogger())
        fake = FakeSerial()
        connected = []
        worker.connected.connect(lambda *args: connected.append(args))
        with patch("app.transport.serial_worker.serial.Serial", return_value=fake) as serial_class:
            worker._connect("COM3", {"baudrate": 9600, "bytesize": 8, "parity": "N", "stopbits": 1})
            worker._connect("COM3", {"baudrate": 9600, "bytesize": 8, "parity": "N", "stopbits": 1})
        self.assertEqual(serial_class.call_count, 1)
        self.assertEqual(len(connected), 1)


if __name__ == "__main__":
    unittest.main()
