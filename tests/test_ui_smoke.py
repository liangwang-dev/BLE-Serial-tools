from __future__ import annotations

import socket
import threading
import unittest
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QPoint, QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from app.ble.models import CharacteristicInfo, DeviceInfo, ServiceInfo
from app.ui.main_window import MainWindow
from app.ui.widgets import ToggleSwitch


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
            window._switch_mode("network")
            window.remote_host_input.setCurrentText("10.0.0.1")
            window._connected_device = DeviceInfo("10.0.0.1:8080", "TCP 客户端")
            with patch.object(window._network_worker, "write") as write:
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


if __name__ == "__main__":
    unittest.main()
