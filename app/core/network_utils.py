from __future__ import annotations

import ctypes
import ipaddress
import socket
import sys
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class LocalAddressInfo:
    """一个本机 IPv4 地址及所属网卡的信息，供界面区分真正的联网网卡和虚拟网卡。"""

    address: str
    adapter: str = ""
    description: str = ""
    status: str = ""
    is_virtual: bool = False
    is_primary: bool = False
    is_up: bool = True


# IF_OPER_STATUS（winifdef.h）对应到界面文字
_OPER_STATUS = {
    1: "已连接",
    2: "已断开",
    3: "测试中",
    4: "未知",
    5: "休眠中",
    6: "未插入",
    7: "下层已断开",
}

# 虚拟网卡常见名称 / 描述关键字，默认不放进监听和绑定地址列表
_VIRTUAL_KEYWORDS = (
    "virtual", "vmware", "vmnet", "hyper-v", "vethernet", "virtualbox", "vbox",
    "docker", "wsl", "tap-windows", "tap adapter", "wintun", "wireguard", "tailscale",
    "zerotier", "openvpn", "vpn", "hamachi", "radmin", "npcap", "loopback", "pseudo",
    "teredo", "isatap", "wi-fi direct", "wifi direct", "hosted network", "bluetooth",
    "sangfor", "easyconnect", "softether", "clash", "sing-box", "utun",
)

# IF_TYPE（ipifcons.h）：PPP、软件回环、属性虚拟网卡、隧道都属于虚拟/非物理连接
_VIRTUAL_IFTYPES = {23, 24, 53, 131}


def is_ip_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _default_route_ipv4() -> str | None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # UDP 的 connect 不会发包，只是让系统选出默认路由使用的源地址
        probe.connect(("8.8.8.8", 80))
        return probe.getsockname()[0]
    except OSError:
        return None
    finally:
        probe.close()


def local_ipv4_addresses() -> list[str]:
    """本机 IPv4 地址，默认路由所在网卡排在最前。"""
    addresses: list[str] = []
    primary = _default_route_ipv4()
    if primary:
        addresses.append(primary)
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_DGRAM)
    except (OSError, UnicodeError):
        infos = []
    for info in infos:
        if info[4][0] not in addresses:
            addresses.append(info[4][0])
    return [address for address in addresses if _is_lan_address(address)]


def local_address_infos() -> list[LocalAddressInfo]:
    """本机 IPv4 地址及网卡信息，默认出口排在最前，其次是非虚拟、已连接的网卡。"""
    primary = _default_route_ipv4()
    infos = _windows_adapter_infos() if sys.platform == "win32" else []
    if not infos:
        addresses = local_ipv4_addresses()
        infos = [
            LocalAddressInfo(
                address=address,
                is_primary=(address == primary) if primary else index == 0,
            )
            for index, address in enumerate(addresses)
        ]
    else:
        infos = list(infos)
        if primary:
            for index, info in enumerate(infos):
                if info.address == primary:
                    infos[index] = replace(info, is_primary=True)
                    break
            else:
                infos.insert(
                    0,
                    LocalAddressInfo(
                        address=primary, adapter="当前网络", status="已连接",
                        is_primary=True, is_up=True,
                    ),
                )
        unique: dict[str, LocalAddressInfo] = {}
        for info in infos:
            existing = unique.get(info.address)
            if existing is None:
                unique[info.address] = info
            elif info.is_primary and not existing.is_primary:
                unique[info.address] = replace(existing, is_primary=True)
        infos = list(unique.values())
    return sorted(
        infos,
        key=lambda info: (not info.is_primary, info.is_virtual, not info.is_up),
    )


def _windows_adapter_infos() -> list[LocalAddressInfo]:
    """通过 Windows IP Helper API 枚举网卡；调用失败时返回空列表，由上层回退。"""
    if sys.platform != "win32":
        return []
    try:
        from ctypes import wintypes

        class SocketAddress(ctypes.Structure):
            _fields_ = [("lpSockaddr", ctypes.c_void_p), ("iSockaddrLength", ctypes.c_int)]

        class SockaddrIn(ctypes.Structure):
            _fields_ = [
                ("sin_family", ctypes.c_ushort),
                ("sin_port", ctypes.c_ushort),
                ("sin_addr", ctypes.c_ubyte * 4),
                ("sin_zero", ctypes.c_ubyte * 8),
            ]

        class UnicastAddress(ctypes.Structure):
            pass

        UnicastAddress._fields_ = [
            ("Length", wintypes.ULONG),
            ("Flags", wintypes.ULONG),
            ("Next", ctypes.POINTER(UnicastAddress)),
            ("Address", SocketAddress),
        ]

        class AdapterAddresses(ctypes.Structure):
            pass

        AdapterAddresses._fields_ = [
            ("Length", wintypes.ULONG),
            ("IfIndex", wintypes.ULONG),
            ("Next", ctypes.POINTER(AdapterAddresses)),
            ("AdapterName", ctypes.c_char_p),
            ("FirstUnicastAddress", ctypes.POINTER(UnicastAddress)),
            ("FirstAnycastAddress", ctypes.c_void_p),
            ("FirstMulticastAddress", ctypes.c_void_p),
            ("FirstDnsServerAddress", ctypes.c_void_p),
            ("DnsSuffix", wintypes.LPWSTR),
            ("Description", wintypes.LPWSTR),
            ("FriendlyName", wintypes.LPWSTR),
            ("PhysicalAddress", ctypes.c_ubyte * 8),
            ("PhysicalAddressLength", wintypes.ULONG),
            ("Flags", wintypes.ULONG),
            ("Mtu", wintypes.ULONG),
            ("IfType", wintypes.ULONG),
            ("OperStatus", wintypes.ULONG),
            ("Ipv6IfIndex", wintypes.ULONG),
            ("ZoneIndices", wintypes.ULONG * 16),
            ("FirstPrefix", ctypes.c_void_p),
        ]

        api = ctypes.WinDLL("iphlpapi")
        api.GetAdaptersAddresses.argtypes = [
            wintypes.ULONG,
            wintypes.ULONG,
            ctypes.c_void_p,
            ctypes.POINTER(AdapterAddresses),
            ctypes.POINTER(wintypes.ULONG),
        ]
        api.GetAdaptersAddresses.restype = wintypes.ULONG
        flags = 0x0002 | 0x0004 | 0x0008  # 跳过任播、组播、DNS 服务器
        size = wintypes.ULONG(15000)
        buffer = ctypes.create_string_buffer(size.value)
        result = api.GetAdaptersAddresses(
            0, flags, None, ctypes.cast(buffer, ctypes.POINTER(AdapterAddresses)), ctypes.byref(size)
        )
        if result == 111:  # ERROR_BUFFER_OVERFLOW
            buffer = ctypes.create_string_buffer(size.value)
            result = api.GetAdaptersAddresses(
                0, flags, None, ctypes.cast(buffer, ctypes.POINTER(AdapterAddresses)), ctypes.byref(size)
            )
        if result != 0:
            return []

        infos: list[LocalAddressInfo] = []
        adapter = ctypes.cast(buffer, ctypes.POINTER(AdapterAddresses))
        while adapter:
            current = adapter.contents
            name = current.FriendlyName or ""
            description = current.Description or ""
            status = _OPER_STATUS.get(current.OperStatus, "")
            is_virtual = _is_virtual_adapter(name, description, current.IfType)
            unicast = current.FirstUnicastAddress
            while unicast:
                address = unicast.contents.Address
                if address.lpSockaddr and address.iSockaddrLength >= ctypes.sizeof(SockaddrIn):
                    sockaddr = ctypes.cast(address.lpSockaddr, ctypes.POINTER(SockaddrIn)).contents
                    if sockaddr.sin_family == socket.AF_INET:
                        ip = socket.inet_ntoa(bytes(sockaddr.sin_addr))
                        if _is_lan_address(ip):
                            infos.append(LocalAddressInfo(
                                address=ip,
                                adapter=name,
                                description=description,
                                status=status,
                                is_virtual=is_virtual,
                                is_up=current.OperStatus == 1,
                            ))
                unicast = unicast.contents.Next
            adapter = current.Next
        return infos
    except Exception:
        return []


def _is_virtual_adapter(name: str, description: str, if_type: int) -> bool:
    if if_type in _VIRTUAL_IFTYPES:
        return True
    text = f"{name} {description}".lower()
    return any(keyword in text for keyword in _VIRTUAL_KEYWORDS)


def is_local_address(address: str) -> bool:
    """这个地址现在能否在本机上绑定，用来判断保存下来的监听 / 绑定地址是否还有效。

    比对照检测列表可靠：没有默认路由的网卡（例如直连设备的 USB 网卡）可能检测不到，但地址照样能绑定。
    """
    try:
        family, socktype, proto, _canonical, sockaddr = socket.getaddrinfo(
            address, 0, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
        )[0]
        with socket.socket(family, socktype, proto) as probe:
            probe.bind(sockaddr)
    except (OSError, UnicodeError, ValueError):
        return False
    return True


def _is_lan_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return not (ip.is_loopback or ip.is_link_local)
