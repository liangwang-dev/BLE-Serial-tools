from __future__ import annotations

import asyncio
import contextlib
from collections import OrderedDict
from concurrent.futures import Future

from bleak import BleakClient, BleakScanner
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.exc import BleakDeviceNotFoundError, BleakError
from PySide6.QtCore import Signal

from app.ble.models import CharacteristicInfo, DescriptorInfo, DeviceInfo, ServiceInfo
from app.ble.radio import RADIO_HINTS, RADIO_OFF, RadioWatcher, is_bluetooth_unavailable
from app.config import SCAN_TIMEOUT
from app.core.traffic_logger import LOG_ERROR_PREFIX, TrafficLogger
from app.transport.base import TransportWorker


def _describe_scan_error(exc: Exception) -> str:
    # 读不到射频状态（例如安装时缺少组件）时，只能从 bleak 的报错里认出“电脑蓝牙没开”
    if isinstance(exc, BleakError) and "Is Bluetooth turned on" in str(exc):
        return RADIO_HINTS[RADIO_OFF]
    return str(exc)


def _describe_connect_error(exc: Exception, address: str) -> str:
    # 电脑蓝牙没开时，bleak 也只会报“找不到这个地址”
    if isinstance(exc, BleakDeviceNotFoundError):
        return f"找不到设备 {address}，请确认电脑蓝牙已开启、设备在附近且处于可连接状态"
    return str(exc)


class BleWorker(TransportWorker):
    radio_state = Signal(str)       # on / off / disabled / missing / unknown，见 app.ble.radio

    def __init__(self, traffic_logger: TrafficLogger) -> None:
        super().__init__()
        self._logger = traffic_logger
        self._radio = RadioWatcher(self._request_radio_refresh)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._client: BleakClient | None = None
        self._scan_task: asyncio.Task | None = None
        self._tasks: set[Future] = set()
        self._connection_lock = asyncio.Lock()
        self._subscribed: set[str] = set()
        self._stopping = False

    def run(self) -> None:
        async def main() -> None:
            self._stop_event = asyncio.Event()
            self._loop = asyncio.get_running_loop()
            # stop() 可能先于事件循环启动被调用，那时没有事件可唤醒，需要在这里补上
            if self._stopping:
                self._stop_event.set()
            self.ready.emit()
            self._request_radio_refresh()
            await self._stop_event.wait()
            if self._scan_task and not self._scan_task.done():
                self._scan_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._scan_task
            await self._disconnect()

        try:
            asyncio.run(main())
        finally:
            # 事件循环结束前解除系统的开关监听，否则程序退出后系统仍可能回调进来
            self._radio.close()
            self._loop = None

    def stop(self) -> None:
        self._stopping = True
        for task in tuple(self._tasks):
            task.cancel()
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)

    def start_scan(self) -> None:
        if self._scan_task and not self._scan_task.done():
            return
        self._scan_task = self._submit(self._scan())

    def connect_device(self, address: str, options: dict | None = None) -> None:
        self._submit(self._connect(address))

    def disconnect_device(self) -> None:
        self._submit(self._disconnect())

    def subscribe(self, characteristic: str) -> None:
        self._submit(self._subscribe(characteristic))

    def unsubscribe(self, characteristic: str) -> None:
        self._submit(self._unsubscribe(characteristic))

    def read(self, characteristic: str) -> None:
        self._submit(self._read(characteristic))

    def write(self, characteristic: str, data: bytes, response: bool) -> None:
        self._submit(self._write(characteristic, data, response))

    def _submit(self, coroutine) -> Future | None:
        if self._stopping:
            coroutine.close()
            return None
        if self._loop is None or self._loop.is_closed():
            coroutine.close()
            self.error.emit("蓝牙后台尚未就绪，请稍后重试")
            return None

        async def guarded():
            try:
                await coroutine
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.error.emit(f"蓝牙操作失败：{exc}")

        task = asyncio.run_coroutine_threadsafe(guarded(), self._loop)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _request_radio_refresh(self) -> None:
        # RadioWatcher 的回调，可能来自系统线程；_submit 会把读取排到自己的事件循环上
        self._submit(self._refresh_radio_state())

    async def _refresh_radio_state(self) -> None:
        self.radio_state.emit(await self._radio.state())

    async def _ensure_radio_available(self, action: str) -> bool:
        """电脑蓝牙不可用时直接提示并返回 False，不去等一次注定失败的扫描或连接。"""
        state = await self._radio.state()
        self.radio_state.emit(state)
        if not is_bluetooth_unavailable(state):
            return True
        self.error.emit(f"无法{action}：{RADIO_HINTS[state]}")
        return False

    async def _scan(self) -> None:
        devices: OrderedDict[str, DeviceInfo] = OrderedDict()
        self.scanning_changed.emit(True)
        scanned = False
        try:
            scanned = await self._ensure_radio_available("扫描")
            if not scanned:
                return
            def on_device(device, advertisement_data) -> None:
                info = self._device_info(device, advertisement_data)
                devices[device.address] = info
                self.devices_updated.emit(list(devices.values()))

            async with BleakScanner(detection_callback=on_device) as scanner:
                await asyncio.sleep(SCAN_TIMEOUT)
                for device, advertisement_data in scanner.discovered_devices_and_advertisement_data.values():
                    devices[device.address] = self._device_info(device, advertisement_data)
            self.devices_updated.emit(list(devices.values()))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.error.emit(f"扫描失败：{_describe_scan_error(exc)}")
        finally:
            self.scanning_changed.emit(False)
            # 被拦下的那一次没有真正扫描，不算“扫描完成”，否则界面会提示未发现设备
            if scanned:
                self.scan_finished.emit()

    async def _connect(self, address: str) -> None:
        async with self._connection_lock:
            if self._client and self._client.is_connected:
                return
            await self._disconnect_locked()
            self.connection_busy.emit(True)
            client = None
            services = []
            try:
                if not await self._ensure_radio_available("连接"):
                    return
                client = BleakClient(address, disconnected_callback=self._disconnected_callback)
                self._client = client
                await client.connect()
                if not client.is_connected:
                    raise RuntimeError("设备未建立连接")
                services = self._serialize_services(client.services)
                self.connected.emit(True, address, client.name if hasattr(client, "name") else "")
                self.services_ready.emit(services)
            except asyncio.CancelledError:
                await self._disconnect_locked()
                raise
            except Exception as exc:
                await self._disconnect_locked()
                self.error.emit(f"连接失败：{_describe_connect_error(exc, address)}")
            finally:
                self.connection_busy.emit(False)
        if client is not None and self._client is client and not self._stopping:
            self._submit(self._auto_read(client, services))

    async def _auto_read(self, client: BleakClient, services: list[ServiceInfo]) -> None:
        for service in services:
            for characteristic in service.characteristics:
                if self._client is not client or not client.is_connected:
                    return
                if "read" not in characteristic.properties:
                    continue
                try:
                    value = await client.read_gatt_char(characteristic.uuid)
                except Exception:
                    continue
                payload = bytes(value)
                self._log_traffic("RX", characteristic.uuid, payload, "read")
                if self._client is client:
                    self.value_updated.emit(characteristic.uuid, payload, "read")

    async def _disconnect(self) -> None:
        async with self._connection_lock:
            await self._disconnect_locked()

    async def _disconnect_locked(self) -> None:
        client, self._client = self._client, None
        self._subscribed.clear()
        if client is None:
            return
        try:
            if client.is_connected:
                await client.disconnect()
        except Exception as exc:
            self.error.emit(f"断开连接时出现异常：{exc}")
        finally:
            self.connected.emit(False, "", "")

    def _disconnected_callback(self, client: BleakClient) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._handle_disconnected, client)
        except RuntimeError:
            pass

    def _handle_disconnected(self, client: BleakClient) -> None:
        if self._client is not client:
            return
        self._client = None
        self._subscribed.clear()
        self.error.emit("蓝牙连接已意外断开")
        self.connected.emit(False, "", "")

    async def _subscribe(self, characteristic: str) -> None:
        client = self._require_client()
        if characteristic in self._subscribed:
            return
        await client.start_notify(characteristic, self._notification_callback(characteristic))
        self._subscribed.add(characteristic)
        self.subscription_changed.emit(characteristic, True)

    async def _unsubscribe(self, characteristic: str) -> None:
        client = self._require_client()
        if characteristic not in self._subscribed:
            return
        await client.stop_notify(characteristic)
        self._subscribed.discard(characteristic)
        self.subscription_changed.emit(characteristic, False)

    def _notification_callback(self, characteristic: str):
        def callback(_sender: BleakGATTCharacteristic, data: bytearray) -> None:
            payload = bytes(data)
            self._log_traffic("RX", characteristic, payload, "notify")
            self.value_updated.emit(characteristic, payload, "notify")

        return callback

    async def _read(self, characteristic: str) -> None:
        client = self._require_client()
        value = await client.read_gatt_char(characteristic)
        payload = bytes(value)
        self._log_traffic("RX", characteristic, payload, "read")
        self.value_updated.emit(characteristic, payload, "read")

    async def _write(self, characteristic: str, data: bytes, response: bool) -> None:
        client = self._require_client()
        await client.write_gatt_char(characteristic, data, response=response)
        self._log_traffic("TX", characteristic, data, "write")
        self.write_result.emit(characteristic, True, f"已发送 {len(data)} 字节", data)

    def _log_traffic(self, direction: str, characteristic: str, data: bytes, operation: str) -> None:
        error = self._logger.log(direction, characteristic, data, operation)
        if error:
            self.error.emit(f"{LOG_ERROR_PREFIX}{error}")

    def _require_client(self) -> BleakClient:
        if self._client is None or not self._client.is_connected:
            raise RuntimeError("设备尚未连接")
        return self._client

    @staticmethod
    def _device_info(device, advertisement_data) -> DeviceInfo:
        return DeviceInfo(
            address=device.address,
            name=getattr(device, "name", None) or advertisement_data.local_name or "",
            rssi=advertisement_data.rssi,
        )

    @staticmethod
    def _serialize_services(services) -> list[ServiceInfo]:
        result = []
        for service in services:
            characteristics = []
            for characteristic in service.characteristics:
                characteristics.append(
                    CharacteristicInfo(
                        uuid=characteristic.uuid,
                        description=characteristic.description or characteristic.uuid,
                        properties=list(characteristic.properties),
                        handle=characteristic.handle,
                        value_handle=characteristic.handle + 1,
                        descriptors=[
                            DescriptorInfo(descriptor.uuid, descriptor.handle)
                            for descriptor in characteristic.descriptors
                        ],
                    )
                )
            result.append(
                ServiceInfo(
                    uuid=service.uuid,
                    description=service.description or service.uuid,
                    handle=service.handle,
                    end_handle=service.end_handle,
                    characteristics=characteristics,
                )
            )
        return result
