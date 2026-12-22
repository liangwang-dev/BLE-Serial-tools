from __future__ import annotations

from collections.abc import Iterable

from app.ble.models import DeviceInfo


def matches_name_filter(
    devices: Iterable[DeviceInfo], keyword: str, sort_by_signal: bool = True
) -> list[DeviceInfo]:
    """按名称关键字过滤。sort_by_signal 为 False 时保持传入的先后顺序。"""
    keyword = keyword.strip().casefold()
    matched = [device for device in devices if not keyword or keyword in device.display_name.casefold()]
    if sort_by_signal:
        matched.sort(key=lambda item: (item.rssi is None, -(item.rssi or 0)))
    return matched
