from __future__ import annotations

import queue
import threading

import serial
from serial.tools import list_ports

from app.ble.models import DeviceInfo
from app.core.traffic_logger import LOG_ERROR_PREFIX, TrafficLogger
from app.transport.base import TransportWorker


class SerialWorker(TransportWorker):
    def __init__(self, traffic_logger: TrafficLogger) -> None:
        super().__init__()
        self._logger = traffic_logger
        self._commands: queue.Queue[tuple] = queue.Queue()
        self._stop_event = threading.Event()
        self._serial: serial.Serial | None = None
        self._port_descriptions: dict[str, str] = {}

    def run(self) -> None:
        self.ready.emit()
        try:
            while not self._stop_event.is_set():
                self._read_available()
                try:
                    command = self._commands.get(timeout=0.02)
                except queue.Empty:
                    continue
                self._handle_command(command)
        finally:
            self._close_serial()

    def stop(self) -> None:
        self._stop_event.set()
        self._commands.put(("stop",))

    def refresh_ports(self) -> None:
        self._commands.put(("refresh",))

    def start_scan(self) -> None:
        self.refresh_ports()

    def connect_device(self, address: str, options: dict | None = None) -> None:
        self._commands.put(("connect", address, options or {}))

    def disconnect_device(self) -> None:
        self._commands.put(("disconnect",))

    def write(self, characteristic: str, data: bytes, response: bool) -> None:
        self._commands.put(("write", characteristic, data, response))

    def _handle_command(self, command: tuple) -> None:
        action = command[0]
        if action == "refresh":
            self._refresh_ports()
        elif action == "connect":
            self._connect(command[1], command[2])
        elif action == "disconnect":
            self._disconnect()
        elif action == "write":
            self._write(command[2])
        elif action == "stop":
            self._close_serial()

    def _refresh_ports(self) -> None:
        self.scanning_changed.emit(True)
        try:
            ports = list_ports.comports()
            self._port_descriptions = {
                port.device: port.description or port.product or port.device for port in ports
            }
            devices = [
                DeviceInfo(
                    address=port.device,
                    name=self._port_descriptions[port.device],
                    rssi=None,
                )
                for port in ports
            ]
            self.devices_updated.emit(devices)
        except Exception as exc:
            self.error.emit(f"获取串口列表失败：{exc}")
        finally:
            self.scanning_changed.emit(False)
            self.scan_finished.emit()

    def _connect(self, address: str, options: dict) -> None:
        if self._serial is not None and self._serial.is_open:
            return
        self.connection_busy.emit(True)
        try:
            self._close_serial()
            self._serial = serial.Serial(
                port=address,
                baudrate=int(options.get("baudrate", 115200)),
                bytesize=int(options.get("bytesize", 8)),
                parity=str(options.get("parity", "N")),
                stopbits=float(options.get("stopbits", 1)),
                timeout=0.05,
                write_timeout=1.0,
            )
            self._serial.reset_input_buffer()
            description = self._port_descriptions.get(address, address)
            self.connected.emit(True, address, description)
        except Exception as exc:
            self._close_serial()
            self.error.emit(f"打开串口失败：{exc}")
        finally:
            self.connection_busy.emit(False)

    def _disconnect(self) -> None:
        was_open = self._serial is not None
        self._close_serial()
        if was_open:
            self.connected.emit(False, "", "")

    def _write(self, data: bytes) -> None:
        if self._serial is None or not self._serial.is_open:
            self.error.emit("串口尚未打开")
            return
        try:
            remaining = memoryview(data)
            while remaining:
                written = self._serial.write(remaining)
                if written <= 0:
                    raise OSError("串口未写入数据")
                remaining = remaining[written:]
            self._serial.flush()
            self._log_traffic("TX", "SERIAL", data, "write")
            self.write_result.emit("SERIAL", True, f"已发送 {len(data)} 字节", data)
        except Exception as exc:
            self.error.emit(f"串口发送失败：{exc}")

    def _read_available(self) -> None:
        if self._serial is None or not self._serial.is_open:
            return
        try:
            waiting = self._serial.in_waiting
            if waiting:
                data = bytes(self._serial.read(waiting))
                if data:
                    self._log_traffic("RX", "SERIAL", data, "read")
                    self.value_updated.emit("SERIAL", data, "serial")
        except Exception as exc:
            self.error.emit(f"串口接收失败：{exc}")
            self._disconnect()

    def _log_traffic(self, direction: str, characteristic: str, data: bytes, operation: str) -> None:
        error = self._logger.log(direction, characteristic, data, operation)
        if error:
            self.error.emit(f"{LOG_ERROR_PREFIX}{error}")

    def _close_serial(self) -> None:
        serial_port, self._serial = self._serial, None
        if serial_port is not None:
            try:
                serial_port.close()
            except Exception:
                pass
