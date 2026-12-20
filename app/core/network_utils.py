from __future__ import annotations

import ipaddress
import socket


def is_ip_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def local_ipv4_addresses() -> list[str]:
    """本机 IPv4 地址，默认路由所在网卡排在最前。"""
    addresses: list[str] = []
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # UDP 的 connect 不会发包，只是让系统选出默认路由使用的源地址
        probe.connect(("8.8.8.8", 80))
        addresses.append(probe.getsockname()[0])
    except OSError:
        pass
    finally:
        probe.close()
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_DGRAM)
    except (OSError, UnicodeError):
        infos = []
    for info in infos:
        if info[4][0] not in addresses:
            addresses.append(info[4][0])
    return [address for address in addresses if _is_lan_address(address)]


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
