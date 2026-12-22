from __future__ import annotations

import contextlib
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from app.core.traffic_logger import TrafficLogger
from app.transport.serial_worker import SerialWorker


class FakeSerial:
    def __init__(self, max_write: int | None = None, baudrate: int = 115200) -> None:
        self.is_open = True
        self.baudrate = baudrate
        self.in_waiting = 0
        self.written = b""
        self.read_data = b""
        self.max_write = max_write
        self.write_sizes: list[int] = []
        self.flushes = 0
        self.on_write = None      # 每次写入后调用，用来模拟“发送途中”发生的事

    def write(self, data: bytes) -> int:
        chunk = bytes(data if self.max_write is None else data[:self.max_write])
        self.write_sizes.append(len(data))
        self.written += chunk
        if self.on_write:
            self.on_write()
        return len(chunk)

    def flush(self) -> None:
        self.flushes += 1

    def reset_input_buffer(self) -> None:
        self.read_data = b""

    def read(self, size: int) -> bytes:
        data = self.read_data[:size]
        self.read_data = self.read_data[len(data):]
        self.in_waiting = max(0, self.in_waiting - len(data))
        return data

    def close(self) -> None:
        self.is_open = False


@contextlib.contextmanager
def opened(max_write: int | None = None, baudrate: int = 115200):
    """串口已经打开的 worker，以及假串口、收录信号参数的字典和记录收发日志的替身。"""
    logger = Mock()
    logger.log.return_value = None
    worker = SerialWorker(logger)
    fake = FakeSerial(max_write, baudrate)
    events = {"results": [], "values": [], "errors": []}
    worker.write_result.connect(lambda *args: events["results"].append(args))
    worker.value_updated.connect(lambda *args: events["values"].append(args))
    worker.error.connect(events["errors"].append)
    with patch("app.transport.serial_worker.serial.Serial", return_value=fake):
        worker._connect("COM3", {"baudrate": baudrate, "bytesize": 8, "parity": "N", "stopbits": 1})
        yield worker, fake, events, logger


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
        with opened(max_write=1) as (worker, fake, events, _logger):
            worker._write(b"ABC")
        self.assertEqual(fake.written, b"ABC")
        self.assertEqual(events["results"][0][3], b"ABC")
        self.assertEqual(events["errors"], [])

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

    def test_idle_thread_waits_for_commands_instead_of_polling(self) -> None:
        worker = SerialWorker(TrafficLogger())
        polls = []
        worker._read_available = lambda: polls.append(1)
        thread = threading.Thread(target=worker.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(worker.stop)
        time.sleep(0.3)
        worker.stop()
        thread.join(2)
        # 没打开串口时只在启动时检查过一次，之后一直等着指令，不空转
        self.assertEqual(polls, [1])
        self.assertFalse(thread.is_alive())

    def test_open_port_is_still_polled_for_incoming_data(self) -> None:
        # 这里没有 Qt 事件循环，线程里发出的信号送不到外面，所以直接看假串口上的动静
        fake = FakeSerial()
        opened = threading.Event()
        original_reset = fake.reset_input_buffer
        fake.reset_input_buffer = lambda: (original_reset(), opened.set())
        worker = SerialWorker(TrafficLogger())
        polls = []
        original_read = worker._read_available
        worker._read_available = lambda: (polls.append(1), original_read())

        def wait_until(condition) -> bool:
            deadline = time.monotonic() + 2
            while not condition() and time.monotonic() < deadline:
                time.sleep(0.01)
            return bool(condition())

        with patch("app.transport.serial_worker.serial.Serial", return_value=fake):
            thread = threading.Thread(target=worker.run, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 2)
            self.addCleanup(worker.stop)
            worker.connect_device("COM3", {"baudrate": 115200, "bytesize": 8, "parity": "N", "stopbits": 1})
            self.assertTrue(opened.wait(2))
            # 打开之后对端才发来数据：后台线程要自己定时回来收，不需要外面再催；收完也继续轮询
            fake.read_data = b"OK"
            fake.in_waiting = 2
            self.assertTrue(wait_until(lambda: fake.read_data == b""))
            before = len(polls)
            self.assertTrue(wait_until(lambda: len(polls) > before + 2))
            worker.stop()


class SerialChunkedWriteTests(unittest.TestCase):
    def test_chunk_size_follows_baud_rate(self) -> None:
        for baudrate, expected in ((115200, 2304), (9600, 192), (921600, 4096), (50, 1), (0, 1)):
            with self.subTest(baudrate=baudrate):
                self.assertEqual(SerialWorker._write_chunk_size(SimpleNamespace(baudrate=baudrate)), expected)
        # 读不到波特率时按最大的块发
        self.assertEqual(SerialWorker._write_chunk_size(SimpleNamespace()), 4096)
        self.assertEqual(SerialWorker._write_chunk_size(SimpleNamespace(baudrate=None)), 4096)

    def test_large_send_is_split_into_chunks_and_keeps_receiving(self) -> None:
        with opened(baudrate=9600) as (worker, fake, events, logger):  # 每块约 192 字节
            order = []
            worker.write_result.connect(lambda *_args: order.append("result"))
            worker.value_updated.connect(lambda *_args: order.append("rx"))

            def receive_while_sending() -> None:
                if len(fake.write_sizes) == 2:  # 第二块写出时，对端发来了一小段数据
                    fake.read_data = b"OK"
                    fake.in_waiting = 2

            fake.on_write = receive_while_sending
            payload = bytes(range(256)) * 4
            worker._write(payload)
        # 发送结束之前，对端在这期间发来的数据已经读到了
        self.assertEqual(order, ["rx", "result"])
        self.assertEqual(fake.written, payload)
        self.assertEqual(fake.write_sizes, [192] * 5 + [64])
        self.assertEqual(fake.flushes, 6)
        self.assertEqual(events["errors"], [])
        self.assertEqual(
            logger.log.call_args_list,
            [call("RX", "SERIAL", b"OK", "read"), call("TX", "SERIAL", payload, "write")],
        )

    def test_disconnect_interrupts_a_long_send(self) -> None:
        with opened(baudrate=9600) as (worker, fake, events, logger):
            fake.on_write = worker.disconnect_device  # 发送途中用户点了“断开串口”
            worker._write(b"x" * 1000)
        # 当前这一块发完就停下，并且如实报告发了多少
        self.assertEqual(fake.written, b"x" * 192)
        self.assertEqual(events["errors"], ["串口发送被中断：已发送 192/1000 字节"])
        self.assertEqual(events["results"], [])
        logger.log.assert_called_once_with("TX", "SERIAL", b"x" * 192, "write")

    def test_stop_interrupts_a_long_send(self) -> None:
        with opened(baudrate=9600) as (worker, fake, events, _logger):
            fake.on_write = worker.stop  # 发送途中用户关掉了窗口
            worker._write(b"x" * 1000)
        self.assertEqual(events["errors"], ["串口发送被中断：已发送 192/1000 字节"])
        self.assertEqual(events["results"], [])

    def test_write_failure_reports_bytes_already_sent(self) -> None:
        with opened(baudrate=9600) as (worker, fake, events, logger):
            calls = []

            def port_disappears() -> None:
                calls.append(1)
                if len(calls) == 3:
                    raise OSError("port gone")

            fake.on_write = port_disappears
            worker._write(b"x" * 1000)
        self.assertEqual(events["errors"], ["串口发送失败：port gone"])
        self.assertEqual(events["results"], [])
        logger.log.assert_called_once_with("TX", "SERIAL", b"x" * 384, "write")

    def test_next_send_starts_from_scratch_after_an_interrupted_one(self) -> None:
        with opened(baudrate=9600) as (worker, fake, events, _logger):
            fake.on_write = worker.disconnect_device
            worker._write(b"x" * 1000)
            fake.on_write = None
            worker._write(b"ok")
        self.assertEqual(events["errors"], ["串口发送被中断：已发送 192/1000 字节"])
        self.assertEqual(events["results"][0][1:], (True, "已发送 2 字节", b"ok"))


if __name__ == "__main__":
    unittest.main()
