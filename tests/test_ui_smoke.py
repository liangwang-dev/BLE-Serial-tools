from __future__ import annotations

import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from PySide6.QtCore import QEvent, QEventLoop, QPoint, QTimer, Qt, QUrl
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QVBoxLayout, QWidget

from app.ble.models import CharacteristicInfo, DeviceInfo, ServiceInfo
from app.ble.radio import RADIO_HINTS, RADIO_MISSING, RADIO_OFF, RADIO_ON, RadioWatcher
from app.config import resource_dir
from app.core.network_utils import LocalAddressInfo
from app.core.settings_store import SettingsStore
from app.core.traffic_logger import TrafficLogger
from app.ui.main_window import BLUETOOTH_SETTINGS_URL, MainWindow, ROLE_ADDRESS
from app.ui.widgets import DeviceCard, FittingScrollArea, ToggleSwitch


def knob_on_the_right(switch: ToggleSwitch) -> bool:
    """按像素判断滑块画在右侧（开）还是左侧（关）。"""
    image = switch.grab().toImage()
    ratio = image.devicePixelRatio()
    row = int(switch.height() / 2 * ratio)
    white = QColor("#ffffff")
    return image.pixelColor(int(31 * ratio), row) == white and image.pixelColor(int(13 * ratio), row) != white


class PaintCountingSwitch(ToggleSwitch):
    """记下自己被重绘了几次。grab() 是当场重画，测不出“有没有主动要求重绘”，所以要数真实的绘制事件。"""

    paints = 0

    def paintEvent(self, event) -> None:
        PaintCountingSwitch.paints += 1
        super().paintEvent(event)


class EchoServer(threading.Thread):
    """后台线程中的 TCP 回显服务，用于端到端冒烟测试。"""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self.received = b""
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.port = self._socket.getsockname()[1]

    def run(self) -> None:
        self._socket.settimeout(0.2)
        while True:
            try:
                conn, _ = self._socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with conn:
                conn.settimeout(0.2)
                while True:
                    try:
                        chunk = conn.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not chunk:
                        break
                    self.received += chunk
                    try:
                        conn.sendall(chunk)
                    except OSError:
                        break

    def close(self) -> None:
        self._socket.close()


class MainWindowSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        # 连接成功会把地址历史写进程序目录下的设置文件，测试里改到临时目录，不碰真实的那一份
        self._settings_dir = tempfile.TemporaryDirectory()
        patcher = patch("app.ui.main_window.application_dir", return_value=Path(self._settings_dir.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._settings_dir.cleanup)

    @property
    def settings_file(self) -> Path:
        return Path(self._settings_dir.name) / "settings.json"

    def _wait_until(self, predicate, timeout_ms: int = 5000) -> bool:
        loop = QEventLoop()
        timer = QTimer()
        timer.timeout.connect(lambda: loop.quit() if predicate() else None)
        timer.start(20)
        QTimer.singleShot(timeout_ms, loop.quit)
        loop.exec()
        timer.stop()
        return bool(predicate())

    def _open_tcp_server(self, window: MainWindow) -> list:
        """切到 TCP 服务端并模拟两个客户端接入，返回两张客户端卡片。"""
        window.show()
        self._wait_until(lambda: window._network_ready)
        window._switch_mode("network")
        window.protocol_combo.setCurrentIndex(1)
        window._network_worker.connected.emit(True, "0.0.0.0:8080", "TCP 服务端")
        window._network_worker.devices_updated.emit([
            DeviceInfo("192.168.1.21:5000", "192.168.1.21:5000"),
            DeviceInfo("192.168.1.22:5000", "192.168.1.22:5000"),
        ])
        return [window.device_list.itemWidget(window.device_list.item(row)) for row in range(2)]

    def _click_row(self, window: MainWindow, row: int) -> None:
        # 点在卡片的左侧留白上，避开可选中文字的地址标签
        rect = window.device_list.visualItemRect(window.device_list.item(row))
        QTest.mouseClick(window.device_list.viewport(), Qt.LeftButton, pos=QPoint(rect.left() + 6, rect.center().y()))
        self.app.processEvents()

    def test_window_builds_and_worker_becomes_ready(self) -> None:
        window = MainWindow()
        try:
            window.show()
            loop = QEventLoop()
            QTimer.singleShot(200, loop.quit)
            loop.exec()
            self.assertTrue(window._ble_ready)
            self.assertFalse(window.log_toggle.isChecked())
            self.assertIsInstance(window.log_toggle, ToggleSwitch)
            self.assertIsInstance(window.response_checkbox, ToggleSwitch)
            self.assertTrue(window.response_checkbox.isChecked())
            self.assertAlmostEqual(window.response_checkbox._knob_position, 1.0)
            window.response_checkbox.click()
            self.assertFalse(window.response_checkbox.isChecked())
            animation_loop = QEventLoop()
            QTimer.singleShot(250, animation_loop.quit)
            animation_loop.exec()
            self.assertAlmostEqual(window.response_checkbox._knob_position, 0.0)
            window.response_checkbox.click()
            animation_loop = QEventLoop()
            QTimer.singleShot(250, animation_loop.quit)
            animation_loop.exec()
            self.assertTrue(window.response_checkbox.isChecked())
            self.assertAlmostEqual(window.response_checkbox._knob_position, 1.0)
            self.assertTrue(window.scan_button.isEnabled())
            self.assertEqual(window.service_tree.headerItem().text(0), "特征 / UUID")
        finally:
            window.close()
            self.app.processEvents()

    def test_each_scan_replaces_previous_devices(self) -> None:
        window = MainWindow()
        try:
            loop = QEventLoop()
            QTimer.singleShot(200, loop.quit)
            loop.exec()
            window._ble_worker.scanning_changed.emit(True)
            window._ble_worker.devices_updated.emit([
                DeviceInfo("AA:BB:CC:DD:EE:01", "Sensor A", -50),
                DeviceInfo("AA:BB:CC:DD:EE:01", "Sensor A", -52),
            ])
            window._ble_worker.scanning_changed.emit(False)
            self.assertEqual(set(window._devices), {"AA:BB:CC:DD:EE:01"})

            window._ble_worker.scanning_changed.emit(True)
            self.assertEqual(window._devices, {})
            window._ble_worker.devices_updated.emit([
                DeviceInfo("AA:BB:CC:DD:EE:02", "Sensor B", -60),
            ])
            window._ble_worker.scanning_changed.emit(False)
            self.assertEqual(set(window._devices), {"AA:BB:CC:DD:EE:02"})
            self.assertEqual(window.device_list.count(), 1)
        finally:
            window.close()
            self.app.processEvents()

    @staticmethod
    def _addresses(window: MainWindow) -> list[str]:
        return [window.device_list.item(row).data(ROLE_ADDRESS) for row in range(window.device_list.count())]

    def test_scan_updates_devices_without_rebuilding_the_list(self) -> None:
        # 扫描时每个广播包都会刷新列表：每次都整表重建的话界面会被占满，滚动位置和选中项也保不住
        window = MainWindow()
        try:
            window.show()
            devices = [DeviceInfo(f"AA:{index:02d}", f"Sensor {index}", -50 - index) for index in range(30)]
            window._ble_worker.scanning_changed.emit(True)
            window._ble_worker.devices_updated.emit(devices)
            window.device_list.setCurrentRow(3)
            scroll = window.device_list.verticalScrollBar()
            scroll.setValue(scroll.maximum())
            QTest.qWait(50)
            scrolled = scroll.value()
            item = window.device_list.item(0)
            card = window.device_list.itemWidget(item)

            # 下一个广播包：有一台信号变了，又发现了一台新的
            changed = list(devices)
            changed[5] = DeviceInfo(devices[5].address, "Sensor 5", -30)
            window._ble_worker.devices_updated.emit([*changed, DeviceInfo("BB:99", "New", -70)])
            self.assertIs(window.device_list.item(0), item)
            self.assertIs(window.device_list.itemWidget(item), card)
            # 扫描期间按发现的先后排列，新发现的排在末尾，列表不会在鼠标底下跳动
            self.assertEqual(self._addresses(window), [device.address for device in devices] + ["BB:99"])
            updated = window.device_list.itemWidget(window.device_list.item(5))
            self.assertEqual(updated.findChild(QLabel, "deviceSignal").text(), "-30 dBm")
            self.assertEqual(window._selected_device.address, devices[3].address)
            self.assertEqual(scroll.value(), scrolled)

            # 扫描结束后按信号强度排一次，选中项跟着走
            window._ble_worker.scanning_changed.emit(False)
            self.assertEqual(self._addresses(window)[:3], [devices[5].address, devices[0].address, devices[1].address])
            self.assertEqual(window._selected_device.address, devices[3].address)
        finally:
            window.close()
            self.app.processEvents()

    def _settle_radio(self, window: MainWindow) -> None:
        """等后台线程报告一次真实的电脑蓝牙状态，之后测试里设置的状态才不会被它覆盖。"""
        self._wait_until(lambda: window._ble_ready and window._radio_state is not None)

    def test_radio_warning_shows_only_in_ble_mode_when_bluetooth_unavailable(self) -> None:
        window = MainWindow()
        try:
            window.show()
            self._settle_radio(window)
            window._on_radio_state(RADIO_ON)
            self.assertTrue(window.radio_warning.isHidden())

            window._on_radio_state(RADIO_OFF)
            self.assertFalse(window.radio_warning.isHidden())
            self.assertIn("电脑蓝牙未开启", window.radio_warning.text())
            self.assertIn(BLUETOOTH_SETTINGS_URL, window.radio_warning.text())
            self.assertEqual(window.statusBar().currentMessage(), RADIO_HINTS[RADIO_OFF])
            # 使用过程中才关掉蓝牙时留一条记录
            self.assertIn("电脑蓝牙未开启", window.console.toPlainText())

            window._on_radio_state(RADIO_MISSING)
            self.assertIn("未检测到蓝牙适配器", window.radio_warning.text())
            self.assertNotIn(BLUETOOTH_SETTINGS_URL, window.radio_warning.text())

            window._switch_mode("serial")
            self.assertTrue(window.radio_warning.isHidden())
            window._switch_mode("ble")
            self.assertFalse(window.radio_warning.isHidden())
            self.assertEqual(window.statusBar().currentMessage(), RADIO_HINTS[RADIO_MISSING])

            # 打开蓝牙后提示条自动消失
            window._on_radio_state(RADIO_ON)
            self.assertTrue(window.radio_warning.isHidden())
            self.assertIn("电脑蓝牙已开启", window.console.toPlainText())
        finally:
            window.close()
            self.app.processEvents()

    def test_radio_warning_link_opens_bluetooth_settings(self) -> None:
        window = MainWindow()
        try:
            window.show()
            self._settle_radio(window)
            window._on_radio_state(RADIO_OFF)
            with patch("app.ui.main_window.QDesktopServices.openUrl") as open_url:
                window.radio_warning.linkActivated.emit(BLUETOOTH_SETTINGS_URL)
            open_url.assert_called_once_with(QUrl("ms-settings:bluetooth"))
        finally:
            window.close()
            self.app.processEvents()

    def test_scan_is_blocked_when_bluetooth_is_off(self) -> None:
        # 启动时电脑蓝牙就是关着的：提示条直接出现，点“开始扫描”不会真的去扫描
        with patch.object(RadioWatcher, "state", AsyncMock(return_value=RADIO_OFF)):
            window = MainWindow()
            try:
                window.show()
                self._settle_radio(window)
                self.assertEqual(window._radio_state, RADIO_OFF)
                self.assertFalse(window.radio_warning.isHidden())

                QTest.mouseClick(window.scan_button, Qt.LeftButton)
                self._wait_until(lambda: "无法扫描" in window.console.toPlainText())
                self.assertTrue(self._wait_until(lambda: window.scan_button.isEnabled()))
                self.assertEqual(window.scan_button.text(), "开始扫描")

                console = window.console.toPlainText()
                self.assertIn("无法扫描：电脑蓝牙未开启", console)
                # 没有真正扫描，所以不能提示“扫描完成，未发现设备”
                self.assertNotIn("未发现蓝牙设备", console)
                self.assertNotIn("扫描完成", window.statusBar().currentMessage())
            finally:
                window.close()
                self.app.processEvents()

    def _wait_for_network(self, window: MainWindow) -> None:
        """切到网络模式，并等后台报告完本机地址，之后的测试才不会被它干扰。"""
        self.assertTrue(self._wait_until(lambda: window._network_ready))
        window._switch_mode("network")
        self.assertTrue(self._wait_until(
            lambda: not window.local_ip_label.text().startswith("本机 IP：检测中")
        ))

    @staticmethod
    def _items(combo) -> list[str]:
        return [combo.itemText(index) for index in range(combo.count())]

    @staticmethod
    def _report_write_result(window: MainWindow):
        """定时发送测试用的后台替身：每写完一次就回报结果，界面才会发下一条。"""
        def write(target, data, _response):
            window._ble_worker.write_result.emit(target, True, "ok", data)

        return write

    def test_append_newline_option(self) -> None:
        window = MainWindow()
        try:
            self._wait_until(lambda: window._ble_ready)
            window.write_characteristic.addItem("UART", "char-1")
            window._connected_device = DeviceInfo("AA:BB", "Sensor")
            window.data_format.setCurrentText("UTF-8 文本")
            window.send_input.setPlainText("AT")
            with patch.object(window._ble_worker, "write") as write:
                window._send_data()
                write.assert_called_with("char-1", b"AT", True)

                # 文本和十六进制都会在末尾加上回车换行
                window.append_newline.setChecked(True)
                window._send_data()
                write.assert_called_with("char-1", b"AT\r\n", True)
                window.data_format.setCurrentText("十六进制")
                window.send_input.setPlainText("AA BB")
                window._send_data()
                write.assert_called_with("char-1", b"\xaa\xbb\r\n", True)

                # 内容为空时只发送回车换行
                window.send_input.clear()
                window._send_data()
                write.assert_called_with("char-1", b"\r\n", True)
            self.assertEqual(write.call_count, 4)

            # 追加的部分也算在上限里，提示里要说明
            window.data_format.setCurrentText("UTF-8 文本")
            window.send_input.setPlainText("x" * 512)
            with patch("app.ui.main_window.QMessageBox.warning") as warning:
                window._send_data()
            warning.assert_called_once()
            self.assertIn("512", warning.call_args.args[-1])
            self.assertIn("\\r\\n", warning.call_args.args[-1])
        finally:
            window.close()
            self.app.processEvents()

    def test_auto_send_repeats_until_stopped(self) -> None:
        window = MainWindow()
        try:
            window.show()
            self._wait_until(lambda: window._ble_ready)
            window.write_characteristic.addItem("UART", "char-1")
            # 没连接时不能开启定时发送
            self.assertFalse(window.auto_send.isEnabled())
            window._ble_worker.connected.emit(True, "AA:BB", "Sensor")
            self.assertTrue(window.auto_send.isEnabled())

            window.auto_send_interval.setValue(50)
            window.data_format.setCurrentText("UTF-8 文本")
            window.send_input.setPlainText("x")
            with patch.object(window._ble_worker, "write", side_effect=self._report_write_result(window)) as write:
                window.auto_send.setChecked(True)
                self.assertEqual(window._auto_send_timer.interval(), 50)
                self.assertEqual(window.send_button.text(), "停止循环发送")
                self.assertEqual(window.send_button.isEnabled(), True)
                self.assertIn("已开始定时发送：每 50 ms 一次", window.console.toPlainText())
                self.assertTrue(self._wait_until(lambda: write.call_count >= 3))
                self.assertEqual(int(window.tx_count.text().split()[-1]), write.call_count)

                # 发送途中改间隔即时生效
                window.auto_send_interval.setValue(200)
                self.assertEqual(window._auto_send_timer.interval(), 200)

                # 上一条还没发完时跳过这一次，不让发送请求堆积
                window._send_pending = True
                sent_before = write.call_count
                QTest.qWait(450)
                self.assertEqual(write.call_count, sent_before)
                self.assertEqual(window.send_button.text(), "停止循环发送")  # 这期间仍然可以停止
                window._send_pending = False
                self.assertTrue(self._wait_until(lambda: write.call_count > sent_before))

                # 再点一次发送按钮就是停止
                QTest.mouseClick(window.send_button, Qt.LeftButton)
                self.assertFalse(window._auto_send_timer.isActive())
                self.assertFalse(window.auto_send.isChecked())
                self.assertEqual(window.send_button.text(), "发送数据")
                self.assertIn("已停止定时发送", window.console.toPlainText())

            # 断开连接后自动停止，并且不会留到下一次连接
            with patch.object(window._ble_worker, "write"):
                window.auto_send.setChecked(True)
                self.assertTrue(window._auto_send_timer.isActive())
                window._ble_worker.connected.emit(False, "", "")
                self.assertFalse(window._auto_send_timer.isActive())
                self.assertFalse(window.auto_send.isChecked())
                self.assertFalse(window.auto_send.isEnabled())
        finally:
            window.close()
            self.app.processEvents()

    def test_auto_send_stops_when_content_becomes_invalid(self) -> None:
        window = MainWindow()
        try:
            window.show()
            self._wait_until(lambda: window._ble_ready)
            window.write_characteristic.addItem("UART", "char-1")
            window._ble_worker.connected.emit(True, "AA:BB", "Sensor")
            window.auto_send_interval.setValue(50)
            window.data_format.setCurrentText("UTF-8 文本")
            window.send_input.setPlainText("x")
            with patch.object(
                window._ble_worker, "write", side_effect=self._report_write_result(window)
            ) as write, patch("app.ui.main_window.QMessageBox.warning") as warning:
                window.auto_send.setChecked(True)
                self.assertTrue(self._wait_until(lambda: write.call_count >= 2))
                window.send_input.clear()  # 定时发送途中内容被清空
                self.assertTrue(self._wait_until(lambda: warning.call_count))
                # 提示一次后就停下，不会每到点再弹一次
                QTest.qWait(250)
                self.assertEqual(warning.call_count, 1)
            self.assertFalse(window._auto_send_timer.isActive())
            self.assertFalse(window.auto_send.isChecked())
        finally:
            window.close()
            self.app.processEvents()

    def test_auto_send_stops_when_no_client_is_left(self) -> None:
        window = MainWindow()
        try:
            self._open_tcp_server(window)
            window.auto_send_interval.setValue(50)
            window.send_input.setPlainText("x")
            with patch.object(window._network_worker, "write"):
                window.auto_send.setChecked(True)
                self.assertTrue(window._auto_send_timer.isActive())
                window._network_worker.devices_updated.emit([])
            self.assertFalse(window._auto_send_timer.isActive())
            self.assertFalse(window.auto_send.isChecked())
        finally:
            window._network_worker.connected.emit(False, "", "")
            window.close()
            self.app.processEvents()

    def test_address_history_is_saved_and_restored(self) -> None:
        window = MainWindow()
        try:
            self._wait_for_network(window)

            def use_tcp_client(host: str, port: int) -> None:
                window.remote_host_input.setCurrentText(host)
                window.remote_port_input.setValue(port)
                window._network_worker.connected.emit(True, f"{host}:{port}", "TCP 客户端")
                window._network_worker.connected.emit(False, "", "")

            use_tcp_client("192.168.1.8", 9000)
            use_tcp_client("10.0.0.9", 9001)
            # 最近使用的排在最前面
            self.assertEqual(self._items(window.remote_host_input), ["10.0.0.9", "192.168.1.8"])
            use_tcp_client("192.168.1.8", 9000)
            self.assertEqual(self._items(window.remote_host_input), ["192.168.1.8", "10.0.0.9"])
            # 调整顺序不能改动输入框里的地址
            self.assertEqual(window.remote_host_input.currentText(), "192.168.1.8")
            for index in range(12):
                use_tcp_client(f"10.1.{index}.1", 7000 + index)
            # 每个下拉框最多记住 10 个，最久没用的先被挤掉
            self.assertEqual(window.remote_host_input.count(), 10)
            self.assertEqual(self._items(window.remote_host_input)[0], "10.1.11.1")
            self.assertNotIn("192.168.1.8", self._items(window.remote_host_input))

            window.protocol_combo.setCurrentIndex(1)
            window.listen_address_input.setCurrentText("127.0.0.1")
            window.listen_port_input.setValue(9100)
            window._network_worker.connected.emit(True, "127.0.0.1:9100", "TCP 服务端")
            window._network_worker.connected.emit(False, "", "")

            window.protocol_combo.setCurrentIndex(2)
            window.udp_bind_address_input.setCurrentText("127.0.0.1")
            window.udp_bind_port_input.setValue(9200)
            window.udp_target_host_input.setCurrentText("192.168.1.9")
            window.udp_target_port_input.setValue(9201)
            window._network_worker.connected.emit(True, "127.0.0.1:9200", "UDP")
            window._network_worker.connected.emit(False, "", "")
        finally:
            window.close()
            self.app.processEvents()

        saved = json.loads(self.settings_file.read_text(encoding="utf-8"))["network"]
        self.assertEqual(saved["history"]["remote_host"][0], "10.1.11.1")
        # 自动检测到的本机地址不进历史，下次启动会重新检测；手动填写的才会
        self.assertEqual(saved["history"]["listen_address"], ["127.0.0.1"])
        self.assertEqual(saved["history"]["udp_bind_address"], ["127.0.0.1"])
        self.assertEqual(saved["history"]["udp_target_host"], ["192.168.1.9"])
        self.assertEqual(
            saved["last"],
            {
                "tcp_client": {"protocol": "tcp_client", "host": "10.1.11.1", "port": 7011},
                "tcp_server": {"protocol": "tcp_server", "host": "127.0.0.1", "port": 9100},
                "udp": {
                    "protocol": "udp", "host": "127.0.0.1", "port": 9200,
                    "target_host": "192.168.1.9", "target_port": 9201,
                },
            },
        )

        # 下次启动：历史和上次用的地址都回来了
        restored = MainWindow()
        try:
            self._wait_for_network(restored)  # 回环地址不在检测列表里，但不能因此被改掉
            self.assertEqual(self._items(restored.remote_host_input)[0], "10.1.11.1")
            self.assertEqual(restored.remote_host_input.count(), 10)
            self.assertEqual(
                restored._network_options(), {"protocol": "tcp_client", "host": "10.1.11.1", "port": 7011}
            )
            restored.protocol_combo.setCurrentIndex(1)
            self.assertEqual(
                restored._network_options(), {"protocol": "tcp_server", "host": "127.0.0.1", "port": 9100}
            )
            self.assertIn("127.0.0.1", self._items(restored.listen_address_input))
            restored.protocol_combo.setCurrentIndex(2)
            self.assertEqual(
                restored._network_options(),
                {
                    "protocol": "udp", "host": "127.0.0.1", "port": 9200,
                    "target_host": "192.168.1.9", "target_port": 9201,
                },
            )
        finally:
            restored.close()
            self.app.processEvents()

    def test_stale_bind_address_falls_back_unless_the_user_changed_it(self) -> None:
        # 上次绑定在一块现在已经不存在的网卡地址上
        self.settings_file.write_text(json.dumps({"network": {"history": {}, "last": {
            "tcp_server": {"protocol": "tcp_server", "host": "192.0.2.10", "port": 9100},
        }}}), encoding="utf-8")

        window = MainWindow()
        try:
            self.assertEqual(window.listen_address_input.currentText(), "192.0.2.10")
            # 用户在检测完成前改过地址：以用户为准
            window.listen_address_input.setCurrentText("127.0.0.1")
            window._on_local_addresses(["192.168.1.20"])
            self.assertEqual(window.listen_address_input.currentText(), "127.0.0.1")
        finally:
            window.close()
            self.app.processEvents()

        window = MainWindow()
        try:
            # 用户没改过：退回监听全部地址，并说明原因
            window._on_local_addresses(["192.168.1.20"])
            self.assertEqual(window.listen_address_input.currentText(), "0.0.0.0")
            self.assertIn("192.0.2.10 已不是本机地址", window.statusBar().currentMessage())
        finally:
            window.close()
            self.app.processEvents()

    def test_unwritable_settings_are_reported_once(self) -> None:
        window = MainWindow()
        try:
            self._wait_for_network(window)
            window.remote_host_input.setCurrentText("192.168.1.8")
            with patch.object(SettingsStore, "set", return_value=False):
                for port in (9000, 9001):
                    window.remote_port_input.setValue(port)
                    window._network_worker.connected.emit(True, f"192.168.1.8:{port}", "TCP 客户端")
                    window._network_worker.connected.emit(False, "", "")
            self.assertEqual(window.console.toPlainText().count("地址历史无法保存"), 1)
            # 写不进文件不影响本次使用：下拉框里照样记得
            self.assertEqual(window.remote_host_input.count(), 1)
        finally:
            window.close()
            self.app.processEvents()

    def test_logging_failure_turns_the_switch_off_visually(self) -> None:
        # 日志文件建不出来：开关改回关闭时滑块也要回去，不能留下“轨道是关的、滑块在开的位置”
        window = MainWindow()
        try:
            window.show()
            with patch.object(TrafficLogger, "set_enabled", side_effect=OSError("denied")), patch(
                "app.ui.main_window.QMessageBox.warning"
            ) as warning:
                window.log_toggle.setChecked(True)
            warning.assert_called_once()
            self.assertFalse(window.log_toggle.isChecked())
            QTest.qWait(250)
            self.assertFalse(knob_on_the_right(window.log_toggle))
        finally:
            window.close()
            self.app.processEvents()

    def test_right_column_never_overlaps(self) -> None:
        # 右侧这一列在默认窗口高度下刚好放满：给发送面板加控件时很容易又放不下，控件会叠在一起。
        # 控件的内边距和边框来自样式表，所以这里要按真实的样式来量
        window = MainWindow()
        self.app.setStyleSheet((resource_dir() / "resources" / "styles.qss").read_text(encoding="utf-8"))
        try:
            window.show()
            scroll = window.findChild(FittingScrollArea)
            for mode in ("ble", "serial"):
                if window._mode != mode:
                    window._switch_mode(mode)
                for width, height in ((1280, 800), (1080, 680)):
                    with self.subTest(mode=mode, size=(width, height)):
                        window.resize(width, height)
                        QTest.qWait(300)
                        self.assertFalse(scroll.horizontalScrollBar().isVisible())
                        if height == 800:
                            # 默认尺寸下不该出现滚动条；缩到最小时 BLE 模式放不下，改成可以滚动
                            self.assertFalse(scroll.verticalScrollBar().isVisible())
                        layout = window.data_panel.layout()
                        for index in range(layout.count()):
                            panel = layout.itemAt(index).widget()
                            self.assertGreaterEqual(panel.height(), panel.minimumSizeHint().height())
                            self.assertLessEqual(panel.geometry().bottom(), window.data_panel.height())
        finally:
            window.close()
            self.app.processEvents()
            self.app.setStyleSheet("")

    def test_switch_to_serial_mode(self) -> None:
        window = MainWindow()
        try:
            window.show()
            loop = QEventLoop()
            QTimer.singleShot(200, loop.quit)
            loop.exec()
            window._serial_ready = False
            window.rx_count.setText("RX  3")
            window.service_count.setText("旧状态")
            window._switch_mode("serial")
            self.assertEqual(window._mode, "serial")
            self.assertIs(window._worker, window._serial_worker)
            self.assertEqual(window.rx_count.text(), "RX  0")
            self.assertEqual(window.service_count.text(), "连接后自动显示")
            self.assertTrue(window.serial_config_panel.isVisible())
            self.assertFalse(window.service_tree.isVisible())
            self.assertFalse(window.response_checkbox.isVisible())
            self.assertIs(window.console_panel.parent(), window.gatt_panel)
            self.assertIs(window.status_panel.parent(), window.data_panel)
            self.assertEqual(window.connect_button.text(), "打开串口")
            self.assertEqual(window.connection_avatar.text(), "COM")
            window._serial_worker.devices_updated.emit([
                DeviceInfo("COM3", "USB-SERIAL CH340", None),
            ])
            card = window.device_list.itemWidget(window.device_list.item(0))
            signal_label = card.findChild(QLabel, "deviceSignal")
            self.assertEqual(signal_label.text(), "串口")
            self.assertEqual(card.findChild(QLabel, "deviceAddress").text(), "COM3")
            window._serial_ready = True
            window.device_list.setCurrentRow(0)
            window._update_controls()
            self.assertEqual(window._selected_device.address, "COM3")
            self.assertTrue(window.connect_button.isEnabled())
            self.assertEqual(window._serial_options()["baudrate"], 115200)
            window._switch_mode("ble")
            self.assertIs(window.console_panel.parent(), window.data_panel)
            self.assertIs(window.status_panel.parent(), window.gatt_panel)
            self.assertTrue(window.service_tree.isVisible())
            self.assertFalse(window.status_panel.isVisible())
        finally:
            window.close()
            self.app.processEvents()

    def test_switch_to_network_modes(self) -> None:
        window = MainWindow()
        try:
            window.show()
            self.assertTrue(self._wait_until(lambda: window._network_ready))
            window._switch_mode("network")
            self.assertEqual(window._mode, "tcp_client")
            self.assertIs(window._worker, window._network_worker)
            self.assertTrue(window.network_mode_button.isChecked())
            self.assertFalse(window.serial_mode_button.isChecked())
            self.assertTrue(window.network_config_panel.isVisible())
            self.assertTrue(window.status_panel.isVisible())
            self.assertFalse(window.scan_button.isVisible())
            self.assertFalse(window.response_checkbox.isVisible())
            self.assertIs(window.console_panel.parent(), window.gatt_panel)
            self.assertEqual(window.connect_button.text(), "连接")
            # 网络模式不需要先在列表里选择，配置好地址即可连接
            self.assertTrue(window.connect_button.isEnabled())
            self.assertEqual(window.status_peer_label.text(), "未连接")

            window.protocol_combo.setCurrentIndex(1)
            self.assertEqual(window._mode, "tcp_server")
            self.assertEqual(window.network_pages.currentIndex(), 1)
            self.assertEqual(window.connect_button.text(), "开始监听")
            self.assertEqual(window.connection_avatar.text(), "TCP")
            self.assertEqual(window.list_title.text(), "已接入的客户端")
            self.assertEqual(window.status_title.text(), "网络状态")

            window.protocol_combo.setCurrentIndex(2)
            self.assertEqual(window._mode, "udp")
            self.assertEqual(window.network_pages.currentIndex(), 2)
            self.assertEqual(window.connect_button.text(), "打开端口")
            self.assertEqual(window.connection_avatar.text(), "UDP")
            self.assertEqual(window.status_peer_label.text(), "端口未打开")
            self.assertFalse(window.send_button.isEnabled())

            # 无效的绑定地址在发起连接前就被拦下
            window.udp_bind_address_input.setCurrentText("not-an-ip")
            with patch("app.ui.main_window.QMessageBox.warning") as warning:
                window._toggle_connection()
            warning.assert_called_once()
            self.assertIn("绑定地址无效", warning.call_args.args[-1])
            self.assertIsNone(window._connected_device)
            self.assertFalse(window._connecting)

            window._switch_mode("serial")
            self.assertFalse(window.network_config_panel.isVisible())
            window._switch_mode("network")
            self.assertEqual(window._mode, "udp")
        finally:
            window.close()
            self.app.processEvents()

    def test_network_options_and_peer_cards(self) -> None:
        window = MainWindow()
        try:
            self._wait_until(lambda: window._network_ready)
            window._switch_mode("network")
            with patch("app.ui.main_window.QMessageBox.warning") as warning:
                window._toggle_connection()
            warning.assert_called_once()
            self.assertIn("请输入远程地址", warning.call_args.args[-1])
            self.assertEqual(window.remote_host_input.count(), 0)

            window.remote_host_input.setCurrentText(" 192.168.1.8 ")
            window.remote_port_input.setValue(9000)
            self.assertEqual(
                window._network_options(),
                {"protocol": "tcp_client", "host": "192.168.1.8", "port": 9000},
            )
            # 发起连接不记忆地址，连接成功后才留在下拉框里
            with patch.object(window._network_worker, "connect_device"):
                window._toggle_connection()
            self.assertEqual(window.remote_host_input.count(), 0)
            window._network_worker.connected.emit(True, "192.168.1.8:9000", "TCP 客户端")
            window._network_worker.connection_busy.emit(False)
            self.assertEqual(window.remote_host_input.itemText(0), "192.168.1.8")
            window._network_worker.connected.emit(False, "", "")

            window.protocol_combo.setCurrentIndex(1)
            window.listen_address_input.setCurrentText("")
            window.listen_port_input.setValue(9001)
            self.assertEqual(
                window._network_options(),
                {"protocol": "tcp_server", "host": "0.0.0.0", "port": 9001},
            )

            window.protocol_combo.setCurrentIndex(2)
            window.udp_bind_address_input.setCurrentText("127.0.0.1")
            window.udp_bind_port_input.setValue(9002)
            window.udp_target_host_input.setCurrentText("192.168.1.9")
            window.udp_target_port_input.setValue(9003)
            self.assertEqual(
                window._network_options(),
                {
                    "protocol": "udp", "host": "127.0.0.1", "port": 9002,
                    "target_host": "192.168.1.9", "target_port": 9003,
                },
            )
            window.udp_target_host_input.setCurrentText("")
            options = window._network_options()
            self.assertEqual((options["target_host"], options["target_port"]), ("", 0))

            window._on_local_addresses(["192.168.1.20", "10.0.0.5"])
            self.assertEqual(window.listen_address_input.itemText(0), "0.0.0.0")
            self.assertEqual(window.listen_address_input.itemText(1), "192.168.1.20")
            self.assertEqual(window.listen_address_input.currentText(), "")
            self.assertEqual(window.udp_bind_address_input.currentText(), "127.0.0.1")
            self.assertIn("192.168.1.20", window.local_ip_label.text())

            # 手动填写过的地址在刷新后保留；上一轮检测到、现在已失效的地址不保留
            window.listen_address_input.addItem("10.9.9.9")
            window._on_local_addresses(["192.168.1.21"])
            self.assertEqual(
                [window.listen_address_input.itemText(index) for index in range(window.listen_address_input.count())],
                ["0.0.0.0", "192.168.1.21", "10.9.9.9"],
            )

            # 对端列表：第二行显示对端类型，右下角显示协议
            window._network_worker.devices_updated.emit([DeviceInfo("192.168.1.9:5000", "192.168.1.9:5000")])
            card = window.device_list.itemWidget(window.device_list.item(0))
            self.assertEqual(card.findChild(QLabel, "deviceName").text(), "192.168.1.9:5000")
            self.assertEqual(card.findChild(QLabel, "deviceAddress").text(), "UDP 对端")
            self.assertEqual(card.findChild(QLabel, "deviceSignal").text(), "UDP")
            self.assertEqual(window.device_count.text(), "1 个")
        finally:
            window.close()
            self.app.processEvents()

    def test_local_ip_ui_prioritizes_primary_and_hides_virtual_adapters(self) -> None:
        window = MainWindow()
        try:
            self._wait_for_network(window)
            infos = [
                LocalAddressInfo(
                    "192.168.181.1", "VMware Network Adapter VMnet1",
                    "VMware Virtual Ethernet Adapter for VMnet1", "已连接", is_virtual=True,
                ),
                LocalAddressInfo(
                    "192.168.1.101", "WLAN", "Intel(R) Wi-Fi 6 AX201 160MHz", "已连接",
                    is_primary=True,
                ),
                LocalAddressInfo("192.168.10.5", "以太网", "Realtek PCIe GbE Family Controller", "已断开", is_up=False),
            ]
            window._on_local_addresses(infos)
            self.assertIn("本机 IP：192.168.1.101（WLAN · 已连接）", window.local_ip_label.text())
            self.assertNotIn("192.168.10.5", window.local_ip_label.text())
            self.assertIn("192.168.181.1", window.local_ip_label.toolTip())
            self.assertIn("VMware", window.local_ip_label.toolTip())

            for combo in (window.listen_address_input, window.udp_bind_address_input):
                texts = self._items(combo)
                self.assertEqual(texts, ["0.0.0.0", "WLAN · 192.168.1.101 · 已连接 · 当前"])
                self.assertEqual(combo.currentText(), "0.0.0.0")
                self.assertIn("全部网卡", combo.itemData(0, Qt.ToolTipRole))
                self.assertIn("Intel(R) Wi-Fi 6", combo.itemData(1, Qt.ToolTipRole))
            self.assertEqual(window._bind_address(window.listen_address_input, "监听地址"), "0.0.0.0")

            # 选中带网卡名称的条目时，实际绑定地址仍然是纯 IP
            window.listen_address_input.setCurrentIndex(1)
            self.assertEqual(window._bind_address(window.listen_address_input, "监听地址"), "192.168.1.101")

            # 勾选“显示全部网卡”后出现虚拟网卡和已断开的网卡，当前选择保持不变
            window.show_all_adapters_toggle.setChecked(True)
            texts = self._items(window.listen_address_input)
            self.assertEqual(len(texts), 4)
            self.assertTrue(any("VMware" in text and "虚拟" in text for text in texts))
            self.assertTrue(any("以太网" in text and "已断开" in text for text in texts))
            self.assertEqual(window._bind_address(window.listen_address_input, "监听地址"), "192.168.1.101")

            window.show_all_adapters_toggle.setChecked(False)
            self.assertEqual(self._items(window.listen_address_input), ["0.0.0.0", "WLAN · 192.168.1.101 · 已连接 · 当前"])
            self.assertEqual(window._bind_address(window.listen_address_input, "监听地址"), "192.168.1.101")
        finally:
            window.close()
            self.app.processEvents()

    def test_console_follows_display_format(self) -> None:
        window = MainWindow()
        try:
            window._ble_worker.value_updated.emit("char", "你好".encode(), "notify")
            # 监视器按 HTML 渲染，连续空白会折叠成单个空格
            self.assertIn("E4 BD A0 E5 A5 BD (6 字节)", window.console.toPlainText())
            self.assertNotIn("你好", window.console.toPlainText())
            window.display_format.setCurrentText("UTF-8 文本")
            window._ble_worker.value_updated.emit("char", "你好".encode(), "notify")
            self.assertIn("你好", window.console.toPlainText())
            window.display_format.setCurrentText("十六进制 + 文本")
            window._ble_worker.write_result.emit("char", True, "ok", b"hi\r\n")
            self.assertIn("68 69 0D 0A (4 字节) | hi..", window.console.toPlainText())
            self.assertEqual(window.rx_count.text(), "RX  2")
            self.assertEqual(window.tx_count.text(), "TX  1")

            # 文本模式下，回车换行等控制字符写成转义形式，不会在渲染时丢失
            window.display_format.setCurrentText("UTF-8 文本")
            window._ble_worker.value_updated.emit("char", b"OK\r\n", "notify")
            self.assertIn("OK\\r\\n", window.console.toPlainText())
        finally:
            window.close()
            self.app.processEvents()

    def test_send_limit_depends_on_mode(self) -> None:
        window = MainWindow()
        window._connected_device = None
        try:
            self._wait_until(lambda: window._network_ready)
            window.write_characteristic.addItem("UART", "char-1")
            window._connected_device = DeviceInfo("AA:BB", "Sensor")
            window.data_format.setCurrentText("UTF-8 文本")
            window.send_input.setPlainText("x" * 600)
            with patch("app.ui.main_window.QMessageBox.warning") as warning:
                window._send_data()
            warning.assert_called_once()
            self.assertIn("512", warning.call_args.args[-1])

            window._connected_device = None
            window._switch_mode("serial")
            window._connected_device = DeviceInfo("COM3", "COM3")
            with patch.object(window._serial_worker, "write") as serial_write:
                # 串口和 TCP 一样，单次最多 64 KB
                window.send_input.setPlainText("x" * 65536)
                window._send_data()
            serial_write.assert_called_once_with("SERIAL", b"x" * 65536, False)
            with patch("app.ui.main_window.QMessageBox.warning") as warning:
                window.send_input.setPlainText("x" * 65537)
                window._send_data()
            warning.assert_called_once()
            self.assertIn("65536", warning.call_args.args[-1])

            window._connected_device = None
            window._switch_mode("network")
            window.remote_host_input.setCurrentText("10.0.0.1")
            window._connected_device = DeviceInfo("10.0.0.1:8080", "TCP 客户端")
            with patch.object(window._network_worker, "write") as write:
                window.send_input.setPlainText("x" * 600)
                window._send_data()
            write.assert_called_once_with("", b"x" * 600, False)
        finally:
            window._connected_device = None
            window.close()
            self.app.processEvents()

    def test_tcp_client_end_to_end(self) -> None:
        server = EchoServer()
        server.start()
        window = MainWindow()
        try:
            self.assertTrue(self._wait_until(lambda: window._network_ready))
            window._switch_mode("network")
            window.remote_host_input.setCurrentText("127.0.0.1")
            window.remote_port_input.setValue(server.port)
            window.data_format.setCurrentText("UTF-8 文本")
            window.display_format.setCurrentText("UTF-8 文本")
            window._toggle_connection()
            self.assertTrue(self._wait_until(lambda: window._connected_device is not None))
            self.assertEqual(window.header_status.text(), "已连接")
            self.assertEqual(window.connection_name.text(), "TCP 客户端")
            self.assertEqual(window.connection_address.text(), f"127.0.0.1:{server.port}")
            self.assertEqual(window.connect_button.text(), "断开")
            self.assertFalse(window.network_config_panel.isEnabled())
            self.assertFalse(window.ble_mode_button.isEnabled())
            self.assertIn("已连接 TCP 客户端", window.console.toPlainText())
            # 连接成功后，这次用过的地址留在下拉框里
            self.assertNotEqual(window.remote_host_input.findText("127.0.0.1"), -1)

            window.send_input.setPlainText("ping")
            window._send_data()
            self.assertTrue(self._wait_until(lambda: "RX TCP" in window.console.toPlainText()))
            self.assertEqual(server.received, b"ping")
            self.assertEqual(window.tx_count.text(), "TX  1")
            self.assertEqual(window.rx_count.text(), "RX  1")
            self.assertIn("远程 127.0.0.1", window.status_config_label.text())

            window._toggle_connection()
            self.assertTrue(self._wait_until(lambda: window._connected_device is None))
            self.assertEqual(window.header_status.text(), "未连接")
            self.assertTrue(window.ble_mode_button.isEnabled())
        finally:
            window.close()
            self.app.processEvents()
            server.close()
            server.join(2)

    def test_window_closes_before_workers_start(self) -> None:
        # 窗口刚建好就关闭时，stop() 早于后台事件循环启动，各线程仍然要能正常退出
        for _ in range(5):
            window = MainWindow()
            self.assertTrue(window.close())
            self.assertFalse(any(thread.isRunning() for thread, _worker in window._worker_threads))
            self.app.processEvents()

    def test_console_trims_old_lines_in_batches(self) -> None:
        window = MainWindow()
        try:
            with patch("app.ui.main_window.CONSOLE_SOFT_LIMIT", 40), patch(
                "app.ui.main_window.CONSOLE_KEEP_LINES", 20
            ):
                for index in range(60):
                    window._append_console(f"line {index}", "#34d399")
            # 第 41 行超过阈值时裁到 20 行，之后又追加了 19 行
            self.assertEqual(window.console.document().blockCount(), 39)
            text = window.console.toPlainText()
            self.assertIn("line 59", text)
            self.assertIn("line 21", text)
            self.assertNotIn("line 20", text)
        finally:
            window.close()
            self.app.processEvents()

    def test_tcp_server_send_target(self) -> None:
        window = MainWindow()
        try:
            cards = self._open_tcp_server(window)
            self.assertEqual([card.property("selected") for card in cards], [False, False])
            self.assertIn("群发", window.device_list.toolTip())
            window.data_format.setCurrentText("UTF-8 文本")
            window.send_input.setPlainText("x")
            with patch.object(window._network_worker, "write") as write:
                self._click_row(window, 0)  # 选中第一个客户端：只发给它
                window._send_data()
                write.assert_called_with("192.168.1.21:5000", b"x", False)
                self.assertEqual([card.property("selected") for card in cards], [True, False])

                self._click_row(window, 0)  # 再点一次：取消选择，回到群发
                window._send_data()
                write.assert_called_with("", b"x", False)
                self.assertEqual([card.property("selected") for card in cards], [False, False])

                self._click_row(window, 1)
                window._send_data()
                write.assert_called_with("192.168.1.22:5000", b"x", False)
        finally:
            window._network_worker.connected.emit(False, "", "")
            window.close()
            self.app.processEvents()

    def test_tcp_server_notifies_when_selected_client_leaves(self) -> None:
        window = MainWindow()
        try:
            self._open_tcp_server(window)
            self._click_row(window, 0)
            window._network_worker.devices_updated.emit([
                DeviceInfo("192.168.1.22:5000", "192.168.1.22:5000"),
            ])
            self.assertIn("发送目标 192.168.1.21:5000 已断开", window.console.toPlainText())
            self.assertIsNone(window._selected_device)
            # 回到未选中状态：之后的数据是群发，而不是悄悄改发给另一台设备
            window.data_format.setCurrentText("UTF-8 文本")
            window.send_input.setPlainText("x")
            with patch.object(window._network_worker, "write") as write:
                window._send_data()
            write.assert_called_with("", b"x", False)

            # 主动停止监听时也会清空列表，但那不算“目标断开”
            window.console.clear()
            self._click_row(window, 0)
            window._network_worker.connected.emit(False, "", "")
            window._network_worker.devices_updated.emit([])
            self.assertNotIn("发送目标", window.console.toPlainText())
        finally:
            window._network_worker.connected.emit(False, "", "")
            window.close()
            self.app.processEvents()

    def test_service_tree_and_traffic_counters(self) -> None:
        window = MainWindow()
        try:
            loop = QEventLoop()
            QTimer.singleShot(200, loop.quit)
            loop.exec()
            characteristic_uuid = "0000ffe1-0000-1000-8000-00805f9b34fb"
            service = ServiceInfo(
                "0000ffe0-0000-1000-8000-00805f9b34fb",
                "Custom UART",
                12,
                17,
                [CharacteristicInfo(characteristic_uuid, "UART Data", ["read", "write", "notify"], 13, 14)],
            )
            window._ble_worker.services_ready.emit([service])
            self.assertEqual(window.service_tree.topLevelItemCount(), 1)
            self.assertEqual(window.write_characteristic.count(), 1)
            # 下拉框一行放不下完整 UUID：文字用简写，完整 UUID 放在提示里
            self.assertEqual(window.write_characteristic.itemText(0), "UART Data · 0000ffe1")
            self.assertEqual(window.write_characteristic.itemData(0, Qt.ToolTipRole), characteristic_uuid)
            window._ble_worker.value_updated.emit(characteristic_uuid, b"OK", "notify")
            window._ble_worker.write_result.emit(characteristic_uuid, True, "ok", b"OK")
            self.assertEqual(window.rx_count.text(), "RX  1")
            self.assertEqual(window.tx_count.text(), "TX  1")
            self.assertIn("4F 4B", window.service_tree.topLevelItem(0).child(0).text(3))
        finally:
            window.close()
            self.app.processEvents()


class DeviceCardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_card_text_follows_the_latest_advertisement(self) -> None:
        card = DeviceCard("Sensor A", "AA:BB", -50)
        self.addCleanup(card.deleteLater)
        card.update_device("Sensor B", "AA:CC", -30)
        self.assertEqual(card.findChild(QLabel, "deviceName").text(), "Sensor B")
        self.assertEqual(card.findChild(QLabel, "deviceAddress").text(), "AA:CC")
        self.assertEqual(card.findChild(QLabel, "deviceSignal").text(), "-30 dBm")

    def test_card_without_signal_shows_status_text(self) -> None:
        # 串口、网络模式的卡片右下角固定显示类型，不随信号变
        card = DeviceCard("COM3", "COM3", None, status_text="串口")
        self.addCleanup(card.deleteLater)
        card.update_device("COM3", "COM3", -10)
        self.assertEqual(card.findChild(QLabel, "deviceSignal").text(), "串口")
        self.assertFalse(card.property("selected"))


class ToggleSwitchTests(unittest.TestCase):
    """开关画出来的样子要跟上实际状态：焦点圈只在键盘焦点下出现，滑块位置和悬停颜色不依赖信号或别处的重绘。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        # 前面放一个按钮接住窗口的初始焦点，这样点开关、按 Tab 时才真的发生焦点转移
        self.window = QWidget()
        layout = QVBoxLayout(self.window)
        self.first = QPushButton("扫描")
        self.switch = PaintCountingSwitch("记录收发日志")
        layout.addWidget(self.first)
        layout.addWidget(self.switch)
        self.window.show()
        if not QTest.qWaitForWindowActive(self.window.windowHandle(), 2000):
            self.skipTest("窗口拿不到焦点，无法验证焦点圈")
        self.addCleanup(self.window.close)

    def _has_focus_ring(self) -> bool:
        """轨道正上方那一横有没有被画上东西；没有焦点圈时这一横是纯背景。"""
        image = self.switch.grab().toImage()
        ratio = image.devicePixelRatio()
        row = int(((self.switch.height() - 22) // 2 - 2) * ratio)
        background = image.pixelColor(int(48 * ratio), row)
        return any(image.pixelColor(int(x * ratio), row) != background for x in range(13, 32))

    def test_mouse_click_leaves_no_focus_ring(self) -> None:
        QTest.mouseClick(self.switch, Qt.LeftButton, pos=QPoint(20, self.switch.height() // 2))
        self.app.processEvents()
        self.assertTrue(self.switch.isChecked())
        self.assertTrue(self.switch.hasFocus())
        self.assertFalse(self._has_focus_ring())

    def test_tab_focus_shows_focus_ring_until_focus_leaves(self) -> None:
        self.first.setFocus()
        QTest.keyClick(self.first, Qt.Key_Tab)
        self.app.processEvents()
        self.assertTrue(self.switch.hasFocus())
        self.assertTrue(self._has_focus_ring())

        QTest.keyClick(self.switch, Qt.Key_Tab)
        self.app.processEvents()
        self.assertFalse(self.switch.hasFocus())
        self.assertFalse(self._has_focus_ring())

    def _track_color(self) -> QColor:
        """轨道右侧中点的颜色：滑块在左边时这里只有轨道，能看出悬停变亮没有。"""
        image = self.switch.grab().toImage()
        ratio = image.devicePixelRatio()
        return image.pixelColor(int(36 * ratio), int(self.switch.height() / 2 * ratio))

    def test_knob_follows_the_state_even_when_signals_are_blocked(self) -> None:
        # 日志启动失败或写入失败时，主窗口会屏蔽着信号把开关改回关闭，滑块不能停在“开”的位置
        self.switch.setChecked(True)
        QTest.qWait(250)  # 等滑块动画走完
        self.assertTrue(knob_on_the_right(self.switch))
        self.switch.blockSignals(True)
        self.switch.setChecked(False)
        self.switch.blockSignals(False)
        QTest.qWait(250)
        self.assertFalse(knob_on_the_right(self.switch))

    def test_hover_highlight_is_repainted_on_enter_and_leave(self) -> None:
        # 鼠标进出时 Qt 不会自己重绘：控件要主动要求，否则悬停颜色要等别处触发重绘才出现，移开之后也退不掉
        idle = QColor("#2b3950")
        for hovered in (True, False):
            with self.subTest(hovered=hovered):
                PaintCountingSwitch.paints = 0
                # 和 Qt 交付鼠标进出时的做法一致：先改属性，再发 Enter / Leave 事件
                self.switch.setAttribute(Qt.WA_UnderMouse, hovered)
                QApplication.sendEvent(self.switch, QEvent(QEvent.Enter if hovered else QEvent.Leave))
                self.app.processEvents()
                self.assertGreater(PaintCountingSwitch.paints, 0)
                self.assertEqual(self._track_color().name(), idle.lighter(115).name() if hovered else idle.name())


if __name__ == "__main__":
    unittest.main()
