from __future__ import annotations

import unittest

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QLabel

from app.ble.models import CharacteristicInfo, DeviceInfo, ServiceInfo
from app.ui.main_window import MainWindow
from app.ui.widgets import ToggleSwitch


class MainWindowSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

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
            self.assertIs(window.serial_info_panel.parent(), window.data_panel)
            window._serial_worker.devices_updated.emit([
                DeviceInfo("COM3", "USB-SERIAL CH340", None),
            ])
            card = window.device_list.itemWidget(window.device_list.item(0))
            signal_label = card.findChild(QLabel, "deviceSignal")
            self.assertEqual(signal_label.text(), "串口")
            self.assertEqual(window._serial_options()["baudrate"], 115200)
            window._switch_mode("ble")
            self.assertIs(window.console_panel.parent(), window.data_panel)
            self.assertIs(window.serial_info_panel.parent(), window.gatt_panel)
            self.assertTrue(window.service_tree.isVisible())
            self.assertFalse(window.serial_info_panel.isVisible())
        finally:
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
