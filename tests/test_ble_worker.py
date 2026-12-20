from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bleak.exc import BleakDeviceNotFoundError, BleakError

from app.ble import radio as radio_module
from app.ble.radio import (
    RADIO_DISABLED,
    RADIO_HINTS,
    RADIO_MISSING,
    RADIO_OFF,
    RADIO_ON,
    RADIO_UNKNOWN,
    RadioWatcher,
    classify_state,
)
from app.ble.worker import BleWorker
from app.core.traffic_logger import LOG_ERROR_PREFIX, TrafficLogger


class FakeRadio:
    """替代真实的系统蓝牙状态读取，测试结果不依赖这台电脑的蓝牙开关。"""

    def __init__(self, state: str = RADIO_ON) -> None:
        self.state_value = state
        self.closed = False

    async def state(self) -> str:
        return self.state_value

    def close(self) -> None:
        self.closed = True


def new_worker(radio_state: str = RADIO_ON):
    """返回 worker、收录各信号参数的字典，以及它的假蓝牙状态。"""
    worker = BleWorker(TrafficLogger())
    radio = FakeRadio(radio_state)
    worker._radio = radio
    events = {
        "scanning": [],
        "scan_finished": [],
        "busy": [],
        "connected": [],
        "peers": [],
        "radio": [],
        "errors": [],
    }
    worker.scanning_changed.connect(events["scanning"].append)
    worker.scan_finished.connect(lambda: events["scan_finished"].append(1))
    worker.connection_busy.connect(events["busy"].append)
    worker.connected.connect(lambda *args: events["connected"].append(args))
    worker.devices_updated.connect(lambda devices: events["peers"].append(devices))
    worker.radio_state.connect(events["radio"].append)
    worker.error.connect(events["errors"].append)
    return worker, events, radio


class BleWorkerTests(unittest.TestCase):
    def test_device_info_uses_advertisement_data(self) -> None:
        device = SimpleNamespace(address="AA:BB:CC:DD:EE:FF")
        advertisement = SimpleNamespace(local_name="BLE-Sensor", rssi=-52)
        info = BleWorker._device_info(device, advertisement)
        self.assertEqual(info.display_name, "BLE-Sensor")
        self.assertEqual(info.rssi, -52)

    def test_device_name_takes_precedence(self) -> None:
        device = SimpleNamespace(address="AA:BB:CC:DD:EE:FF", name="Device Name")
        advertisement = SimpleNamespace(local_name="Advertised Name", rssi=-60)
        info = BleWorker._device_info(device, advertisement)
        self.assertEqual(info.display_name, "Device Name")

    def test_notification_log_failure_does_not_block_value_update(self) -> None:
        logger = Mock()
        logger.log.return_value = "disk full"
        worker = BleWorker(logger)
        errors = []
        values = []
        worker.error.connect(errors.append)
        worker.value_updated.connect(lambda *args: values.append(args))
        callback = worker._notification_callback("char-1")
        callback(None, bytearray(b"OK"))
        self.assertEqual(values, [("char-1", b"OK", "notify")])
        self.assertTrue(errors[0].startswith(LOG_ERROR_PREFIX))

    def test_worker_stops_listening_to_radio_changes_on_exit(self) -> None:
        worker, _events, radio = new_worker()
        worker.stop()  # 还没启动就要关闭
        worker.run()
        self.assertTrue(radio.closed)


@unittest.skipIf(radio_module.Radio is None, "需要 Windows 的射频状态接口")
class RadioStateTests(unittest.TestCase):
    def test_classify_state(self) -> None:
        on, off, disabled, unknown = (
            radio_module.RadioState.ON,
            radio_module.RadioState.OFF,
            radio_module.RadioState.DISABLED,
            radio_module.RadioState.UNKNOWN,
        )
        bluetooth, wifi = radio_module.RadioKind.BLUETOOTH, radio_module.RadioKind.WI_FI

        def radio(kind, state):
            return SimpleNamespace(kind=kind, state=state)

        self.assertEqual(classify_state([]), RADIO_MISSING)
        self.assertEqual(classify_state([radio(wifi, on)]), RADIO_MISSING)  # Wi-Fi 不算蓝牙
        self.assertEqual(classify_state([radio(bluetooth, on)]), RADIO_ON)
        self.assertEqual(classify_state([radio(bluetooth, off)]), RADIO_OFF)
        self.assertEqual(classify_state([radio(bluetooth, disabled)]), RADIO_DISABLED)
        self.assertEqual(classify_state([radio(bluetooth, unknown)]), RADIO_UNKNOWN)
        # 多个蓝牙适配器时任一开启即可用；都没开启时优先提示用户自己能打开的那种
        self.assertEqual(classify_state([radio(bluetooth, off), radio(bluetooth, on)]), RADIO_ON)
        self.assertEqual(classify_state([radio(bluetooth, disabled), radio(bluetooth, off)]), RADIO_OFF)


class FakeWinRtRadio:
    """有开关状态、可登记回调的假射频。"""

    def __init__(self, state, kind=None) -> None:
        self.state = state
        self.kind = radio_module.RadioKind.BLUETOOTH if kind is None else kind
        self.handlers: list = []
        self.removed: list = []

    def add_state_changed(self, handler):
        self.handlers.append(handler)
        return len(self.handlers)

    def remove_state_changed(self, token) -> None:
        self.removed.append(token)


class RadioWatcherTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipIf(radio_module.Radio is None, "需要 Windows 的射频状态接口")
    async def test_reports_unknown_when_state_cannot_be_read(self) -> None:
        watcher = RadioWatcher(lambda: None)
        with patch.object(radio_module, "Radio", None):
            self.assertEqual(await watcher.state(), RADIO_UNKNOWN)
        with patch.object(radio_module.Radio, "get_radios_async", AsyncMock(side_effect=OSError("denied"))):
            self.assertEqual(await watcher.state(), RADIO_UNKNOWN)

    async def test_notifies_when_radio_switch_changes(self) -> None:
        on, off = radio_module.RadioState.ON, radio_module.RadioState.OFF
        changes = []
        watcher = RadioWatcher(lambda: changes.append(1))
        first = FakeWinRtRadio(off)
        other = FakeWinRtRadio(on, kind=radio_module.RadioKind.WI_FI)
        with patch.object(radio_module.Radio, "get_radios_async", AsyncMock(return_value=[other, first])):
            self.assertEqual(await watcher.state(), RADIO_OFF)
            first.handlers[0](first, None)
            self.assertEqual(changes, [1])

            # 再次读取时换成新的射频对象：旧的回调要解除，再登记到新的上面
            second = FakeWinRtRadio(on)
            with patch.object(radio_module.Radio, "get_radios_async", AsyncMock(return_value=[second])):
                self.assertEqual(await watcher.state(), RADIO_ON)
            self.assertEqual(first.removed, [1])
            self.assertEqual(len(second.handlers), 1)
            second.handlers[0](second, None)
            self.assertEqual(changes, [1, 1])

        watcher.close()
        self.assertEqual(second.removed, [1])
        self.assertEqual(changes, [1, 1])


class BleScanTests(unittest.IsolatedAsyncioTestCase):
    async def test_scan_preserves_rssi_from_advertisement_data(self) -> None:
        device = SimpleNamespace(address="AA:BB:CC:DD:EE:FF", name="BLE-Sensor")
        advertisement = SimpleNamespace(local_name="BLE-Sensor", rssi=-47)

        class FakeScanner:
            def __init__(self, detection_callback):
                self.detection_callback = detection_callback
                self.discovered_devices_and_advertisement_data = {
                    device.address: (device, advertisement)
                }

            async def __aenter__(self):
                self.detection_callback(device, advertisement)
                return self

            async def __aexit__(self, exc_type, exc, traceback):
                return False

        worker, events, _radio = new_worker()
        with patch("app.ble.worker.BleakScanner", FakeScanner), patch(
            "app.ble.worker.asyncio.sleep", new=AsyncMock()
        ):
            await worker._scan()

        self.assertEqual(events["peers"][-1][0].rssi, -47)
        self.assertEqual(events["peers"][-1][0].display_name, "BLE-Sensor")
        self.assertEqual(events["scanning"], [True, False])
        self.assertEqual(len(events["scan_finished"]), 1)
        self.assertEqual(events["errors"], [])

    async def test_scan_is_blocked_when_bluetooth_is_unavailable(self) -> None:
        for state in (RADIO_OFF, RADIO_DISABLED, RADIO_MISSING):
            with self.subTest(state=state):
                worker, events, _radio = new_worker(state)
                scanner = Mock(side_effect=AssertionError("蓝牙不可用时不应该开始扫描"))
                with patch("app.ble.worker.BleakScanner", scanner):
                    await worker._scan()

                self.assertEqual(events["radio"], [state])
                self.assertEqual(events["errors"], [f"无法扫描：{RADIO_HINTS[state]}"])
                # 界面靠这一对信号恢复按钮；没有真正扫描，所以不算“扫描完成”
                self.assertEqual(events["scanning"], [True, False])
                self.assertEqual(events["scan_finished"], [])
                self.assertEqual(events["peers"], [])

    async def test_scan_reports_bluetooth_off_from_bleak_error(self) -> None:
        # 读不到射频状态时，只能从 bleak 的报错里认出“电脑蓝牙没开”
        worker, events, _radio = new_worker(RADIO_UNKNOWN)
        scanner = Mock()
        scanner.side_effect = BleakError("Failed to start scanner. Is Bluetooth turned on?")
        with patch("app.ble.worker.BleakScanner", scanner):
            await worker._scan()
        self.assertEqual(events["errors"], ["扫描失败：电脑蓝牙未开启，请在系统设置中打开蓝牙"])
        self.assertEqual(len(events["scan_finished"]), 1)

    async def test_unexpected_disconnect_notifies_ui(self) -> None:
        worker = BleWorker(TrafficLogger())
        client = SimpleNamespace(is_connected=False)
        worker._client = client
        worker._loop = asyncio.get_running_loop()
        disconnected = []
        errors = []
        worker.connected.connect(lambda *args: disconnected.append(args))
        worker.error.connect(errors.append)
        worker._disconnected_callback(client)
        await asyncio.sleep(0)
        self.assertIsNone(worker._client)
        self.assertEqual(disconnected, [(False, "", "")])
        self.assertIn("意外断开", errors[-1])

    async def test_radio_switch_change_refreshes_reported_state(self) -> None:
        worker, events, radio = new_worker(RADIO_OFF)
        worker._loop = asyncio.get_running_loop()
        radio.state_value = RADIO_ON
        worker._request_radio_refresh()  # 系统切换蓝牙开关时的回调
        await asyncio.sleep(0.05)
        self.assertEqual(events["radio"], [RADIO_ON])

    async def test_auto_read_logs_rx_traffic(self) -> None:
        characteristic = SimpleNamespace(uuid="char-1", properties=["read"])
        service = SimpleNamespace(characteristics=[characteristic])
        client = SimpleNamespace(is_connected=True, read_gatt_char=AsyncMock(return_value=b"OK"))
        logger = Mock()
        logger.log.return_value = None
        worker = BleWorker(logger)
        worker._client = client
        values = []
        worker.value_updated.connect(lambda *args: values.append(args))
        await worker._auto_read(client, [service])
        logger.log.assert_called_once_with("RX", "char-1", b"OK", "read")
        self.assertEqual(values, [("char-1", b"OK", "read")])

    async def test_connect_serializes_requests_and_releases_busy_before_auto_read(self) -> None:
        clients = []

        class FakeClient:
            def __init__(self, _address, disconnected_callback=None) -> None:
                self.is_connected = False
                self.name = "Test BLE"
                self.services = []
                self.disconnected_callback = disconnected_callback
                clients.append(self)

            async def connect(self) -> None:
                await asyncio.sleep(0)
                self.is_connected = True

            async def disconnect(self) -> None:
                self.is_connected = False

        worker, _events, _radio = new_worker()

        # 这几件事的先后顺序要放在同一个列表里比较
        order = []
        worker.connection_busy.connect(lambda busy: order.append(("busy", busy)))
        worker.connected.connect(lambda *args: order.append(("connected", args)))

        def submit(coroutine):
            order.append(("auto_read",))
            coroutine.close()
            return None

        worker._submit = submit
        with patch("app.ble.worker.BleakClient", FakeClient):
            await asyncio.gather(worker._connect("AA:BB"), worker._connect("AA:BB"))

        self.assertEqual(len(clients), 1)
        busy_false_index = order.index(("busy", False))
        auto_read_index = order.index(("auto_read",))
        self.assertLess(busy_false_index, auto_read_index)


class BleConnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_connect_is_blocked_when_bluetooth_is_off(self) -> None:
        worker, events, _radio = new_worker(RADIO_OFF)
        client = Mock(side_effect=AssertionError("蓝牙不可用时不应该发起连接"))
        with patch("app.ble.worker.BleakClient", client):
            await worker._connect("AA:BB")
        self.assertEqual(events["errors"], ["无法连接：电脑蓝牙未开启，请在系统设置中打开蓝牙"])
        self.assertEqual(events["radio"], [RADIO_OFF])
        # 界面靠这一对信号把“正在连接…”恢复成“连接”
        self.assertEqual(events["busy"], [True, False])
        self.assertEqual(events["connected"], [])

    async def test_unknown_address_error_says_what_to_check(self) -> None:
        worker, events, _radio = new_worker()
        error = BleakDeviceNotFoundError("AA:BB", "Device with address AA:BB was not found.")

        class FakeClient:
            def __init__(self, _address, disconnected_callback=None) -> None:
                self.is_connected = False

            async def connect(self) -> None:
                raise error

        with patch("app.ble.worker.BleakClient", FakeClient):
            await worker._connect("AA:BB")
        self.assertEqual(
            events["errors"],
            ["连接失败：找不到设备 AA:BB，请确认电脑蓝牙已开启、设备在附近且处于可连接状态"],
        )
        self.assertEqual(events["busy"], [True, False])

    async def test_other_connect_errors_are_reported_as_is(self) -> None:
        worker, events, _radio = new_worker()

        class FakeClient:
            def __init__(self, _address, disconnected_callback=None) -> None:
                self.is_connected = False

            async def connect(self) -> None:
                raise BleakError("GATT error")

        with patch("app.ble.worker.BleakClient", FakeClient):
            await worker._connect("AA:BB")
        self.assertEqual(events["errors"], ["连接失败：GATT error"])


if __name__ == "__main__":
    unittest.main()
