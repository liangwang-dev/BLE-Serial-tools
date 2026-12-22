from __future__ import annotations

from dataclasses import dataclass

STREAM_SEND_LIMIT = 65536      # 串口和 TCP 的单次发送上限（字节）；BLE 受单个属性长度限制，UDP 受单个数据报限制


@dataclass(frozen=True)
class ModeSpec:
    """一种通信模式的界面文案与行为开关，MainWindow 按当前模式查表。"""

    key: str
    worker: str                      # ble / serial / network：该模式使用哪个后台线程
    bar_key: str                     # 模式栏上对应的按钮
    layout: str                      # gatt：GATT 树 + 窄监视器；stream：状态面板 + 宽监视器
    avatar: str
    connect_text: str
    disconnect_text: str
    idle_name: str                   # 未选择设备 / 未连接时，连接卡片的标题
    idle_hint: str
    list_title: str
    filter_title: str
    filter_placeholder: str
    hint: str
    unit: str
    status_idle: tuple[str, str]     # 状态面板未连接时的两行文案
    splitter_sizes: tuple[int, int]
    scan_text: str = ""              # 为空表示该模式没有“扫描”
    scanning_text: str = ""
    scan_status: str = ""
    scan_done: str = ""
    scan_empty: str = ""
    ready_message: str = ""
    mode_message: str = ""
    peer_label: str = ""             # 网络对端卡片的第二行；为空时显示设备地址
    card_status: str | None = None
    status_title: str = "连接状态"
    connected_message: str = "已连接 {name} ({address})"
    tx_operation: str = "WRITE"     # 监视器中 TX 行显示的操作名
    send_limit: int = 512

    @property
    def show_gatt(self) -> bool:
        return self.layout == "gatt"


_NETWORK_READY_MESSAGE = "网络引擎已就绪 · 可以配置地址并连接"
_NETWORK_COMMON = {
    "worker": "network",
    "bar_key": "network",
    "layout": "stream",
    "filter_title": "地址过滤",
    "filter_placeholder": "输入 IP 或端口关键字，留空显示全部",
    "unit": "个",
    "splitter_sizes": (560, 430),
    "ready_message": _NETWORK_READY_MESSAGE,
    "status_title": "网络状态",
    "send_limit": STREAM_SEND_LIMIT,
    "tx_operation": "TCP",
}

MODE_SPECS: dict[str, ModeSpec] = {
    "ble": ModeSpec(
        key="ble",
        worker="ble",
        bar_key="ble",
        layout="gatt",
        avatar="BLE",
        connect_text="连接设备",
        disconnect_text="断开连接",
        idle_name="尚未选择设备",
        idle_hint="从左侧列表选择或双击设备进行连接",
        list_title="附近设备",
        filter_title="设备名称过滤",
        filter_placeholder="输入名称关键字，留空显示全部",
        hint="双击设备即可连接\n连接后可查看 GATT 服务、读取特征值并收发数据",
        unit="台",
        status_idle=("未连接", ""),
        splitter_sizes=(700, 370),
        scan_text="开始扫描",
        scanning_text="正在扫描…",
        scan_status="正在扫描附近的低功耗蓝牙设备…",
        scan_done="扫描完成 · 共发现 {count} 台设备",
        scan_empty="扫描完成，未发现蓝牙设备。请确认设备已开机且可被搜索。",
        ready_message="蓝牙引擎已就绪 · 可以开始扫描",
        mode_message="BLE 模式 · 点击“开始扫描”查找附近设备",
    ),
    "serial": ModeSpec(
        key="serial",
        worker="serial",
        bar_key="serial",
        layout="stream",
        avatar="COM",
        connect_text="打开串口",
        disconnect_text="断开串口",
        idle_name="尚未选择设备",
        idle_hint="从左侧列表选择或双击设备进行连接",
        list_title="可用串口",
        filter_title="串口名称过滤",
        filter_placeholder="输入串口名称或端口号，留空显示全部",
        hint="双击串口即可打开\n连接后可配置参数并收发数据",
        unit="个",
        status_idle=("未连接串口", "请选择串口并配置通信参数"),
        splitter_sizes=(560, 430),
        scan_text="刷新串口",
        scanning_text="正在刷新…",
        scan_status="正在刷新可用串口…",
        scan_done="刷新完成 · 共发现 {count} 个串口",
        scan_empty="未发现可用串口，请检查设备连接与驱动。",
        ready_message="串口引擎已就绪 · 可以刷新端口",
        mode_message="串口模式 · 点击“刷新串口”查找可用端口",
        card_status="串口",
        status_title="串口状态",
        send_limit=STREAM_SEND_LIMIT,
    ),
    "tcp_client": ModeSpec(
        key="tcp_client",
        avatar="TCP",
        connect_text="连接",
        disconnect_text="断开",
        idle_name="尚未连接",
        idle_hint="在左侧填写远程地址后点击连接",
        list_title="通信对端",
        hint="填写远程地址后点击“连接”\n连接后可收发数据",
        status_idle=("未连接", "请配置地址后点击连接"),
        mode_message="TCP 客户端 · 填写远程地址后点击“连接”",
        peer_label="TCP 服务端",
        card_status="TCP",
        **_NETWORK_COMMON,
    ),
    "tcp_server": ModeSpec(
        key="tcp_server",
        avatar="TCP",
        connect_text="开始监听",
        disconnect_text="停止监听",
        idle_name="尚未监听",
        idle_hint="在左侧配置监听端口后开始监听",
        list_title="已接入的客户端",
        hint="点击“开始监听”后等待设备接入\n选中某个客户端可单独发送，未选中则群发",
        status_idle=("未监听", "请配置监听端口后点击“开始监听”"),
        mode_message="TCP 服务端 · 配置监听端口后点击“开始监听”",
        peer_label="TCP 客户端",
        card_status="TCP",
        connected_message="{name}已开始监听 ({address})",
        **_NETWORK_COMMON,
    ),
    "udp": ModeSpec(
        key="udp",
        avatar="UDP",
        connect_text="打开端口",
        disconnect_text="关闭端口",
        idle_name="端口未打开",
        idle_hint="在左侧配置本地端口后打开",
        list_title="通信对端",
        hint="打开本地端口后即可收发数据\n目标留空时回复给最近一次的来源",
        status_idle=("端口未打开", "请配置本地端口后点击“打开端口”"),
        mode_message="UDP · 配置本地端口后点击“打开端口”",
        peer_label="UDP 对端",
        card_status="UDP",
        connected_message="{name}已打开端口 ({address})",
        **{**_NETWORK_COMMON, "send_limit": 65507, "tx_operation": "UDP"},
    ),
}
