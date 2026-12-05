from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from app.ble.worker import BleWorker
from app.core.traffic_logger import LOG_ERROR_PREFIX, TrafficLogger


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

        worker = BleWorker(TrafficLogger())
        updates = []
        worker.devices_updated.connect(updates.append)
        with patch("app.ble.worker.BleakScanner", FakeScanner), patch(
            "app.ble.worker.asyncio.sleep", new=AsyncMock()
        ):
            await worker._scan()

        self.assertTrue(updates)
        self.assertEqual(updates[-1][0].rssi, -47)
        self.assertEqual(updates[-1][0].display_name, "BLE-Sensor")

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

        worker = BleWorker(TrafficLogger())
        events = []
        worker.connection_busy.connect(lambda busy: events.append(("busy", busy)))
        worker.connected.connect(lambda *args: events.append(("connected", args)))

        def submit(coroutine):
            events.append(("auto_read",))
            coroutine.close()
            return None

        worker._submit = submit
        with patch("app.ble.worker.BleakClient", FakeClient):
            await asyncio.gather(worker._connect("AA:BB"), worker._connect("AA:BB"))

        self.assertEqual(len(clients), 1)
        busy_false_index = events.index(("busy", False))
        auto_read_index = events.index(("auto_read",))
        self.assertLess(busy_false_index, auto_read_index)


if __name__ == "__main__":
    unittest.main()
