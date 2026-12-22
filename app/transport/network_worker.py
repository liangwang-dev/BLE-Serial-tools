from __future__ import annotations

import asyncio
import contextlib
import socket
import sys
from collections import OrderedDict
from concurrent.futures import Future

from PySide6.QtCore import Signal

from app.ble.models import DeviceInfo
from app.config import CONNECT_TIMEOUT, WRITE_TIMEOUT
from app.core.network_utils import is_ip_address, local_address_infos
from app.core.traffic_logger import LOG_ERROR_PREFIX, TrafficLogger
from app.transport.base import TransportWorker

TCP_CLIENT = "tcp_client"
TCP_SERVER = "tcp_server"
UDP = "udp"

RECV_SIZE = 4096
MAX_UDP_PEERS = 32
ALL_CLIENTS = "全部客户端"


class NetworkWorker(TransportWorker):
    """TCP 客户端 / TCP 服务端 / UDP，事件循环运行在独立的工作线程中。"""

    local_addresses = Signal(object)

    def __init__(self, traffic_logger: TrafficLogger) -> None:
        super().__init__()
        self._logger = traffic_logger
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._tasks: set[Future] = set()
        self._connection_lock = asyncio.Lock()
        self._stopping = False
        self._session: _Session | None = None

    def run(self) -> None:
        async def main() -> None:
            self._stop_event = asyncio.Event()
            self._loop = asyncio.get_running_loop()
            # stop() 可能先于事件循环启动被调用，那时没有事件可唤醒，需要在这里补上
            if self._stopping:
                self._stop_event.set()
            self.ready.emit()
            await self._stop_event.wait()
            await self._close_session()

        loop = _new_selector_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(main())
        finally:
            self._loop = None
            asyncio.set_event_loop(None)
            loop.close()

    def stop(self) -> None:
        self._stopping = True
        for task in tuple(self._tasks):
            task.cancel()
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)

    def connect_device(self, address: str, options: dict | None = None) -> None:
        self._submit(self._connect(dict(options or {})))

    def disconnect_device(self) -> None:
        self._submit(self._disconnect())

    def write(self, characteristic: str, data: bytes, response: bool) -> None:
        self._submit(self._write(characteristic, data))

    def query_local_addresses(self) -> None:
        self._submit(self._query_local_addresses())

    def receive(self, operation: str, peer: str, data: bytes) -> None:
        """会话在事件循环线程内调用。"""
        self._log_traffic("RX", peer, data, "recv")
        self.value_updated.emit(peer, data, operation)

    def connection_dropped(self, session: _Session) -> None:
        """TCP 对端断开，由会话的读循环在事件循环线程内调用。"""
        if self._session is not session or self._stopping:
            return
        self._session = None
        self.devices_updated.emit([])
        self.error.emit(f"{session.label}连接已断开")
        self.connected.emit(False, "", "")
        self._submit(session.close())

    def _submit(self, coroutine) -> Future | None:
        if self._stopping:
            coroutine.close()
            return None
        if self._loop is None or self._loop.is_closed():
            coroutine.close()
            self.error.emit("网络后台尚未就绪，请稍后重试")
            return None

        async def guarded():
            try:
                await coroutine
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.error.emit(f"网络操作失败：{exc}")

        task = asyncio.run_coroutine_threadsafe(guarded(), self._loop)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _connect(self, options: dict) -> None:
        async with self._connection_lock:
            if self._session is not None:
                return
            self.connection_busy.emit(True)
            session = None
            failure = "连接失败"
            try:
                session = _new_session(self, str(options.get("protocol", "")))
                failure = session.failure
                await session.start(options)
            except asyncio.CancelledError:
                await _close_quietly(session)
                raise
            except Exception as exc:
                await _close_quietly(session)
                detail = f"连接超时（{CONNECT_TIMEOUT:g} 秒）" if isinstance(exc, asyncio.TimeoutError) else str(exc)
                self.error.emit(f"{failure}：{detail}")
            else:
                self._session = session
                self.connected.emit(True, session.address, session.label)
            finally:
                self.connection_busy.emit(False)

    async def _disconnect(self) -> None:
        async with self._connection_lock:
            await self._close_session()

    async def _close_session(self) -> None:
        session, self._session = self._session, None
        if session is None:
            return
        try:
            await session.close()
        finally:
            # 先通知断开再清空对端列表：界面据此区分“主动停止”和“某个客户端离开”
            self.connected.emit(False, "", "")
            self.devices_updated.emit([])

    async def _query_local_addresses(self) -> None:
        addresses = await asyncio.get_running_loop().run_in_executor(None, local_address_infos)
        self.local_addresses.emit(addresses)

    async def _write(self, target: str, data: bytes) -> None:
        session = self._session
        if session is None:
            self.error.emit("尚未建立网络连接")
            return
        try:
            label = await session.send(target, data)
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            self.error.emit(f"发送超时：对端在 {WRITE_TIMEOUT:g} 秒内没有读取数据，可以断开后重连")
            return
        except Exception as exc:
            self.error.emit(f"发送失败：{exc}")
            return
        self._log_traffic("TX", label, data, "send")
        self.write_result.emit(label, True, f"已发送 {len(data)} 字节", data)

    def _log_traffic(self, direction: str, characteristic: str, data: bytes, operation: str) -> None:
        error = self._logger.log(direction, characteristic, data, operation)
        if error:
            self.error.emit(f"{LOG_ERROR_PREFIX}{error}")


def _new_selector_loop() -> asyncio.AbstractEventLoop:
    """UDP 收发需要 selector 事件循环，Windows 默认的 Proactor 对此支持不完整。"""
    if sys.platform == "win32":
        return asyncio.WindowsSelectorEventLoopPolicy().new_event_loop()
    return asyncio.new_event_loop()


def _new_session(worker: NetworkWorker, protocol: str) -> _Session:
    try:
        session_type = NETWORK_PROTOCOLS[protocol]
    except KeyError:
        raise ValueError(f"不支持的网络协议：{protocol}") from None
    return session_type(worker)


class _Session:
    label = ""
    failure = ""

    def __init__(self, worker: NetworkWorker) -> None:
        self._worker = worker
        self.address = ""

    async def start(self, options: dict) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError

    async def send(self, target: str, data: bytes) -> str:
        """发送数据，返回本次发送目标的描述。"""
        raise NotImplementedError


class _TcpClientSession(_Session):
    label = "TCP 客户端"
    failure = "连接失败"

    def __init__(self, worker: NetworkWorker) -> None:
        super().__init__(worker)
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task | None = None
        self._closed = False

    async def start(self, options: dict) -> None:
        host = str(options["host"]).strip()
        port = int(options["port"])
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), CONNECT_TIMEOUT
        )
        self.address = _peer_key(self._writer.get_extra_info("peername")) or f"{host}:{port}"
        self._worker.devices_updated.emit([DeviceInfo(self.address, self.address, None)])
        self._task = asyncio.get_running_loop().create_task(self._read_loop())

    async def _read_loop(self) -> None:
        try:
            while data := await self._reader.read(RECV_SIZE):
                self._worker.receive("tcp", self.address, data)
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError):
            pass
        finally:
            if not self._closed:
                self._worker.connection_dropped(self)

    async def close(self) -> None:
        self._closed = True
        await _cancel(self._task)
        self._task = None
        _close_stream(self._writer)
        self._writer = None

    async def send(self, target: str, data: bytes) -> str:
        await _write_all(self._writer, data)
        return self.address


class _TcpServerSession(_Session):
    label = "TCP 服务端"
    failure = "监听失败"

    def __init__(self, worker: NetworkWorker) -> None:
        super().__init__(worker)
        self._server: asyncio.AbstractServer | None = None
        self._clients: dict[str, tuple[asyncio.StreamReader, asyncio.StreamWriter]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._closed = False

    async def start(self, options: dict) -> None:
        host = str(options["host"]).strip()
        port = int(options["port"])
        self._server = await asyncio.start_server(self._on_client, host, port)
        self.address = _peer_key(self._server.sockets[0].getsockname()) or f"{host}:{port}"

    def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = _peer_key(writer.get_extra_info("peername"))
        self._clients[peer] = (reader, writer)
        self._tasks[peer] = asyncio.get_running_loop().create_task(
            self._serve_client(peer, reader, writer)
        )
        self._emit_peers()

    async def _serve_client(
        self, peer: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while data := await reader.read(RECV_SIZE):
                self._worker.receive("tcp", peer, data)
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError):
            pass
        finally:
            self._clients.pop(peer, None)
            self._tasks.pop(peer, None)
            _close_stream(writer)
            if not self._closed:
                self._emit_peers()

    def _emit_peers(self) -> None:
        self._worker.devices_updated.emit([DeviceInfo(peer, peer, None) for peer in self._clients])

    async def close(self) -> None:
        self._closed = True
        server, self._server = self._server, None
        if server is not None:
            server.close()
        tasks, self._tasks = list(self._tasks.values()), {}
        clients, self._clients = list(self._clients.values()), {}
        for task in tasks:
            task.cancel()
        for _reader, writer in clients:
            _close_stream(writer)
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if server is not None:
            # wait_closed() 要等所有已接入的连接都断开，所以必须放在关闭客户端之后；
            # 对端不读数据时优雅关闭可能迟迟不完成，这里限时等待。
            with contextlib.suppress(Exception):
                await asyncio.wait_for(server.wait_closed(), 1)

    async def send(self, target: str, data: bytes) -> str:
        if target:
            if target not in self._clients:
                raise RuntimeError("目标客户端已断开")
            clients = [(target, self._clients[target][1])]
        else:
            if not self._clients:
                raise RuntimeError("没有已连接的客户端")
            clients = [(peer, writer) for peer, (_reader, writer) in self._clients.items()]
        # 同时发给每一台：其中一台不读数据或已经断开，不能拖住其余的，更不能让它们收不到
        results = await asyncio.gather(*(_write_all(writer, data) for _peer, writer in clients), return_exceptions=True)
        failures = [(peer, result) for (peer, _writer), result in zip(clients, results) if result is not None]
        for _peer, failure in failures:
            if isinstance(failure, asyncio.CancelledError):
                raise failure
        if not failures:
            return target or ALL_CLIENTS
        delivered = len(clients) - len(failures)
        if not delivered:
            # 一台都没发出去：优先提示超时（对方还连着，只是没读），其余按原来的方式报
            timeouts = [failure for _peer, failure in failures if isinstance(failure, asyncio.TimeoutError)]
            if timeouts:
                raise timeouts[0]
            others = [failure for _peer, failure in failures if not isinstance(failure, (ConnectionError, OSError))]
            if others:
                raise others[0]
            raise RuntimeError("数据未能发出：客户端均已断开")
        details = "、".join(f"{peer}（{_describe_send_failure(failure)}）" for peer, failure in failures)
        self._worker.error.emit(f"已发给 {delivered} 台客户端，{len(failures)} 台未送达：{details}")
        return target or ALL_CLIENTS


def _describe_send_failure(failure: BaseException) -> str:
    if isinstance(failure, asyncio.TimeoutError):
        return "没有读取数据"
    if isinstance(failure, (ConnectionError, OSError)):
        return "已断开"
    return str(failure)


class _UdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, worker: NetworkWorker, session: "_UdpSession") -> None:
        self._worker = worker
        self._session = session

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        self._session.on_datagram(bytes(data), addr)

    def error_received(self, exc: Exception) -> None:
        if isinstance(exc, ConnectionResetError):
            # Windows 上向没有监听的端口发过包后，下一次接收会得到连接重置
            self._worker.error.emit("UDP 提示：目标端口没有监听")
            return
        self._worker.error.emit(f"UDP 接收异常：{exc}")


class _UdpSession(_Session):
    label = "UDP"
    failure = "绑定失败"

    def __init__(self, worker: NetworkWorker) -> None:
        super().__init__(worker)
        self._transport: asyncio.DatagramTransport | None = None
        self._target: tuple[str, int] | None = None
        self._last_peer: tuple | None = None
        self._peers: OrderedDict[str, None] = OrderedDict()

    async def start(self, options: dict) -> None:
        bind_host = str(options["host"]).strip()
        bind_port = int(options["port"])
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(
            lambda: _UdpProtocol(self._worker, self), local_addr=(bind_host, bind_port)
        )
        # 允许向 255.255.255.255 及子网广播地址发送，用于局域网内的设备广播探测
        sock = self._transport.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.address = _peer_key(self._transport.get_extra_info("sockname")) or f"{bind_host}:{bind_port}"
        target_host = str(options.get("target_host", "")).strip()
        self._target = (target_host, int(options["target_port"])) if target_host else None

    def on_datagram(self, data: bytes, addr: tuple) -> None:
        peer = _peer_key(addr)
        self._last_peer = addr
        if peer not in self._peers:
            self._peers[peer] = None
            while len(self._peers) > MAX_UDP_PEERS:
                self._peers.popitem(last=False)
            self._worker.devices_updated.emit([DeviceInfo(item, item, None) for item in self._peers])
        self._worker.receive("udp", peer, data)

    async def send(self, target: str, data: bytes) -> str:
        if self._target is None:
            if self._last_peer is None:
                raise RuntimeError("尚未收到数据，无法确定回复目标，请先填写目标地址")
            destination = self._last_peer
        else:
            host, port = self._target
            destination = (await _resolve(host, port), port)
        self._transport.sendto(data, destination)
        return _peer_key(destination)

    async def close(self) -> None:
        transport, self._transport = self._transport, None
        if transport is not None:
            transport.close()


NETWORK_PROTOCOLS: dict[str, type[_Session]] = {
    TCP_CLIENT: _TcpClientSession,
    TCP_SERVER: _TcpServerSession,
    UDP: _UdpSession,
}


def _peer_key(addr) -> str:
    """把 getsockname() / getpeername() 的结果格式化为 "主机:端口"。"""
    if not addr:
        return ""
    host, port = addr[0], addr[1]
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


async def _resolve(host: str, port: int) -> str:
    """sendto() 只接受 IP 地址，域名在这里解析。"""
    if is_ip_address(host):
        return host
    infos = await asyncio.get_running_loop().getaddrinfo(
        host, port, family=socket.AF_INET, type=socket.SOCK_DGRAM
    )
    if not infos:
        raise RuntimeError(f"无法解析目标地址：{host}")
    return infos[0][4][0]


async def _write_all(writer: asyncio.StreamWriter, data: bytes) -> None:
    """写入并等待对端读走。对端一直不读时 drain() 会无限等待，这里限时，避免界面卡在“发送中”。"""
    writer.write(data)
    await asyncio.wait_for(writer.drain(), WRITE_TIMEOUT)


def _close_stream(writer: asyncio.StreamWriter | None) -> None:
    if writer is not None:
        with contextlib.suppress(Exception):
            writer.close()


async def _cancel(task: asyncio.Task | None) -> None:
    if task is None or task is asyncio.current_task():
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def _close_quietly(session: _Session | None) -> None:
    if session is not None:
        with contextlib.suppress(Exception):
            await session.close()
