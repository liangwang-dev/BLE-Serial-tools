from __future__ import annotations

import html
from datetime import datetime

from PySide6.QtCore import QSize, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.ble.models import DeviceInfo
from app.ble.worker import BleWorker
from app.config import APP_NAME, APP_VERSION, application_dir, resource_dir
from app.core.data_utils import bytes_to_hex, bytes_to_preview, parse_payload
from app.core.device_filter import matches_name_filter
from app.core.traffic_logger import LOG_ERROR_PREFIX, TrafficLogger
from app.transport.base import WorkerThread
from app.transport.serial_worker import SerialWorker
from app.ui.widgets import DeviceCard, LogoBadge, ToggleSwitch


ROLE_ADDRESS = Qt.UserRole + 1
ROLE_KIND = Qt.UserRole + 2
ROLE_UUID = Qt.UserRole + 3
ROLE_PROPERTIES = Qt.UserRole + 4


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — BLE / 串口通用上位机 {APP_VERSION}")
        self.resize(1280, 800)
        self.setMinimumSize(1080, 680)

        self._devices: dict[str, DeviceInfo] = {}
        self._selected_device: DeviceInfo | None = None
        self._connected_device: DeviceInfo | None = None
        self._services = []
        self._characteristic_items: dict[str, list[QTreeWidgetItem]] = {}
        self._characteristic_properties: dict[str, list[str]] = {}
        self._subscribed: set[str] = set()
        self._mode = "ble"
        self._ble_ready = False
        self._serial_ready = False
        self._scanning = False
        self._connecting = False
        self._rx_bytes = 0
        self._tx_bytes = 0
        self._traffic_logger = TrafficLogger()
        self._ble_worker = BleWorker(self._traffic_logger)
        self._serial_worker = SerialWorker(self._traffic_logger)
        self._ble_thread = WorkerThread(self._ble_worker)
        self._serial_thread = WorkerThread(self._serial_worker)
        self._ble_thread.setParent(self)
        self._serial_thread.setParent(self)
        self._ble_worker.moveToThread(self._ble_thread)
        self._serial_worker.moveToThread(self._serial_thread)
        self._worker = self._ble_worker

        self._build_ui()
        self._connect_signals()
        self._ble_thread.start()
        self._serial_thread.start()

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self._build_sidebar(), 0)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(24, 20, 24, 14)
        content_layout.setSpacing(16)
        content_layout.addWidget(self._build_header())
        content_layout.addWidget(self._build_mode_bar())
        content_layout.addLayout(self._build_workspace(), 1)
        root_layout.addWidget(content, 1)
        self.setCentralWidget(root)

        self.statusBar().showMessage("就绪 · 点击“开始扫描”查找附近的蓝牙设备")
        self._footer_status = QLabel("收发日志：关闭")
        self._footer_status.setObjectName("muted")
        self.statusBar().addPermanentWidget(self._footer_status)

    def _build_mode_bar(self) -> QWidget:
        bar = QFrame()
        bar.setObjectName("modeBar")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        label = QLabel("通信方式")
        label.setObjectName("sectionTitle")
        layout.addWidget(label)
        self.ble_mode_button = QPushButton("BLE 蓝牙")
        self.serial_mode_button = QPushButton("串口 Serial")
        self.ble_mode_button.setCheckable(True)
        self.serial_mode_button.setCheckable(True)
        self.ble_mode_button.setChecked(True)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_group.addButton(self.ble_mode_button)
        self.mode_group.addButton(self.serial_mode_button)
        self.ble_mode_button.clicked.connect(lambda: self._switch_mode("ble"))
        self.serial_mode_button.clicked.connect(lambda: self._switch_mode("serial"))
        layout.addWidget(self.ble_mode_button)
        layout.addWidget(self.serial_mode_button)
        layout.addStretch(1)
        return bar

    def _build_serial_config(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("serialConfig")
        layout = QGridLayout(panel)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(8)
        self.baudrate_combo = QComboBox()
        self.baudrate_combo.addItems(["9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"])
        self.baudrate_combo.setCurrentText("115200")
        self.databits_combo = QComboBox()
        self.databits_combo.addItems(["5", "6", "7", "8"])
        self.databits_combo.setCurrentText("8")
        self.parity_combo = QComboBox()
        self.parity_combo.addItem("无校验", "N")
        self.parity_combo.addItem("奇校验", "O")
        self.parity_combo.addItem("偶校验", "E")
        self.stopbits_combo = QComboBox()
        self.stopbits_combo.addItem("1 位", 1.0)
        self.stopbits_combo.addItem("1.5 位", 1.5)
        self.stopbits_combo.addItem("2 位", 2.0)
        layout.addWidget(QLabel("波特率"), 0, 0)
        layout.addWidget(self.baudrate_combo, 0, 1)
        layout.addWidget(QLabel("数据位"), 1, 0)
        layout.addWidget(self.databits_combo, 1, 1)
        layout.addWidget(QLabel("校验位"), 2, 0)
        layout.addWidget(self.parity_combo, 2, 1)
        layout.addWidget(QLabel("停止位"), 3, 0)
        layout.addWidget(self.stopbits_combo, 3, 1)
        panel.hide()
        return panel

    def _build_sidebar(self) -> QWidget:
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(292)
        layout = QVBoxLayout(sidebar)
        layout.setContentsMargins(18, 24, 18, 18)
        layout.setSpacing(16)

        brand = QHBoxLayout()
        brand.setSpacing(12)
        brand.addWidget(LogoBadge(resource_dir() / "resources" / "app.ico"))
        brand_text = QVBoxLayout()
        brand_text.setSpacing(2)
        name = QLabel(APP_NAME)
        name.setObjectName("brandName")
        subtitle = QLabel("蓝牙与串口调试工具")
        subtitle.setObjectName("brandSubtitle")
        brand_text.addWidget(name)
        brand_text.addWidget(subtitle)
        brand.addLayout(brand_text, 1)
        layout.addLayout(brand)

        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet("background: #243149;")
        layout.addWidget(divider)

        self.filter_title = QLabel("设备名称过滤")
        self.filter_title.setObjectName("sectionTitle")
        layout.addWidget(self.filter_title)
        self.filter_input = QLineEdit()
        self.filter_input.setPlaceholderText("输入名称关键字，留空显示全部")
        self.filter_input.setClearButtonEnabled(True)
        self.filter_input.textChanged.connect(self._refresh_device_list)
        layout.addWidget(self.filter_input)
        self.serial_config_panel = self._build_serial_config()
        layout.addWidget(self.serial_config_panel)

        scan_row = QHBoxLayout()
        scan_row.setSpacing(8)
        self.scan_button = QPushButton("开始扫描")
        self.scan_button.setObjectName("primaryButton")
        self.scan_button.setEnabled(False)
        self.scan_button.clicked.connect(self._start_scan)
        self.clear_button = QPushButton("清空")
        self.clear_button.clicked.connect(self._clear_devices)
        scan_row.addWidget(self.scan_button, 1)
        scan_row.addWidget(self.clear_button)
        layout.addLayout(scan_row)

        list_header = QHBoxLayout()
        self.list_title = QLabel("附近设备")
        self.list_title.setObjectName("sectionTitle")
        self.device_count = QLabel("0 台")
        self.device_count.setObjectName("counter")
        list_header.addWidget(self.list_title)
        list_header.addStretch(1)
        list_header.addWidget(self.device_count)
        layout.addLayout(list_header)

        self.device_list = QListWidget()
        self.device_list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.device_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.device_list.itemSelectionChanged.connect(self._on_device_selected)
        self.device_list.itemDoubleClicked.connect(self._on_device_double_clicked)
        layout.addWidget(self.device_list, 1)

        self.hint = QLabel("双击设备即可连接\n连接后可查看 GATT 服务、读取特征值并收发数据")
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        return sidebar

    def _build_header(self) -> QWidget:
        header = QWidget()
        layout = QHBoxLayout(header)
        layout.setContentsMargins(0, 0, 0, 0)
        titles = QVBoxLayout()
        titles.setSpacing(4)
        title = QLabel("设备工作台")
        title.setObjectName("pageTitle")
        subtitle = QLabel("扫描 · 连接 · 分析服务与特征 · 数据调试")
        subtitle.setObjectName("muted")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        layout.addLayout(titles)
        layout.addStretch(1)

        self.log_toggle = ToggleSwitch("记录收发日志")
        self.log_toggle.setToolTip("默认关闭。仅保存实际 BLE 或串口收发数据，不记录界面状态")
        self.log_toggle.toggled.connect(self._toggle_logging)
        layout.addWidget(self.log_toggle)
        self.log_folder_button = QPushButton("日志目录")
        self.log_folder_button.setObjectName("smallButton")
        self.log_folder_button.setEnabled(False)
        self.log_folder_button.clicked.connect(self._open_log_folder)
        layout.addWidget(self.log_folder_button)

        self.header_status = QLabel("未连接")
        self.header_status.setObjectName("statusDisconnected")
        self.header_status.setMinimumWidth(70)
        self.header_status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(self.header_status)
        return header

    def _build_workspace(self) -> QHBoxLayout:
        workspace = QHBoxLayout()
        workspace.setSpacing(16)

        gatt_panel = QFrame()
        gatt_panel.setObjectName("panel")
        self.gatt_panel = gatt_panel
        gatt_layout = QVBoxLayout(gatt_panel)
        gatt_layout.setContentsMargins(16, 16, 16, 16)
        gatt_layout.setSpacing(12)
        gatt_layout.addWidget(self._build_connection_card())

        gatt_header = QHBoxLayout()
        gatt_title = QLabel("GATT 服务与特征")
        gatt_title.setObjectName("deviceTitle")
        self.service_count = QLabel("连接后自动显示")
        self.service_count.setObjectName("counter")
        gatt_header.addWidget(gatt_title)
        gatt_header.addStretch(1)
        gatt_header.addWidget(self.service_count)
        self.gatt_header_widget = QWidget()
        self.gatt_header_widget.setLayout(gatt_header)
        gatt_layout.addWidget(self.gatt_header_widget)

        tree_toolbar = QHBoxLayout()
        tree_toolbar.setSpacing(8)
        self.read_button = QPushButton("读取选中特征")
        self.read_button.setObjectName("smallButton")
        self.read_button.setEnabled(False)
        self.read_button.clicked.connect(self._read_selected)
        self.subscribe_button = QPushButton("订阅通知")
        self.subscribe_button.setObjectName("smallButton")
        self.subscribe_button.setEnabled(False)
        self.subscribe_button.clicked.connect(self._toggle_subscription)
        self.expand_button = QPushButton("全部展开")
        self.expand_button.setObjectName("smallButton")
        self.expand_button.clicked.connect(lambda: self.service_tree.expandAll())
        tree_toolbar.addWidget(self.read_button)
        tree_toolbar.addWidget(self.subscribe_button)
        tree_toolbar.addStretch(1)
        tree_toolbar.addWidget(self.expand_button)
        self.gatt_toolbar_widget = QWidget()
        self.gatt_toolbar_widget.setLayout(tree_toolbar)
        gatt_layout.addWidget(self.gatt_toolbar_widget)

        self.service_tree = QTreeWidget()
        self.service_tree.setHeaderLabels(["特征 / UUID", "属性", "句柄", "当前值"])
        self.service_tree.setAlternatingRowColors(True)
        self.service_tree.setUniformRowHeights(False)
        self.service_tree.setSelectionMode(QTreeWidget.SingleSelection)
        self.service_tree.setEditTriggers(QTreeWidget.NoEditTriggers)
        self.service_tree.header().setStretchLastSection(True)
        self.service_tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.service_tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.service_tree.header().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.service_tree.header().setSectionResizeMode(3, QHeaderView.Stretch)
        self.service_tree.currentItemChanged.connect(self._on_tree_selection)
        gatt_layout.addWidget(self.service_tree, 1)
        self.serial_info_panel = self._build_serial_info_panel()
        gatt_layout.addWidget(self.serial_info_panel, 1)
        self.serial_info_panel.hide()
        self.workspace_splitter = QSplitter(Qt.Horizontal)
        self.workspace_splitter.setHandleWidth(8)
        self.workspace_splitter.setChildrenCollapsible(False)
        self.workspace_splitter.addWidget(gatt_panel)
        data_panel = QWidget()
        data_panel.setMinimumWidth(370)
        self.data_panel = data_panel
        data_panel.setLayout(self._build_data_panel())
        self.workspace_splitter.addWidget(data_panel)
        self.workspace_splitter.setStretchFactor(0, 1)
        self.workspace_splitter.setStretchFactor(1, 0)
        self.workspace_splitter.setSizes([700, 370])
        workspace.addWidget(self.workspace_splitter, 1)
        return workspace

    def _build_serial_info_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("serialInfo")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)
        title = QLabel("串口状态")
        title.setObjectName("deviceTitle")
        layout.addWidget(title)
        self.serial_port_label = QLabel("未连接串口")
        self.serial_port_label.setObjectName("muted")
        self.serial_config_label = QLabel("请选择串口并配置通信参数")
        self.serial_config_label.setObjectName("muted")
        self.serial_stats_label = QLabel("RX  0 字节    TX  0 字节")
        self.serial_stats_label.setObjectName("muted")
        layout.addWidget(self.serial_port_label)
        layout.addWidget(self.serial_config_label)
        layout.addWidget(self.serial_stats_label)
        layout.addStretch(1)
        return panel

    def _build_connection_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("connectionCard")
        layout = QHBoxLayout(card)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(12)

        avatar = QLabel("BLE")
        avatar.setObjectName("connectionAvatar")
        avatar.setAlignment(Qt.AlignCenter)
        avatar.setFixedSize(44, 44)
        avatar.setStyleSheet(
            "background: #1c3154; color: #93c5fd; border: 1px solid #2c4b78;"
            "border-radius: 10px; font-weight: 700;"
        )
        self.connection_avatar = avatar
        layout.addWidget(avatar)

        info = QVBoxLayout()
        info.setSpacing(3)
        self.connection_name = QLabel("尚未选择设备")
        self.connection_name.setObjectName("deviceTitle")
        self.connection_address = QLabel("从左侧列表选择或双击设备进行连接")
        self.connection_address.setObjectName("muted")
        info.addWidget(self.connection_name)
        info.addWidget(self.connection_address)
        layout.addLayout(info, 1)

        actions = QVBoxLayout()
        actions.setSpacing(4)
        self.connect_button = QPushButton("连接设备")
        self.connect_button.setObjectName("primaryButton")
        self.connect_button.setEnabled(False)
        self.connect_button.clicked.connect(self._toggle_connection)
        self.connection_hint = QLabel("未连接")
        self.connection_hint.setObjectName("muted")
        self.connection_hint.setAlignment(Qt.AlignCenter)
        actions.addWidget(self.connect_button)
        actions.addWidget(self.connection_hint)
        layout.addLayout(actions)
        return card

    def _build_data_panel(self) -> QVBoxLayout:
        panel_layout = QVBoxLayout()
        panel_layout.setSpacing(16)

        send_panel = QFrame()
        send_panel.setObjectName("panel")
        self.send_panel = send_panel
        send_panel.setMinimumWidth(300)
        send_layout = QVBoxLayout(send_panel)
        send_layout.setContentsMargins(16, 16, 16, 16)
        send_layout.setSpacing(10)

        title_row = QHBoxLayout()
        title = QLabel("数据交互")
        title.setObjectName("deviceTitle")
        title_row.addWidget(title)
        title_row.addStretch(1)
        send_layout.addLayout(title_row)

        self.write_characteristic_label = QLabel("目标特征（仅显示可写特征）")
        self.write_characteristic_label.setObjectName("sectionTitle")
        send_layout.addWidget(self.write_characteristic_label)
        self.write_characteristic = QComboBox()
        self.write_characteristic.setEnabled(False)
        send_layout.addWidget(self.write_characteristic)

        format_row = QHBoxLayout()
        format_label = QLabel("发送格式")
        format_label.setObjectName("sectionTitle")
        self.data_format = QComboBox()
        self.data_format.addItems(["十六进制", "UTF-8 文本"])
        format_row.addWidget(format_label)
        format_row.addWidget(self.data_format, 1)
        send_layout.addLayout(format_row)

        self.send_input = QTextEdit()
        self.send_input.setPlaceholderText("例如：AA BB CC 01 02\n或直接输入要发送的文本")
        self.send_input.setFixedHeight(104)
        send_layout.addWidget(self.send_input)

        options = QHBoxLayout()
        self.response_checkbox = ToggleSwitch("等待写入响应")
        self.response_checkbox.setChecked(True)
        options.addWidget(self.response_checkbox)
        options.addStretch(1)
        send_layout.addLayout(options)

        self.send_button = QPushButton("发送数据")
        self.send_button.setObjectName("primaryButton")
        self.send_button.setEnabled(False)
        self.send_button.clicked.connect(self._send_data)
        send_layout.addWidget(self.send_button)
        shortcut = QShortcut(QKeySequence("Ctrl+Return"), self.send_input)
        shortcut.activated.connect(self._send_data)

        send_tip = QLabel("支持 HEX 与 UTF-8；十六进制可使用空格、逗号或连字符分隔。")
        send_tip.setObjectName("muted")
        send_tip.setWordWrap(True)
        send_layout.addWidget(send_tip)
        panel_layout.addWidget(send_panel)

        console_panel = QFrame()
        console_panel.setObjectName("panel")
        self.console_panel = console_panel
        console_layout = QVBoxLayout(console_panel)
        console_layout.setContentsMargins(16, 16, 16, 16)
        console_layout.setSpacing(10)
        console_header = QHBoxLayout()
        console_header.setSpacing(6)
        console_title = QLabel("数据监视器")
        console_title.setObjectName("deviceTitle")
        self.rx_count = QLabel("RX  0")
        self.tx_count = QLabel("TX  0")
        self.rx_count.setStyleSheet("color: #34d399; font-weight: 600;")
        self.tx_count.setStyleSheet("color: #60a5fa; font-weight: 600;")
        clear_console = QPushButton("清空")
        clear_console.setObjectName("smallButton")
        clear_console.clicked.connect(self._clear_console)
        font_size_label = QLabel("字号")
        font_size_label.setObjectName("muted")
        self.console_font_size = QSpinBox()
        self.console_font_size.setObjectName("consoleFontSize")
        self.console_font_size.setRange(9, 24)
        self.console_font_size.setValue(16)
        self.console_font_size.setSuffix(" px")
        self.console_font_size.setFixedWidth(76)
        self.console_font_size.setToolTip("调整数据监视器中的字符大小")
        self.console_font_size.valueChanged.connect(self._set_console_font_size)
        console_header.addWidget(console_title)
        console_header.addStretch(1)
        console_header.addWidget(self.rx_count)
        console_header.addWidget(self.tx_count)
        console_header.addWidget(clear_console)
        console_layout.addLayout(console_header)

        font_row = QHBoxLayout()
        font_row.setSpacing(6)
        font_row.addStretch(1)
        font_row.addWidget(font_size_label)
        font_row.addWidget(self.console_font_size)
        console_layout.addLayout(font_row)

        self.console = QTextEdit()
        self.console.setObjectName("console")
        self.console.setReadOnly(True)
        self.console.document().setMaximumBlockCount(2000)
        self._set_console_font_size(self.console_font_size.value())
        console_layout.addWidget(self.console, 1)
        panel_layout.addWidget(console_panel, 1)
        return panel_layout

    def _connect_signals(self) -> None:
        for worker in (self._ble_worker, self._serial_worker):
            worker.ready.connect(self._on_worker_ready)
            worker.scanning_changed.connect(self._on_scanning_changed)
            worker.devices_updated.connect(self._on_devices_updated)
            worker.scan_finished.connect(self._on_scan_finished)
            worker.connection_busy.connect(self._on_connection_busy)
            worker.connected.connect(self._on_connected)
            worker.value_updated.connect(self._on_value_updated)
            worker.write_result.connect(self._on_write_result)
            worker.error.connect(self._on_error)
        self._ble_worker.services_ready.connect(self._on_services_ready)
        self._ble_worker.subscription_changed.connect(self._on_subscription_changed)

    def _on_worker_ready(self) -> None:
        if self.sender() is self._ble_worker:
            self._ble_ready = True
        elif self.sender() is self._serial_worker:
            self._serial_ready = True
        else:
            return
        self._update_controls()
        if self.sender() is self._worker:
            message = "蓝牙引擎已就绪 · 可以开始扫描" if self._mode == "ble" else "串口引擎已就绪 · 可以刷新端口"
            self.statusBar().showMessage(message, 5000)
            if self.sender() is self._serial_worker:
                self._serial_worker.refresh_ports()

    def _start_scan(self) -> None:
        if self._connected_device:
            return
        self.scan_button.setEnabled(False)
        self.scan_button.setText("正在刷新…" if self._mode == "serial" else "正在扫描…")
        message = "正在刷新可用串口…" if self._mode == "serial" else "正在扫描附近的低功耗蓝牙设备…"
        self.statusBar().showMessage(message, 0)
        self._worker.start_scan()

    def _on_scanning_changed(self, scanning: bool) -> None:
        if self.sender() is not self._worker:
            return
        self._scanning = scanning
        if scanning:
            self._devices.clear()
            self._selected_device = None
            self._refresh_device_list()
            self._update_connection_card()
        self.scan_button.setText("正在刷新…" if scanning and self._mode == "serial" else "正在扫描…" if scanning else "刷新串口" if self._mode == "serial" else "开始扫描")
        self._update_controls()

    def _on_scan_finished(self) -> None:
        if self.sender() is not self._worker:
            return
        if not self._devices:
            message = "未发现可用串口，请检查设备连接与驱动。" if self._mode == "serial" else "扫描完成，未发现蓝牙设备。请确认设备已开机且可被搜索。"
            self._append_console(message, "#8292ab")
        unit = "个串口" if self._mode == "serial" else "台设备"
        self.statusBar().showMessage(f"{'刷新' if self._mode == 'serial' else '扫描'}完成 · 共发现 {len(self._devices)} {unit}", 6000)

    def _on_devices_updated(self, devices: list[DeviceInfo]) -> None:
        if self.sender() is not self._worker:
            return
        self._devices = {device.address: device for device in devices}
        self._refresh_device_list()

    def _refresh_device_list(self) -> None:
        selected_address = self._selected_device.address if self._selected_device else None
        self.device_list.clear()
        filtered = matches_name_filter(self._devices.values(), self.filter_input.text())
        unit = "个" if self._mode == "serial" else "台"
        self.device_count.setText(f"{len(filtered)} / {len(self._devices)} {unit}" if self.filter_input.text().strip() else f"{len(filtered)} {unit}")
        selected_item = None
        for device in filtered:
            item = QListWidgetItem()
            item.setData(ROLE_ADDRESS, device.address)
            item.setSizeHint(QSize(250, 82))
            card = DeviceCard(
                device.display_name,
                device.address,
                device.rssi,
                status_text="串口" if self._mode == "serial" else None,
            )
            self.device_list.addItem(item)
            self.device_list.setItemWidget(item, card)
            if device.address == selected_address:
                selected_item = item
        if selected_item:
            self.device_list.setCurrentItem(selected_item)
        elif not filtered:
            self._selected_device = None
            if not self._connected_device:
                self._update_connection_card()
        self._update_controls()

    def _clear_devices(self) -> None:
        if self._connected_device:
            self.statusBar().showMessage("请先断开当前设备再清空列表", 4000)
            return
        self._devices.clear()
        self._selected_device = None
        self._refresh_device_list()
        self._update_connection_card()

    def _on_device_selected(self) -> None:
        item = self.device_list.currentItem()
        address = item.data(ROLE_ADDRESS) if item else None
        self._selected_device = self._devices.get(address)
        if not self._connected_device:
            self._update_connection_card()
        self._update_controls()

    def _on_device_double_clicked(self, item: QListWidgetItem) -> None:
        address = item.data(ROLE_ADDRESS)
        self._selected_device = self._devices.get(address)
        if not self._connected_device and self._selected_device:
            self._toggle_connection()

    def _toggle_connection(self) -> None:
        if self._connecting:
            return
        if self._connected_device:
            self.connect_button.setEnabled(False)
            self._worker.disconnect_device()
            return
        if self._selected_device:
            self._connecting = True
            self.connect_button.setEnabled(False)
            self._update_controls()
            if self._mode == "serial":
                self._serial_worker.connect_device(self._selected_device.address, self._serial_options())
            else:
                self._ble_worker.connect_device(self._selected_device.address)

    def _serial_options(self) -> dict:
        return {
            "baudrate": int(self.baudrate_combo.currentText()),
            "bytesize": int(self.databits_combo.currentText()),
            "parity": self.parity_combo.currentData(),
            "stopbits": float(self.stopbits_combo.currentData()),
        }

    def _on_connection_busy(self, busy: bool) -> None:
        if self.sender() is not self._worker:
            return
        self._connecting = busy
        self.connection_hint.setText("正在连接…" if busy else ("已连接" if self._connected_device else "未连接"))
        self._update_controls()

    def _on_connected(self, connected: bool, address: str, _name: str) -> None:
        if self.sender() is not self._worker:
            return
        if connected:
            self._connected_device = self._selected_device or DeviceInfo(address, address)
            self._rx_bytes = 0
            self._tx_bytes = 0
            self._append_console(f"已连接 {self._connected_device.display_name} ({address})", "#34d399")
            self.statusBar().showMessage("设备连接成功", 5000)
        else:
            if self._connected_device:
                self._append_console("设备已断开", "#fbbf24")
            self._connected_device = None
            self._services = []
            self._subscribed.clear()
            self._characteristic_items.clear()
            self._characteristic_properties.clear()
            self.service_tree.clear()
            self.write_characteristic.clear()
            self.service_count.setText("连接后自动显示")
            self.statusBar().showMessage("设备已断开", 5000)
        self._update_serial_info()
        self._update_connection_card()
        self._update_controls()

    def _on_services_ready(self, services: list) -> None:
        if self.sender() is not self._ble_worker or self._mode != "ble":
            return
        self._services = services
        self._characteristic_items.clear()
        self._characteristic_properties.clear()
        self._subscribed.clear()
        self.write_characteristic.clear()
        self.service_tree.clear()
        first_characteristic = None
        writable_count = 0
        for service in services:
            service_item = QTreeWidgetItem(
                [
                    service.description,
                    "服务",
                    f"0x{service.handle:04X}–0x{service.end_handle:04X}",
                    f"{len(service.characteristics)} 个特征",
                ]
            )
            service_item.setData(0, ROLE_KIND, "service")
            service_item.setData(0, ROLE_UUID, service.uuid)
            service_item.setToolTip(0, service.uuid)
            service_item.setExpanded(True)
            self.service_tree.addTopLevelItem(service_item)
            for characteristic in service.characteristics:
                item = QTreeWidgetItem(
                    [
                        characteristic.description,
                        ", ".join(characteristic.properties),
                        f"0x{characteristic.value_handle:04X}",
                        "未读取",
                    ]
                )
                item.setData(0, ROLE_KIND, "characteristic")
                item.setData(0, ROLE_UUID, characteristic.uuid)
                item.setData(0, ROLE_PROPERTIES, characteristic.properties)
                item.setToolTip(0, characteristic.uuid)
                item.setToolTip(3, "点击“读取选中特征”获取最新值")
                self._characteristic_items.setdefault(characteristic.uuid, []).append(item)
                self._characteristic_properties[characteristic.uuid] = characteristic.properties
                first_characteristic = first_characteristic or item
                service_item.addChild(item)
                if {"write", "write-without-response"}.intersection(characteristic.properties):
                    self.write_characteristic.addItem(
                        f"{characteristic.description}\n{characteristic.uuid}", characteristic.uuid
                    )
                    writable_count += 1
                for descriptor in characteristic.descriptors:
                    descriptor_item = QTreeWidgetItem(
                        [f"描述符 · {descriptor.uuid}", "描述符", f"0x{descriptor.handle:04X}", ""]
                    )
                    descriptor_item.setData(0, ROLE_KIND, "descriptor")
                    descriptor_item.setToolTip(0, descriptor.uuid)
                    item.addChild(descriptor_item)
        characteristic_count = sum(len(service.characteristics) for service in services)
        self.service_count.setText(f"{len(services)} 个服务 · {characteristic_count} 个特征")
        if first_characteristic:
            self.service_tree.setCurrentItem(first_characteristic)
        self._update_controls()
        self._append_console(f"发现 {len(services)} 个服务、{characteristic_count} 个特征，{writable_count} 个可写特征", "#93c5fd")

    def _selected_characteristic(self) -> str | None:
        item = self.service_tree.currentItem()
        while item and item.data(0, ROLE_KIND) != "characteristic":
            item = item.parent()
        return item.data(0, ROLE_UUID) if item else None

    def _on_tree_selection(self, _current, _previous) -> None:
        self._update_controls()
        characteristic = self._selected_characteristic()
        if characteristic:
            index = self.write_characteristic.findData(characteristic)
            if index >= 0:
                self.write_characteristic.setCurrentIndex(index)

    def _read_selected(self) -> None:
        characteristic = self._selected_characteristic()
        if characteristic:
            self._worker.read(characteristic)

    def _toggle_subscription(self) -> None:
        characteristic = self._selected_characteristic()
        if not characteristic:
            return
        if characteristic in self._subscribed:
            self._worker.unsubscribe(characteristic)
        else:
            self._worker.subscribe(characteristic)

    def _on_subscription_changed(self, characteristic: str, subscribed: bool) -> None:
        if self.sender() is not self._ble_worker or self._mode != "ble":
            return
        if subscribed:
            self._subscribed.add(characteristic)
            self._append_console(f"已订阅通知 {characteristic}", "#34d399")
        else:
            self._subscribed.discard(characteristic)
            self._append_console(f"已取消订阅 {characteristic}", "#8292ab")
        self._update_controls()

    def _on_value_updated(self, characteristic: str, value: bytes, operation: str) -> None:
        if self.sender() is not self._worker:
            return
        self._rx_bytes += len(value)
        for item in self._characteristic_items.get(characteristic, []):
            item.setText(3, bytes_to_preview(value))
            item.setToolTip(3, f"HEX: {bytes_to_hex(value)}\n长度: {len(value)} 字节")
        direction = "RX"
        self._append_console(
            f"[{self._timestamp()}] {direction} {operation.upper()}  {characteristic}\n"
            f"      {bytes_to_hex(value) or '(空)'}  ({len(value)} 字节)",
            "#34d399",
        )
        self.rx_count.setText(f"RX  {self._count_value(self.rx_count.text()) + 1}")
        self._update_serial_info()

    def _send_data(self) -> None:
        characteristic = "SERIAL" if self._mode == "serial" else self.write_characteristic.currentData()
        if not characteristic or not self._connected_device:
            return
        text = self.send_input.toPlainText()
        try:
            data = parse_payload(text, self.data_format.currentText())
            if not data:
                raise ValueError("发送内容不能为空")
            if len(data) > 512:
                raise ValueError("单次发送不能超过 512 字节")
        except ValueError as exc:
            QMessageBox.warning(self, "数据格式错误", str(exc))
            return
        self.send_button.setEnabled(False)
        response = self.response_checkbox.isChecked() if self._mode == "ble" else False
        self._worker.write(characteristic, data, response)

    def _on_write_result(self, characteristic: str, success: bool, message: str, data: bytes) -> None:
        if self.sender() is not self._worker:
            return
        if success:
            self._tx_bytes += len(data)
            self._append_console(
                f"[{self._timestamp()}] TX WRITE  {characteristic}\n"
                f"      {bytes_to_hex(data)}  ({len(data)} 字节)",
                "#60a5fa",
            )
            self.tx_count.setText(f"TX  {self._count_value(self.tx_count.text()) + 1}")
        self.statusBar().showMessage(message, 4000)
        self._update_serial_info()
        self._update_controls()

    def _toggle_logging(self, enabled: bool) -> None:
        try:
            path = self._traffic_logger.set_enabled(enabled)
        except OSError as exc:
            self.log_toggle.blockSignals(True)
            self.log_toggle.setChecked(False)
            self.log_toggle.blockSignals(False)
            QMessageBox.warning(self, "日志无法启动", f"无法创建日志文件：{exc}")
            return
        self.log_folder_button.setEnabled(bool(path))
        if path:
            self._footer_status.setText(f"收发日志：{path}")
            self.statusBar().showMessage(f"已开启收发日志：{path}", 6000)
        else:
            self._footer_status.setText("收发日志：关闭")
            self.statusBar().showMessage("收发日志已关闭", 4000)

    def _open_log_folder(self) -> None:
        path = self._traffic_logger.path
        directory = path.parent if path else application_dir() / "logs"
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))

    def _clear_console(self) -> None:
        self.console.clear()
        self.rx_count.setText("RX  0")
        self.tx_count.setText("TX  0")
        self._rx_bytes = 0
        self._tx_bytes = 0
        self._update_serial_info()

    def _set_console_font_size(self, size: int) -> None:
        self.console.setStyleSheet(f"QTextEdit#console {{ font-size: {size}px; }}")

    def _append_console(self, text: str, color: str) -> None:
        timestamp = f"[{self._timestamp()}] " if not text.startswith("[") else ""
        self.console.append(
            f'<span style="color:{color}">{html.escape(timestamp + text)}</span>'
        )

    def _on_error(self, message: str) -> None:
        if self.sender() is not self._worker:
            return
        self._append_console(message, "#fb7185")
        self.statusBar().showMessage(message, 8000)
        if message.startswith(LOG_ERROR_PREFIX):
            self.log_toggle.blockSignals(True)
            self.log_toggle.setChecked(False)
            self.log_toggle.blockSignals(False)
            self.log_folder_button.setEnabled(False)
            self._footer_status.setText("收发日志：关闭")
        self._update_controls()

    def _switch_mode(self, mode: str) -> None:
        if mode == self._mode:
            return
        if self._connected_device or getattr(self, "_scanning", False) or getattr(self, "_connecting", False):
            self.ble_mode_button.setChecked(self._mode == "ble")
            self.serial_mode_button.setChecked(self._mode == "serial")
            self.statusBar().showMessage("请先断开连接或等待当前操作完成", 4000)
            return
        self._mode = mode
        self._worker = self._serial_worker if mode == "serial" else self._ble_worker
        self._devices.clear()
        self._selected_device = None
        self._services = []
        self._subscribed.clear()
        self._characteristic_items.clear()
        self._characteristic_properties.clear()
        self.service_tree.clear()
        self.write_characteristic.clear()
        self.service_count.setText("连接后自动显示")
        self._clear_console()
        self._scanning = False
        self._connecting = False
        self.filter_input.clear()
        serial_mode = mode == "serial"
        self.ble_mode_button.setChecked(not serial_mode)
        self.serial_mode_button.setChecked(serial_mode)
        self.serial_config_panel.setVisible(serial_mode)
        self.gatt_header_widget.setVisible(not serial_mode)
        self.gatt_toolbar_widget.setVisible(not serial_mode)
        self.service_tree.setVisible(not serial_mode)
        self.serial_info_panel.setVisible(serial_mode)
        self.write_characteristic_label.setVisible(not serial_mode)
        self.write_characteristic.setVisible(not serial_mode)
        self.response_checkbox.setVisible(not serial_mode)
        self.send_input.setFixedHeight(124 if serial_mode else 104)
        self._arrange_mode_panels(serial_mode)
        QTimer.singleShot(
            0,
            lambda: self.workspace_splitter.setSizes([560, 430] if serial_mode else [700, 370]),
        )
        self.filter_title.setText("串口名称过滤" if serial_mode else "设备名称过滤")
        self.filter_input.setPlaceholderText("输入串口名称或端口号，留空显示全部" if serial_mode else "输入名称关键字，留空显示全部")
        self.list_title.setText("可用串口" if serial_mode else "附近设备")
        self.hint.setText("双击串口即可打开\n连接后可配置参数并收发数据" if serial_mode else "双击设备即可连接\n连接后可查看 GATT 服务、读取特征值并收发数据")
        self.scan_button.setText("刷新串口" if serial_mode else "开始扫描")
        self._refresh_device_list()
        self._update_connection_card()
        self._update_serial_info()
        self._update_controls()
        if serial_mode:
            self.statusBar().showMessage("串口模式 · 点击“刷新串口”查找可用端口", 5000)
            if self._serial_ready:
                self._serial_worker.refresh_ports()
        else:
            self.statusBar().showMessage("BLE 模式 · 点击“开始扫描”查找附近设备", 5000)

    def _arrange_mode_panels(self, serial_mode: bool) -> None:
        gatt_layout = self.gatt_panel.layout()
        data_layout = self.data_panel.layout()
        if serial_mode:
            if self.console_panel.parent() is self.data_panel:
                data_layout.removeWidget(self.console_panel)
                gatt_layout.insertWidget(4, self.console_panel, 1)
            if self.serial_info_panel.parent() is self.gatt_panel:
                gatt_layout.removeWidget(self.serial_info_panel)
                data_layout.insertWidget(1, self.serial_info_panel, 1)
        else:
            if self.console_panel.parent() is self.gatt_panel:
                gatt_layout.removeWidget(self.console_panel)
                data_layout.insertWidget(1, self.console_panel, 1)
            if self.serial_info_panel.parent() is self.data_panel:
                data_layout.removeWidget(self.serial_info_panel)
                gatt_layout.insertWidget(4, self.serial_info_panel, 1)

    def _update_serial_info(self) -> None:
        if self._mode != "serial":
            return
        if self._connected_device:
            options = self._serial_options()
            parity_text = self.parity_combo.currentText()
            self.serial_port_label.setText(f"{self._connected_device.display_name} ({self._connected_device.address})")
            self.serial_config_label.setText(
                f"{options['baudrate']} baud · {options['bytesize']} 数据位 · {parity_text} · {options['stopbits']:g} 停止位"
            )
        else:
            self.serial_port_label.setText("未连接串口")
            self.serial_config_label.setText("请选择串口并配置通信参数")
        self.serial_stats_label.setText(f"RX  {self._rx_bytes} 字节    TX  {self._tx_bytes} 字节")

    def _update_connection_card(self) -> None:
        device = self._connected_device or self._selected_device
        if device:
            self.connection_name.setText(device.display_name)
            self.connection_address.setText(device.address)
        else:
            self.connection_name.setText("尚未选择设备")
            self.connection_address.setText("从左侧列表选择或双击设备进行连接")
        connected = bool(self._connected_device)
        serial_mode = self._mode == "serial"
        self.connection_avatar.setText("COM" if serial_mode else "BLE")
        self.header_status.setText("已连接" if connected else "未连接")
        self.header_status.setObjectName("statusConnected" if connected else "statusDisconnected")
        self.header_status.style().unpolish(self.header_status)
        self.header_status.style().polish(self.header_status)
        if serial_mode:
            self.connect_button.setText("断开串口" if connected else "打开串口")
        else:
            self.connect_button.setText("断开连接" if connected else "连接设备")
        self.connect_button.setObjectName("dangerButton" if connected else "primaryButton")
        self.connect_button.style().unpolish(self.connect_button)
        self.connect_button.style().polish(self.connect_button)
        self.connection_hint.setText("已连接" if connected else "未连接")

    def _update_controls(self) -> None:
        scanning = getattr(self, "_scanning", False)
        connecting = getattr(self, "_connecting", False)
        connected = bool(self._connected_device)
        ready = self._serial_ready if self._mode == "serial" else self._ble_ready
        serial_mode = self._mode == "serial"
        self.scan_button.setEnabled(ready and not scanning and not connecting and not connected)
        self.clear_button.setEnabled(not connected and not scanning)
        self.connect_button.setEnabled(bool(self._selected_device) and not connecting and ready)
        self.filter_input.setEnabled(not connected)
        self.serial_config_panel.setEnabled(not connected)
        self.ble_mode_button.setEnabled(not scanning and not connecting and not connected)
        self.serial_mode_button.setEnabled(not scanning and not connecting and not connected)
        self.read_button.setEnabled(not serial_mode and connected and bool(self._selected_characteristic()))
        self.subscribe_button.setEnabled(not serial_mode and connected and bool(self._selected_characteristic()))
        self.write_characteristic.setEnabled(not serial_mode and connected and self.write_characteristic.count() > 0)
        self.send_button.setEnabled(
            connected and (serial_mode or bool(self.write_characteristic.currentData())) and not connecting
        )
        characteristic = self._selected_characteristic()
        properties = self._characteristic_properties.get(characteristic, []) if characteristic else []
        if not serial_mode and characteristic and "read" not in properties:
            self.read_button.setEnabled(False)
        if not serial_mode and characteristic and not {"notify", "indicate"}.intersection(properties):
            self.subscribe_button.setEnabled(False)
        self.subscribe_button.setText("取消订阅" if characteristic in self._subscribed else "订阅通知")

    @staticmethod
    def _timestamp() -> str:
        return datetime.now().strftime("%H:%M:%S.%f")[:-3]

    @staticmethod
    def _count_value(text: str) -> int:
        return int(text.split()[-1])

    def closeEvent(self, event) -> None:
        running_threads = []
        for thread, worker in (
            (self._ble_thread, self._ble_worker),
            (self._serial_thread, self._serial_worker),
        ):
            if thread.isRunning():
                worker.stop()
                thread.quit()
                running_threads.append(thread)
        for thread in running_threads:
            if not thread.wait(5000):
                self.statusBar().showMessage("正在安全断开通信连接，请稍后再次关闭窗口", 0)
                event.ignore()
                return
        self._traffic_logger.close()
        event.accept()

