from __future__ import annotations

from collections.abc import Iterable

from app.ble.models import DeviceInfo


def matches_name_filter(devices: Iterable[DeviceInfo], keyword: str) -> list[DeviceInfo]:
    keyword = keyword.strip().casefold()
    if not keyword:
        return sorted(devices, key=lambda item: (item.rssi is None, -(item.rssi or 0)))
    return sorted(
        (device for device in devices if keyword in device.display_name.casefold()),
        key=lambda item: (item.rssi is None, -(item.rssi or 0)),
    )
