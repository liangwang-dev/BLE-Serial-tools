from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable

RADIO_ON = "on"
RADIO_OFF = "off"
RADIO_DISABLED = "disabled"
RADIO_MISSING = "missing"
RADIO_UNKNOWN = "unknown"

# 电脑蓝牙不可用时给用户看的提示；已开启或读不到状态（UNKNOWN）时不需要提示
RADIO_HINTS = {
    RADIO_OFF: "电脑蓝牙未开启，请在系统设置中打开蓝牙",
    RADIO_DISABLED: "电脑蓝牙已被禁用，请关闭飞行模式或打开无线开关",
    RADIO_MISSING: "未检测到蓝牙适配器，请确认电脑带有蓝牙功能或已插入适配器",
}

try:
    # 和 bleak 在 Windows 上用的是同一套系统接口，这里读的是系统设置里那个蓝牙开关的状态
    from winrt.windows.devices.radios import Radio, RadioKind, RadioState
except ImportError:  # 非 Windows 平台，或安装时缺少该组件
    Radio = None


def classify_state(radios) -> str:
    """任一蓝牙射频开启即可用；都没开启时，优先提示用户自己能打开的那种情况。"""
    states = [radio.state for radio in radios if radio.kind == RadioKind.BLUETOOTH]
    for expected, state in (
        (RadioState.ON, RADIO_ON),
        (RadioState.OFF, RADIO_OFF),
        (RadioState.DISABLED, RADIO_DISABLED),
    ):
        if expected in states:
            return state
    return RADIO_UNKNOWN if states else RADIO_MISSING


class RadioWatcher:
    """读取电脑蓝牙射频的开关状态，并在系统里切换开关时发出通知。"""

    def __init__(self, on_change: Callable[[], None]) -> None:
        self._on_change = on_change
        self._registrations: list = []
        self._radios: list = []

    async def state(self) -> str:
        """返回当前状态，同时开始监听开关变化：有变化时调用 on_change（可能来自系统线程）。"""
        if Radio is None:
            return RADIO_UNKNOWN
        try:
            radios = [radio for radio in await Radio.get_radios_async() if radio.kind == RadioKind.BLUETOOTH]
        except Exception:
            # 读不到状态时按未知处理，不耽误正常使用；蓝牙真有问题时 bleak 报错里还会再提示一次
            return RADIO_UNKNOWN
        self.close()
        self._radios = radios
        for radio in radios:
            try:
                self._registrations.append((radio, radio.add_state_changed(self._changed)))
            except Exception:
                pass
        return classify_state(radios)

    def close(self) -> None:
        """停止监听。事件循环结束前必须调用，否则程序退出后系统仍可能回调进来。"""
        for radio, token in self._registrations:
            with contextlib.suppress(Exception):
                radio.remove_state_changed(token)
        self._registrations, self._radios = [], []

    def _changed(self, _radio, _args) -> None:
        try:
            self._on_change()
        except Exception:
            pass


def is_bluetooth_unavailable(state: str) -> bool:
    """已知电脑蓝牙不可用（关闭、被禁用或没有适配器）时返回 True。"""
    return state in RADIO_HINTS
