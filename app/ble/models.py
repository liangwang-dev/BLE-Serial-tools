from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class DeviceInfo:
    address: str
    name: str
    rssi: int | None = None

    @property
    def display_name(self) -> str:
        return self.name or "未知蓝牙设备"


@dataclass
class DescriptorInfo:
    uuid: str
    handle: int


@dataclass
class CharacteristicInfo:
    uuid: str
    description: str
    properties: list[str] = field(default_factory=list)
    handle: int = 0
    value_handle: int = 0
    descriptors: list[DescriptorInfo] = field(default_factory=list)
    value: bytes | None = None
    value_error: str = ""


@dataclass
class ServiceInfo:
    uuid: str
    description: str
    handle: int
    end_handle: int
    characteristics: list[CharacteristicInfo] = field(default_factory=list)
