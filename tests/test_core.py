from __future__ import annotations

import json
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.ble.models import DeviceInfo
from app.core.data_utils import (
    DISPLAY_BOTH,
    DISPLAY_HEX,
    DISPLAY_TEXT,
    bytes_to_hex,
    format_payload,
    parse_payload,
)
from app.core.device_filter import matches_name_filter
from app.core.network_utils import (
    LocalAddressInfo,
    _is_virtual_adapter,
    is_ip_address,
    is_local_address,
    local_address_infos,
    local_ipv4_addresses,
)
from app.core.traffic_logger import TrafficLogger


class DataUtilsTests(unittest.TestCase):
    def test_hex_formats(self) -> None:
        expected = bytes.fromhex("AABBCC01")
        for value in (
            "AA BB CC 01", "aa-bb-cc-01", "AA,BB,CC,01", "0xAA 0xBB 0xCC 0x01", "AABBCC01", "AA，BB：CC；01",
        ):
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

    def test_format_payload_display_formats(self) -> None:
        self.assertEqual(format_payload("你".encode(), DISPLAY_HEX), "E4 BD A0  (3 字节)")
        self.assertEqual(format_payload(b"", DISPLAY_HEX), "(空)  (0 字节)")
        self.assertEqual(format_payload("你".encode(), DISPLAY_TEXT), "你")
        self.assertEqual(format_payload(b"", DISPLAY_TEXT), "(空)")
        self.assertEqual(format_payload(b"\xff", DISPLAY_TEXT), "\\xff")
        self.assertEqual(format_payload(b"hi\r\n\xff", DISPLAY_BOTH), "68 69 0D 0A FF  (5 字节)  |  hi..\\xff")

    def test_text_display_keeps_control_characters_visible(self) -> None:
        # 监视器按 HTML 渲染，原始的换行会丢：写成转义形式才看得出收到的是回车换行
        self.assertEqual(format_payload(b"AT+RST\r\n\tok", DISPLAY_TEXT), "AT+RST\\r\\n\\tok")
        self.assertEqual(format_payload(b"\x1b[0m", DISPLAY_TEXT), "\\x1b[0m")


class DeviceFilterTests(unittest.TestCase):
    def test_filter_is_case_insensitive_and_sorts_signal(self) -> None:
        devices = [
            DeviceInfo("1", "Sensor-A", -80),
            DeviceInfo("2", "sensor-b", -40),
            DeviceInfo("3", "Other", -20),
        ]
        result = matches_name_filter(devices, "SENSOR")
        self.assertEqual([device.address for device in result], ["2", "1"])

    def test_filter_can_keep_the_given_order(self) -> None:
        # 扫描期间不按信号排序：信号一直在变，跟着排的话列表会在鼠标底下跳动
        devices = [DeviceInfo("1", "Sensor-A", -80), DeviceInfo("2", "sensor-b", -40)]
        result = matches_name_filter(devices, "sensor", sort_by_signal=False)
        self.assertEqual([device.address for device in result], ["1", "2"])


class NetworkUtilsTests(unittest.TestCase):
    def test_is_ip_address(self) -> None:
        self.assertTrue(is_ip_address("192.168.1.20"))
        self.assertTrue(is_ip_address("::1"))
        self.assertFalse(is_ip_address("192.168.1"))
        self.assertFalse(is_ip_address("localhost"))

    def test_is_local_address_tries_to_bind(self) -> None:
        self.assertTrue(is_local_address("0.0.0.0"))
        self.assertTrue(is_local_address("127.0.0.1"))
        # 不属于本机的地址绑不上；192.0.2.0/24 留作文档用途，不会是本机地址
        self.assertFalse(is_local_address("192.0.2.1"))
        self.assertFalse(is_local_address("not-an-ip"))

    def test_local_addresses_prefer_default_route_and_skip_loopback(self) -> None:
        probe = SimpleNamespace(
            connect=Mock(),
            getsockname=lambda: ("192.168.3.6", 0),
            close=Mock(),
        )
        infos = [
            (socket.AF_INET, socket.SOCK_DGRAM, 0, "", ("127.0.0.1", 0)),
            (socket.AF_INET, socket.SOCK_DGRAM, 0, "", ("192.168.3.6", 0)),
            (socket.AF_INET, socket.SOCK_DGRAM, 0, "", ("10.1.2.3", 0)),
        ]
        with patch("app.core.network_utils.socket.socket", return_value=probe), patch(
            "app.core.network_utils.socket.getaddrinfo", return_value=infos
        ):
            self.assertEqual(local_ipv4_addresses(), ["192.168.3.6", "10.1.2.3"])
        probe.connect.assert_called_once_with(("8.8.8.8", 80))
        probe.close.assert_called_once()

    def test_local_addresses_survive_missing_network(self) -> None:
        probe = SimpleNamespace(connect=Mock(side_effect=OSError("offline")), getsockname=Mock(), close=Mock())
        with patch("app.core.network_utils.socket.socket", return_value=probe), patch(
            "app.core.network_utils.socket.getaddrinfo", side_effect=socket.gaierror
        ):
            self.assertEqual(local_ipv4_addresses(), [])

    def test_local_address_infos_prefers_default_route_and_keeps_adapter_details(self) -> None:
        raw = [
            LocalAddressInfo(
                "192.168.181.1", "VMware Network Adapter VMnet1",
                "VMware Virtual Ethernet Adapter for VMnet1", "已连接", is_virtual=True,
            ),
            LocalAddressInfo("192.168.1.101", "WLAN", "Intel Wi-Fi 6", "已连接"),
            LocalAddressInfo("192.168.10.5", "以太网", "Realtek PCIe", "已断开", is_up=False),
        ]
        with patch("app.core.network_utils._default_route_ipv4", return_value="192.168.1.101"), patch(
            "app.core.network_utils._windows_adapter_infos", return_value=raw
        ), patch("app.core.network_utils.sys.platform", "win32"):
            infos = local_address_infos()
        self.assertEqual([info.address for info in infos], ["192.168.1.101", "192.168.10.5", "192.168.181.1"])
        self.assertTrue(infos[0].is_primary)
        self.assertEqual(infos[0].adapter, "WLAN")
        self.assertTrue(infos[-1].is_virtual)

    def test_local_address_infos_adds_default_route_when_adapter_list_misses_it(self) -> None:
        raw = [LocalAddressInfo("10.0.0.5", "以太网", "Realtek", "已连接")]
        with patch("app.core.network_utils._default_route_ipv4", return_value="192.168.1.101"), patch(
            "app.core.network_utils._windows_adapter_infos", return_value=raw
        ), patch("app.core.network_utils.sys.platform", "win32"):
            infos = local_address_infos()
        self.assertEqual([info.address for info in infos], ["192.168.1.101", "10.0.0.5"])
        self.assertEqual(infos[0].adapter, "当前网络")
        self.assertTrue(infos[0].is_primary)

    def test_local_address_infos_falls_back_without_windows_api(self) -> None:
        with patch("app.core.network_utils._default_route_ipv4", return_value="192.168.1.20"), patch(
            "app.core.network_utils._windows_adapter_infos", return_value=[]
        ), patch("app.core.network_utils.local_ipv4_addresses", return_value=["192.168.1.20", "10.0.0.5"]):
            infos = local_address_infos()
        self.assertEqual([info.address for info in infos], ["192.168.1.20", "10.0.0.5"])
        self.assertTrue(infos[0].is_primary)

    def test_virtual_adapter_detection(self) -> None:
        self.assertTrue(_is_virtual_adapter("vEthernet (Default Switch)", "Hyper-V Virtual Ethernet Adapter", 6))
        self.assertTrue(_is_virtual_adapter("VMware Network Adapter VMnet8", "VMware Virtual Ethernet Adapter", 6))
        self.assertTrue(_is_virtual_adapter("本地连接* 10", "Microsoft Wi-Fi Direct Virtual Adapter", 71))
        self.assertFalse(_is_virtual_adapter("WLAN", "Intel(R) Wi-Fi 6 AX201 160MHz", 71))
        self.assertFalse(_is_virtual_adapter("以太网", "Realtek PCIe GbE Family Controller", 6))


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
