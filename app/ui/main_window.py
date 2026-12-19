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
    QStackedWidget,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.ble.models import DeviceInfo
from app.ble.worker import BleWorker
from app.config import APP_NAME, APP_VERSION, application_dir, resource_dir
from app.core.data_utils import DISPLAY_FORMATS, bytes_to_hex, bytes_to_preview, format_payload, parse_payload
from app.core.device_filter import matches_name_filter
from app.core.network_utils import is_ip_address
from app.core.traffic_logger import LOG_ERROR_PREFIX, TrafficLogger
from app.transport.base import WorkerThread
from app.transport.network_worker import NETWORK_PROTOCOLS, NetworkWorker
from app.transport.serial_worker import SerialWorker
from app.ui.modes import MODE_SPECS, ModeSpec
from app.ui.widgets import DeviceCard, LogoBadge, ToggleSwitch


ROLE_ADDRESS = Qt.UserRole + 1
ROLE_KIND = Qt.UserRole + 2
ROLE_UUID = Qt.UserRole + 3
ROLE_PROPERTIES = Qt.UserRole + 4

CONSOLE_SOFT_LIMIT = 4000     # 监视器行数超过后，一次性裁掉最旧的一半
CONSOLE_KEEP_LINES = 2000


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} — BLE / 串口 / 网络调试工具 {APP_VERSION}")
        self.resize(1280, 800)
        self.setMinimumSize(1080, 680)

        self._devices: dict[str, DeviceInfo] = {}
        self._selected_device: DeviceInfo | None = None
        self._clicked_address: str | None = None
        self._connected_device: DeviceInfo | None = None
        self._services = []
        self._characteristic_items: dict[str, list[QTreeWidgetItem]] = {}
        self._characteristic_properties: dict[str, list[str]] = {}
        self._subscribed: set[str] = set()
        self._mode = "ble"
        self._spec: ModeSpec = MODE_SPECS[self._mode]
        self._local_addresses: list[str] = []
        self._ble_ready = False
        self._serial_ready = False
        self._network_ready = False
        self._scanning = False
        self._connecting = False
        self._rx_bytes = 0
        self._tx_bytes = 0
        self._traffic_logger = TrafficLogger()
        self._ble_worker = BleWorker(self._traffic_logger)
        self._serial_worker = SerialWorker(self._traffic_logger)
        self._network_worker = NetworkWorker(self._traffic_logger)
        self._worker_threads = [
            (WorkerThread(worker), worker)
            for worker in (self._ble_worker, self._serial_worker, self._network_worker)
        ]
        for thread, worker in self._worker_threads:
            thread.setParent(self)
            worker.moveToThread(thread)
        self._worker = self._ble_worker

        self._build_ui()
        self._connect_signals()
        for thread, _worker in self._worker_threads:
            thread.start()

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
        self.network_mode_button = QPushButton("网络 TCP / UDP")
        self.mode_buttons = {
            "ble": self.ble_mode_button,
            "serial": self.serial_mode_button,
            "network": self.network_mode_button,
        }
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        for bar_key, button in self.mode_buttons.items():
            button.setCheckable(True)
            self.mode_group.addButton(button)
            button.clicked.connect(lambda _checked=False, key=bar_key: self._switch_mode(key))
        self.ble_mode_button.setChecked(True)
        for button in self.mode_buttons.values():
            layout.addWidget(button)
        layout.addStretch(1)
        return bar

    def _build_serial_config(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("configPanel")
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

    def _build_network_config(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("configPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        protocol_row = QHBoxLayout()
        protocol_row.addWidget(QLabel("协议类型"))
        self.protocol_combo = QComboBox()
        for key, session_type in NETWORK_PROTOCOLS.items():
            self.protocol_combo.addItem(session_type.label, key)
        self.protocol_combo.currentIndexChanged.connect(self._on_protocol_changed)
        protocol_row.addWidget(self.protocol_combo, 1)
        layout.addLayout(protocol_row)

        self.remote_host_input = self._build_address_combo("IP 地址或域名")
        self.remote_port_input = self._build_port_input()
        self.listen_address_input = self._build_address_combo()
        self.listen_port_input = self._build_port_input()
        self.udp_bind_address_input = self._build_address_combo()
        self.udp_bind_port_input = self._build_port_input()
        self.udp_target_host_input = self._build_address_combo("留空则回复给最近一次收到数据的来源")
        self.udp_target_port_input = self._build_port_input()
        for combo in (self.listen_address_input, self.udp_bind_address_input):
            combo.addItem("0.0.0.0")
            combo.setCurrentText("0.0.0.0")

        self.network_pages = QStackedWidget()
        self.network_pages.addWidget(self._build_form_page(
            ("远程地址", self.remote_host_input), ("远程端口", self.remote_port_input),
        ))
        self.network_pages.addWidget(self._build_form_page(
            ("监听地址", self.listen_address_input), ("监听端口", self.listen_port_input),
        ))
        self.network_pages.addWidget(self._build_form_page(
            ("本地地址", self.udp_bind_address_input), ("本地端口", self.udp_bind_port_input),
            ("目标地址", self.udp_target_host_input), ("目标端口", self.udp_target_port_input),
        ))
        # 堆叠容器默认按最高的页面取高度，改为贴合当前页面，避免较矮的页面下方留白
        self.network_pages.currentChanged.connect(self._fit_network_page)
        self._fit_network_page(self.network_pages.currentIndex())
        layout.addWidget(self.network_pages)

        self.local_ip_label = QLabel("本机 IP：检测中…")
        self.local_ip_label.setObjectName("muted")
        self.local_ip_label.setWordWrap(True)
        self.local_ip_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.local_ip_label)
        panel.hide()
        return panel

    @staticmethod
    def _build_address_combo(placeholder: str = "") -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.NoInsert)
        combo.lineEdit().setPlaceholderText(placeholder)
        return combo

    @staticmethod
    def _build_port_input() -> QSpinBox:
        port = QSpinBox()
        port.setRange(1, 65535)
        port.setValue(8080)
        return port

    @staticmethod
    def _build_form_page(*fields: tuple[str, QWidget]) -> QWidget:
        page = QWidget()
        layout = QGridLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(8)
        layout.setColumnStretch(1, 1)
        for row, (label, field) in enumerate(fields):
            layout.addWidget(QLabel(label), row, 0)
            layout.addWidget(field, row, 1)
        return page

    def _fit_network_page(self, index: int) -> None:
        self.network_pages.setFixedHeight(self.network_pages.widget(index).sizeHint().height())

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
        subtitle = QLabel("蓝牙 / 串口 / 网络调试工具")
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
        self.network_config_panel = self._build_network_config()
        layout.addWidget(self.serial_config_panel)
        layout.addWidget(self.network_config_panel)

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
        self.device_list.itemClicked.connect(self._on_device_clicked)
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
        self.log_toggle.setToolTip("默认关闭。仅保存实际收发的数据（BLE / 串口 / 网络），不记录界面状态")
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
        self.status_panel = self._build_status_panel()
        gatt_layout.addWidget(self.status_panel, 1)
        self.status_panel.hide()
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

    def _build_status_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("statusPanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)
        self.status_title = QLabel("连接状态")
        self.status_title.setObjectName("deviceTitle")
        layout.addWidget(self.status_title)
        self.status_peer_label = QLabel("未连接")
        self.status_peer_label.setObjectName("muted")
        self.status_config_label = QLabel("")
        self.status_config_label.setObjectName("muted")
        self.status_config_label.setWordWrap(True)
        self.status_stats_label = QLabel("RX  0 字节    TX  0 字节")
        self.status_stats_label.setObjectName("muted")
        layout.addWidget(self.status_peer_label)
        layout.addWidget(self.status_config_label)
        layout.addWidget(self.status_stats_label)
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

        option_row = QHBoxLayout()
        option_row.setSpacing(6)
        display_label = QLabel("显示")
        display_label.setObjectName("muted")
        self.display_format = QComboBox()
        self.display_format.addItems(DISPLAY_FORMATS)
        self.display_format.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.display_format.setToolTip("监视器中收发内容的显示方式")
        option_row.addWidget(display_label)
        option_row.addWidget(self.display_format)
        option_row.addStretch(1)
        option_row.addWidget(font_size_label)
        option_row.addWidget(self.console_font_size)
        console_layout.addLayout(option_row)

        self.console = QTextEdit()
        self.console.setObjectName("console")
        self.console.setReadOnly(True)
        self._set_console_font_size(self.console_font_size.value())
        console_layout.addWidget(self.console, 1)
        panel_layout.addWidget(console_panel, 1)
        return panel_layout

    def _connect_signals(self) -> None:
        for worker in (self._ble_worker, self._serial_worker, self._network_worker):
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
        self._network_worker.local_addresses.connect(self._on_local_addresses)

    def _on_worker_ready(self) -> None:
        if self.sender() is self._ble_worker:
            self._ble_ready = True
        elif self.sender() is self._serial_worker:
            self._serial_ready = True
        elif self.sender() is self._network_worker:
            self._network_ready = True
        else:
            return
        self._update_controls()
        if self.sender() is self._worker:
            self.statusBar().showMessage(self._spec.ready_message, 5000)
            if self.sender() is self._serial_worker:
                self._serial_worker.refresh_ports()
            elif self.sender() is self._network_worker:
                self._network_worker.query_local_addresses()

    def _start_scan(self) -> None:
        if self._connected_device:
            return
        self.scan_button.setEnabled(False)
        self.scan_button.setText(self._spec.scanning_text)
        self.statusBar().showMessage(self._spec.scan_status, 0)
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
        self.scan_button.setText(self._spec.scanning_text if scanning else self._spec.scan_text)
        self._update_controls()

    def _on_scan_finished(self) -> None:
        if self.sender() is not self._worker:
            return
        if not self._devices:
            self._append_console(self._spec.scan_empty, "#8292ab")
        self.statusBar().showMessage(self._spec.scan_done.format(count=len(self._devices)), 6000)

    def _on_devices_updated(self, devices: list[DeviceInfo]) -> None:
        if self.sender() is not self._worker:
            return
        previous = self._selected_device.address if self._selected_device else None
        self._devices = {device.address: device for device in devices}
        if self._mode == "tcp_server" and self._connected_device and previous and previous not in self._devices:
            # 选中的发送目标断开后，之后的数据会改成群发，这里明确提示，避免发错对象
            self._append_console(f"发送目标 {previous} 已断开，之后的数据将群发给其余客户端", "#fbbf24")
        self._refresh_device_list()

    def _refresh_device_list(self) -> None:
        selected_address = self._selected_device.address if self._selected_device else None
        self.device_list.clear()
        spec = self._spec
        filtered = matches_name_filter(self._devices.values(), self.filter_input.text())
        filtering = bool(self.filter_input.text().strip())
        self.device_count.setText(
            f"{len(filtered)} / {len(self._devices)} {spec.unit}" if filtering else f"{len(filtered)} {spec.unit}"
        )
        selected_item = None
        for device in filtered:
            item = QListWidgetItem()
            item.setData(ROLE_ADDRESS, device.address)
            item.setSizeHint(QSize(250, 82))
            card = DeviceCard(
                device.display_name,
                spec.peer_label or device.address,
                device.rssi,
                status_text=spec.card_status,
            )
            self.device_list.addItem(item)
            self.device_list.setItemWidget(item, card)
            if device.address == selected_address:
                selected_item = item
        if selected_item:
            self.device_list.setCurrentItem(selected_item)
        elif self._spec.worker == "network":
            # 网络模式的列表只在用户点击时选中：列表重建时 Qt 会自动选中第一项，
            # 那会让发送目标悄悄换到另一台设备上。
            self.device_list.setCurrentRow(-1)
        self._sync_selection()

    def _clear_devices(self) -> None:
        if self._connected_device:
            self.statusBar().showMessage("请先断开当前设备再清空列表", 4000)
            return
        self._devices.clear()
        self._selected_device = None
        self._refresh_device_list()
        self._update_connection_card()

    def _on_device_selected(self) -> None:
        self._sync_selection()

    def _sync_selection(self) -> None:
        """按列表当前的实际选中项同步发送目标。列表重建时信号的先后顺序不可靠，所以每次重建后都显式调用。"""
        item = self.device_list.currentItem()
        self._selected_device = self._devices.get(item.data(ROLE_ADDRESS)) if item else None
        if not self._selected_device:
            self._clicked_address = None
        if not self._connected_device:
            self._update_connection_card()
        self._update_card_selection()
        self._update_controls()

    def _on_device_clicked(self, item: QListWidgetItem) -> None:
        # TCP 服务端：再点一次已选中的客户端即取消选择，之后的发送回到群发
        address = item.data(ROLE_ADDRESS)
        if self._mode == "tcp_server" and address == self._clicked_address:
            self.device_list.setCurrentRow(-1)
        else:
            self._clicked_address = address

    def _update_card_selection(self) -> None:
        """列表项的选中状态不会传给项内的卡片，这里同步到卡片属性上，样式表的高亮才会生效。"""
        for row in range(self.device_list.count()):
            item = self.device_list.item(row)
            card = self.device_list.itemWidget(item)
            if card is not None:
                card.setProperty("selected", item.isSelected())
                card.style().unpolish(card)
                card.style().polish(card)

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
        if self._spec.worker == "network":
            try:
                options = self._network_options()
            except ValueError as exc:
                QMessageBox.warning(self, "配置无效", str(exc))
                return
            address = ""
        elif self._selected_device:
            address = self._selected_device.address
            options = self._serial_options() if self._mode == "serial" else None
        else:
            return
        self._connecting = True
        self.connect_button.setEnabled(False)
        self._update_controls()
        self._worker.connect_device(address, options)

    def _serial_options(self) -> dict:
        return {
            "baudrate": int(self.baudrate_combo.currentText()),
            "bytesize": int(self.databits_combo.currentText()),
            "parity": self.parity_combo.currentData(),
            "stopbits": float(self.stopbits_combo.currentData()),
        }

    def _network_options(self) -> dict:
        """读取并校验网络配置面板，配置无效时抛出 ValueError。"""
        if self._mode == "tcp_client":
            host = self.remote_host_input.currentText().strip()
            if not host:
                raise ValueError("请输入远程地址")
            return {"protocol": self._mode, "host": host, "port": self.remote_port_input.value()}
        if self._mode == "tcp_server":
            return {
                "protocol": self._mode,
                "host": self._bind_address(self.listen_address_input, "监听地址"),
                "port": self.listen_port_input.value(),
            }
        target_host = self.udp_target_host_input.currentText().strip()
        return {
            "protocol": self._mode,
            "host": self._bind_address(self.udp_bind_address_input, "绑定地址"),
            "port": self.udp_bind_port_input.value(),
            "target_host": target_host,
            "target_port": self.udp_target_port_input.value() if target_host else 0,
        }

    def _bind_address(self, combo: QComboBox, label: str) -> str:
        address = combo.currentText().strip() or "0.0.0.0"
        if not is_ip_address(address):
            raise ValueError(f"{label}无效：{address}")
        return address

    def _remember_choices(self) -> None:
        """把本次填写的地址留在下拉框中，下次可以直接选择。"""
        for combo in (
            self.remote_host_input,
            self.listen_address_input,
            self.udp_bind_address_input,
            self.udp_target_host_input,
        ):
            text = combo.currentText().strip()
            if text and combo.findText(text) < 0:
                combo.insertItem(0, text)

    def _on_protocol_changed(self) -> None:
        protocol = self.protocol_combo.currentData()
        self.network_pages.setCurrentIndex(self.protocol_combo.currentIndex())
        if self._spec.worker == "network" and protocol != self._mode and not self._switch_mode(protocol):
            self.protocol_combo.blockSignals(True)
            self.protocol_combo.setCurrentIndex(self.protocol_combo.findData(self._mode))
            self.network_pages.setCurrentIndex(self.protocol_combo.currentIndex())
            self.protocol_combo.blockSignals(False)

    def _on_local_addresses(self, addresses: list[str]) -> None:
        # 检测到的地址可能已经失效，重建下拉框时不保留；手动填写过的地址则保留
        detected = {"0.0.0.0", *self._local_addresses, *addresses}
        self._local_addresses = list(addresses)
        for combo in (self.listen_address_input, self.udp_bind_address_input):
            typed = [combo.itemText(index) for index in range(combo.count()) if combo.itemText(index) not in detected]
            current = combo.currentText()
            combo.clear()
            combo.addItem("0.0.0.0")
            combo.addItems([*self._local_addresses, *typed])
            combo.setCurrentText(current)
        self.local_ip_label.setText("本机 IP：" + ("、".join(self._local_addresses) or "未检测到"))

    def _on_connection_busy(self, busy: bool) -> None:
        if self.sender() is not self._worker:
            return
        self._connecting = busy
        self.connection_hint.setText("正在连接…" if busy else ("已连接" if self._connected_device else "未连接"))
        self._update_controls()

    def _on_connected(self, connected: bool, address: str, name: str) -> None:
        if self.sender() is not self._worker:
            return
        if connected:
            self._connected_device = self._selected_device or DeviceInfo(address, name or address)
            self._rx_bytes = 0
            self._tx_bytes = 0
            # 连接成功才把填过的地址留在下拉框里，输错的地址不会被记住
            if self._spec.worker == "network":
                self._remember_choices()
            self._append_console(
                self._spec.connected_message.format(name=self._connected_device.display_name, address=address),
                "#34d399",
            )
            self.statusBar().showMessage("连接成功", 5000)
        else:
            if self._connected_device:
                self._append_console("连接已断开", "#fbbf24")
            self._connected_device = None
            self._services = []
            self._subscribed.clear()
            self._characteristic_items.clear()
            self._characteristic_properties.clear()
            self.service_tree.clear()
            self.write_characteristic.clear()
            self.service_count.setText("连接后自动显示")
            self.statusBar().showMessage("连接已断开", 5000)
        self._update_status_panel()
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
                    # 下拉框只有一行高，完整 UUID 放到提示里，避免两行文字被截断
                    label = characteristic.description
                    if label != characteristic.uuid:
                        label = f"{label} · {characteristic.uuid[:8]}"
                    self.write_characteristic.addItem(label, characteristic.uuid)
                    self.write_characteristic.setItemData(
                        self.write_characteristic.count() - 1, characteristic.uuid, Qt.ToolTipRole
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
        self._append_console(
            f"[{self._timestamp()}] RX {operation.upper()}  {characteristic}\n"
            f"      {format_payload(value, self.display_format.currentText())}",
            "#34d399",
        )
        self.rx_count.setText(f"RX  {self._count_value(self.rx_count.text()) + 1}")
        self._update_status_panel()

    def _send_data(self) -> None:
        if not self._connected_device:
            return
        if self._spec.show_gatt:
            target = self.write_characteristic.currentData()
            if not target:
                return
        elif self._mode == "tcp_server":
            # 选中了某个客户端就只发给它，否则群发
            target = self._selected_device.address if self._selected_device else ""
        else:
            target = "SERIAL" if self._mode == "serial" else ""
        text = self.send_input.toPlainText()
        try:
            data = parse_payload(text, self.data_format.currentText())
            if not data:
                raise ValueError("发送内容不能为空")
            if len(data) > self._spec.send_limit:
                raise ValueError(f"单次发送不能超过 {self._spec.send_limit} 字节")
        except ValueError as exc:
            QMessageBox.warning(self, "数据格式错误", str(exc))
            return
        self.send_button.setEnabled(False)
        response = self._spec.show_gatt and self.response_checkbox.isChecked()
        self._worker.write(target, data, response)

    def _on_write_result(self, characteristic: str, success: bool, message: str, data: bytes) -> None:
        if self.sender() is not self._worker:
            return
        if success:
            self._tx_bytes += len(data)
            self._append_console(
                f"[{self._timestamp()}] TX {self._spec.tx_operation}  {characteristic}\n"
                f"      {format_payload(data, self.display_format.currentText())}",
                "#60a5fa",
            )
            self.tx_count.setText(f"TX  {self._count_value(self.tx_count.text()) + 1}")
        self.statusBar().showMessage(message, 4000)
        self._update_status_panel()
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
        self._update_status_panel()

    def _set_console_font_size(self, size: int) -> None:
        self.console.setStyleSheet(f"QTextEdit#console {{ font-size: {size}px; }}")

    def _append_console(self, text: str, color: str) -> None:
        timestamp = f"[{self._timestamp()}] " if not text.startswith("[") else ""
        self.console.append(
            f'<span style="color:{color}">{html.escape(timestamp + text)}</span>'
        )
        document = self.console.document()
        if document.blockCount() > CONSOLE_SOFT_LIMIT:
            # 用 maximumBlockCount 限制行数时，每追加一行都要重排整个文档，用久了每条的耗时接近 5 倍；
            # 改为攒到阈值后一次性裁掉最旧的一半，裁剪一次只要几毫秒。
            document.setMaximumBlockCount(CONSOLE_KEEP_LINES)
            document.setMaximumBlockCount(0)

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

    def _switch_mode(self, mode: str) -> bool:
        """mode 为 MODE_SPECS 的键；network 表示网络模式下当前选中的协议。返回是否切换成功。"""
        if mode == "network":
            mode = self.protocol_combo.currentData()
        if mode == self._mode:
            return True
        if self._connected_device or getattr(self, "_scanning", False) or getattr(self, "_connecting", False):
            self._sync_mode_buttons()
            self.statusBar().showMessage("请先断开连接或等待当前操作完成", 4000)
            return False
        self._mode = mode
        self._spec = MODE_SPECS[mode]
        self._worker = self._worker_for(mode)
        self._devices.clear()
        self._selected_device = None
        self._clicked_address = None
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
        self._apply_mode_spec()
        self._sync_mode_buttons()
        self.statusBar().showMessage(self._spec.mode_message, 5000)
        if self._mode == "serial":
            if self._serial_ready:
                self._serial_worker.refresh_ports()
        elif self._spec.worker == "network" and self._network_ready:
            self._network_worker.query_local_addresses()
        return True

    def _worker_for(self, mode: str):
        return {"ble": self._ble_worker, "serial": self._serial_worker, "network": self._network_worker}[
            MODE_SPECS[mode].worker
        ]

    def _sync_mode_buttons(self) -> None:
        for bar_key, button in self.mode_buttons.items():
            button.setChecked(bar_key == self._spec.bar_key)

    def _apply_mode_spec(self) -> None:
        spec = self._spec
        stream_layout = not spec.show_gatt
        # 先归位面板再设置可见性：控件更换父级后会被隐藏，之后 show 才会立即生效
        self._arrange_mode_panels(stream_layout)
        self.serial_config_panel.setVisible(spec.worker == "serial")
        self.network_config_panel.setVisible(spec.worker == "network")
        self.gatt_header_widget.setVisible(spec.show_gatt)
        self.gatt_toolbar_widget.setVisible(spec.show_gatt)
        self.service_tree.setVisible(spec.show_gatt)
        self.status_panel.setVisible(stream_layout)
        self.write_characteristic_label.setVisible(spec.show_gatt)
        self.write_characteristic.setVisible(spec.show_gatt)
        self.response_checkbox.setVisible(spec.show_gatt)
        self.scan_button.setVisible(bool(spec.scan_text))
        self.send_input.setFixedHeight(124 if stream_layout else 104)
        self.status_title.setText(spec.status_title)
        self.filter_title.setText(spec.filter_title)
        self.filter_input.setPlaceholderText(spec.filter_placeholder)
        self.list_title.setText(spec.list_title)
        self.device_list.setToolTip("再点一次已选中的客户端可取消选择，之后的发送回到群发" if spec.key == "tcp_server" else "")
        self.hint.setText(spec.hint)
        self.scan_button.setText(spec.scan_text)
        QTimer.singleShot(0, lambda: self.workspace_splitter.setSizes(spec.splitter_sizes))
        self._refresh_device_list()
        self._update_connection_card()
        self._update_status_panel()
        self._update_controls()

    def _arrange_mode_panels(self, stream_layout: bool) -> None:
        gatt_layout = self.gatt_panel.layout()
        data_layout = self.data_panel.layout()
        if stream_layout:
            if self.console_panel.parent() is self.data_panel:
                data_layout.removeWidget(self.console_panel)
                gatt_layout.insertWidget(4, self.console_panel, 1)
            if self.status_panel.parent() is self.gatt_panel:
                gatt_layout.removeWidget(self.status_panel)
                data_layout.insertWidget(1, self.status_panel, 1)
        else:
            if self.console_panel.parent() is self.gatt_panel:
                gatt_layout.removeWidget(self.console_panel)
                data_layout.insertWidget(1, self.console_panel, 1)
            if self.status_panel.parent() is self.data_panel:
                data_layout.removeWidget(self.status_panel)
                gatt_layout.insertWidget(4, self.status_panel, 1)

    def _update_status_panel(self) -> None:
        if self._spec.layout != "stream":
            return
        device = self._connected_device
        idle_name, idle_hint = self._spec.status_idle
        self.status_peer_label.setText(
            f"{device.display_name} ({device.address})" if device else idle_name
        )
        self.status_config_label.setText(self._connection_summary() if device else idle_hint)
        self.status_stats_label.setText(f"RX  {self._rx_bytes} 字节    TX  {self._tx_bytes} 字节")

    def _connection_summary(self) -> str:
        if self._mode == "serial":
            options = self._serial_options()
            parity_text = self.parity_combo.currentText()
            return f"{options['baudrate']} baud · {options['bytesize']} 数据位 · {parity_text} · {options['stopbits']:g} 停止位"
        if self._mode == "tcp_client":
            return f"远程 {self.remote_host_input.currentText().strip()}:{self.remote_port_input.value()}"
        local_ip = "、".join(self._local_addresses) or "未检测到"
        if self._mode == "tcp_server":
            return f"监听 {self._connected_device.address} · 本机 IP {local_ip}"
        target_host = self.udp_target_host_input.currentText().strip()
        target = f"目标 {target_host}:{self.udp_target_port_input.value()}" if target_host else "回复最近来源"
        return f"绑定 {self._connected_device.address} · {target} · 本机 IP {local_ip}"

    def _update_connection_card(self) -> None:
        device = self._connected_device or self._selected_device
        if device:
            self.connection_name.setText(device.display_name)
            self.connection_address.setText(device.address)
        else:
            self.connection_name.setText(self._spec.idle_name)
            self.connection_address.setText(self._spec.idle_hint)
        connected = bool(self._connected_device)
        self.connection_avatar.setText(self._spec.avatar)
        self.header_status.setText("已连接" if connected else "未连接")
        self.header_status.setObjectName("statusConnected" if connected else "statusDisconnected")
        self.header_status.style().unpolish(self.header_status)
        self.header_status.style().polish(self.header_status)
        self.connect_button.setText(self._spec.disconnect_text if connected else self._spec.connect_text)
        self.connect_button.setObjectName("dangerButton" if connected else "primaryButton")
        self.connect_button.style().unpolish(self.connect_button)
        self.connect_button.style().polish(self.connect_button)
        self.connection_hint.setText("已连接" if connected else "未连接")

    def _update_controls(self) -> None:
        spec = self._spec
        scanning = getattr(self, "_scanning", False)
        connecting = getattr(self, "_connecting", False)
        connected = bool(self._connected_device)
        gatt = spec.show_gatt
        network = spec.worker == "network"
        ready = {
            "ble": self._ble_ready,
            "serial": self._serial_ready,
            "network": self._network_ready,
        }[spec.worker]
        self.scan_button.setEnabled(bool(spec.scan_text) and ready and not scanning and not connecting and not connected)
        self.clear_button.setEnabled(not connected and not scanning)
        # 网络模式不依赖列表选择，直接按配置面板连接
        self.connect_button.setEnabled(ready and not connecting and (connected or network or bool(self._selected_device)))
        self.filter_input.setEnabled(not connected)
        self.serial_config_panel.setEnabled(not connected)
        self.network_config_panel.setEnabled(not connected)
        self.protocol_combo.setEnabled(not connected and not connecting)
        for button in self.mode_buttons.values():
            button.setEnabled(not scanning and not connecting and not connected)
        self.read_button.setEnabled(gatt and connected and bool(self._selected_characteristic()))
        self.subscribe_button.setEnabled(gatt and connected and bool(self._selected_characteristic()))
        self.write_characteristic.setEnabled(gatt and connected and self.write_characteristic.count() > 0)
        # 没有可发送的对象时禁用发送：TCP 服务端尚无客户端，UDP 既没有目标地址也没收到过数据
        sendable = {
            "tcp_server": bool(self._devices),
            "udp": bool(self.udp_target_host_input.currentText().strip() or self._devices),
        }.get(self._mode, True)
        self.send_button.setEnabled(
            connected and not connecting and sendable and (not gatt or bool(self.write_characteristic.currentData()))
        )
        characteristic = self._selected_characteristic()
        properties = self._characteristic_properties.get(characteristic, []) if characteristic else []
        if gatt and characteristic and "read" not in properties:
            self.read_button.setEnabled(False)
        if gatt and characteristic and not {"notify", "indicate"}.intersection(properties):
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
        for thread, worker in self._worker_threads:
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

