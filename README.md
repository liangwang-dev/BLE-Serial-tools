# Link Studio — BLE / 串口通用上位机

Link Studio 是一个基于 Python + PySide6 的桌面调试工具，提供 **BLE 低功耗蓝牙** 与 **串口（Serial）** 两种通信方式，可扫描设备、查看 GATT 服务与特征、收发数据，并将实际通信内容记录为日志。

界面采用深色主题，支持 BLE / 串口模式一键切换，适合嵌入式与蓝牙设备的日常调试。

## 功能特性

### BLE 蓝牙
- 扫描附近 BLE 设备，实时显示名称、地址与 RSSI 信号强度
- 按设备名称关键字过滤，结果按信号强度排序
- 连接设备后以树形结构展示 GATT 服务、特征与描述符
- 显示特征属性（读 / 写 / 通知等）、句柄与当前值
- 支持读取特征、订阅 / 取消订阅通知
- 支持向可写特征发送数据，可选择是否需要写入响应
- 扫描结果按轮次整体刷新，不会跨轮次累积重复设备

### 串口
- 自动枚举可用串口并显示端口描述
- 支持配置波特率、数据位、校验位、停止位
- 打开串口后可实时接收数据并发送数据
- 支持按串口名称 / 端口号过滤
- 串口模式下收发窗口加宽，可通过拖动分隔条自由调整布局

### 数据收发与监视
- 发送格式支持 **十六进制（HEX）** 与 **UTF-8 文本**
- HEX 输入支持空格、逗号、冒号、连字符分隔，也支持 `0x` 前缀
- 数据监视器显示收发内容，统计 RX / TX 次数
- 可调整监视器字号，支持一键清空
- 快捷键 `Ctrl + Enter` 快速发送

### 收发日志
- 默认关闭，可随时开关
- 开启后仅记录真实收发的数据，不记录界面状态
- 日志以 **JSONL** 格式保存，每条记录独立成行，可直接用文本编辑器打开
- 日志目录：程序所在目录下的 `logs/`，文件名为 `ble_traffic_YYYYMMDD.jsonl`
- 日志字段：`timestamp`、`direction`、`characteristic`、`operation`、`length`、`hex`、`ascii`

## 环境要求

- Windows 10 / 11
- Python 3.10 或更高版本（源码运行或打包时需要）
- 蓝牙功能需要电脑具备可用的 BLE 适配器

## 快速开始

### 方式一：双击启动（推荐）

双击项目根目录下的 `启动.bat`，脚本会自动完成：

1. 检查 Python 版本（需 3.10+）
2. 首次运行时创建隔离虚拟环境 `.venv` 并安装依赖（需要联网）
3. 启动程序

### 方式二：手动运行

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m app
```

## 打包为单文件 EXE

双击 `打包.bat`，脚本会使用 PyInstaller 构建便携版单文件程序：

- 输出文件：`dist\LinkStudio.exe`
- 目标电脑 **无需安装 Python 或任何依赖**，复制该 exe 即可运行
- 使用 `--windowed` 参数构建，启动时不会附带控制台窗口
- 图标与应用资源已内嵌

## 测试

项目包含单元测试与界面冒烟测试：

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

覆盖内容：HEX / UTF-8 数据解析、设备名称过滤、日志写入、BLE 工作线程、串口工作线程以及主窗口交互。

## 项目结构

```
ble_tool/
├─ app/
│  ├─ main.py                 # 程序入口，加载主题与图标
│  ├─ config.py               # 应用名称、版本、路径等配置
│  ├─ ble/
│  │  ├─ models.py            # 设备 / 服务 / 特征数据模型
│  │  └─ worker.py            # BLE 扫描、连接、读写、订阅后台逻辑
│  ├─ core/
│  │  ├─ data_utils.py        # HEX / UTF-8 数据解析与预览
│  │  ├─ device_filter.py     # 按名称过滤并按信号排序
│  │  └─ traffic_logger.py    # JSONL 收发日志
│  ├─ transport/
│  │  ├─ base.py              # 通信工作线程抽象基类
│  │  └─ serial_worker.py     # 串口通信后台逻辑
│  └─ ui/
│     ├─ main_window.py       # 主窗口与交互逻辑
│     └─ widgets.py           # 自定义控件（设备卡片、滑动开关等）
├─ resources/
│  ├─ app.ico                 # 应用图标
│  └─ styles.qss              # 深色主题样式
├─ tests/                     # 单元测试与界面冒烟测试
├─ 启动.bat                   # 一键启动
├─ 打包.bat                   # 一键打包单文件 EXE
└─ requirements.txt
```

## 技术栈

- [PySide6](https://pypi.org/project/PySide6/) — Qt for Python 图形界面
- [Bleak](https://pypi.org/project/bleak/) — 跨平台 BLE 客户端
- [pyserial](https://pypi.org/project/pyserial/) — 串口通信
- [PyInstaller](https://pypi.org/project/pyinstaller/) — 单文件打包

## 使用提示

- 双击左侧设备列表中的设备即可连接；串口模式下双击串口即可打开
- 切换 BLE / 串口模式时，当前模式的连接状态、收发统计与监视内容会被清空
- BLE 单次扫描持续 8 秒，期间可点击“清空”或等待扫描结束后重新扫描
- 若扫描不到设备，请确认蓝牙已开启、设备处于广播状态，并检查系统蓝牙权限
