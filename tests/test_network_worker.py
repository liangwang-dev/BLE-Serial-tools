from __future__ import annotations

import asyncio
import socket
import sys
import unittest
from unittest.mock import patch

from app.core.traffic_logger import TrafficLogger
from app.transport.network_worker import (
    NetworkWorker,
    _UdpProtocol,
    _new_selector_loop,
    _new_session,
    _peer_key,
)


async def wait_until(predicate, timeout: float = 3.0) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            return False
        await asyncio.sleep(0.01)
    return True


def new_worker():
    """返回 worker，以及收录各信号参数的字典。"""
    worker = NetworkWorker(TrafficLogger())
    events = {"busy": [], "connected": [], "peers": [], "values": [], "writes": [], "errors": []}
    worker.connection_busy.connect(events["busy"].append)
    worker.connected.connect(lambda *args: events["connected"].append(args))
    worker.devices_updated.connect(lambda devices: events["peers"].append([device.address for device in devices]))
    worker.value_updated.connect(lambda *args: events["values"].append(args))
    worker.write_result.connect(lambda *args: events["writes"].append(args))
    worker.error.connect(events["errors"].append)
    return worker, events


def free_tcp_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def session_port(worker: NetworkWorker) -> int:
    return int(worker._session.address.rsplit(":", 1)[1])


async def close_server(server) -> None:
    server.close()
    await asyncio.wait_for(server.wait_closed(), 3)


class PeerKeyTests(unittest.TestCase):
    def test_peer_key_formats_ipv4_ipv6_and_empty(self) -> None:
        self.assertEqual(_peer_key(("192.168.1.20", 5000)), "192.168.1.20:5000")
        self.assertEqual(_peer_key(("::1", 5000)), "[::1]:5000")
        self.assertEqual(_peer_key(None), "")


class UdpProtocolTests(unittest.TestCase):
    def test_connection_reset_is_reported_in_plain_words(self) -> None:
        worker, events = new_worker()
        protocol = _UdpProtocol(worker, None)
        protocol.error_received(ConnectionResetError(10054, "reset"))
        self.assertEqual(events["errors"], ["UDP 提示：目标端口没有监听"])
        protocol.error_received(OSError("boom"))
        self.assertEqual(events["errors"][-1], "UDP 接收异常：boom")


class TcpClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_connect_send_and_receive(self) -> None:
        async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                while chunk := await reader.read(256):
                    writer.write(chunk)
                    await writer.drain()
            finally:
                writer.close()

        server = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        peer = f"127.0.0.1:{port}"
        worker, events = new_worker()
        try:
            await worker._connect({"protocol": "tcp_client", "host": "127.0.0.1", "port": port})
            self.assertEqual(events["connected"], [(True, peer, "TCP 客户端")])
            self.assertEqual(events["peers"], [[peer]])
            await worker._write("", b"ping")
            self.assertEqual(events["writes"], [(peer, True, "已发送 4 字节", b"ping")])
            self.assertTrue(await wait_until(lambda: events["values"]))
            self.assertEqual(events["values"][0], (peer, b"ping", "tcp"))
            await worker._disconnect()
            self.assertEqual(events["connected"][-1], (False, "", ""))
            self.assertEqual(events["peers"][-1], [])
            self.assertEqual(events["errors"], [])
            self.assertEqual(events["busy"][-1], False)
        finally:
            await close_server(server)

    async def test_reports_peer_disconnect(self) -> None:
        async def close_immediately(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.close()

        server = await asyncio.start_server(close_immediately, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        worker, events = new_worker()
        worker._loop = asyncio.get_running_loop()
        try:
            await worker._connect({"protocol": "tcp_client", "host": "127.0.0.1", "port": port})
            self.assertTrue(await wait_until(lambda: len(events["connected"]) == 2))
            self.assertEqual(events["connected"][-1], (False, "", ""))
            self.assertIn("连接已断开", events["errors"][-1])
            self.assertIsNone(worker._session)
            await asyncio.sleep(0.01)
        finally:
            await close_server(server)

    async def test_reports_connection_failures(self) -> None:
        worker, events = new_worker()
        await worker._connect({"protocol": "tcp_client", "host": "127.0.0.1", "port": free_tcp_port()})
        self.assertTrue(events["errors"][0].startswith("连接失败"))
        self.assertEqual(events["connected"], [])
        self.assertIsNone(worker._session)
        await worker._connect({"protocol": "ftp"})
        self.assertTrue(events["errors"][-1].startswith("连接失败"))
        self.assertEqual(events["busy"], [True, False, True, False])


class TcpServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_lists_clients_and_sends_to_one_or_all(self) -> None:
        worker, events = new_worker()
        await worker._connect({"protocol": "tcp_server", "host": "127.0.0.1", "port": 0})
        port = session_port(worker)
        self.assertEqual(events["connected"], [(True, f"127.0.0.1:{port}", "TCP 服务端")])

        reader_a, writer_a = await asyncio.open_connection("127.0.0.1", port)
        self.assertTrue(await wait_until(lambda: events["peers"] and len(events["peers"][-1]) == 1))
        peer_a = events["peers"][-1][0]
        reader_b, writer_b = await asyncio.open_connection("127.0.0.1", port)
        self.assertTrue(await wait_until(lambda: len(events["peers"][-1]) == 2))
        peer_b = next(peer for peer in events["peers"][-1] if peer != peer_a)

        writer_a.write(b"one")
        await writer_a.drain()
        self.assertTrue(await wait_until(lambda: events["values"]))
        self.assertEqual(events["values"][0], (peer_a, b"one", "tcp"))

        await worker._write("", b"all")
        self.assertEqual(await asyncio.wait_for(reader_a.read(3), 3), b"all")
        self.assertEqual(await asyncio.wait_for(reader_b.read(3), 3), b"all")
        self.assertEqual(events["writes"][-1][0], "全部客户端")

        await worker._write(peer_b, b"two")
        self.assertEqual(await asyncio.wait_for(reader_b.read(3), 3), b"two")
        self.assertEqual(events["writes"][-1][0], peer_b)
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(reader_a.read(3), 0.2)

        await worker._write("127.0.0.1:1", b"x")
        self.assertIn("目标客户端已断开", events["errors"][-1])

        writer_a.close()
        self.assertTrue(await wait_until(lambda: events["peers"][-1] == [peer_b]))

        await worker._disconnect()
        self.assertEqual(events["connected"][-1], (False, "", ""))
        writer_b.close()

    async def test_broadcast_reaches_other_clients_when_one_is_stuck(self) -> None:
        worker, events = new_worker()
        await worker._connect({"protocol": "tcp_server", "host": "127.0.0.1", "port": 0})
        port = session_port(worker)
        loop = asyncio.get_running_loop()
        _reader_stuck, writer_stuck = await asyncio.open_connection("127.0.0.1", port)
        reader_ok, writer_ok = await asyncio.open_connection("127.0.0.1", port)
        try:
            self.assertTrue(await wait_until(lambda: events["peers"] and len(events["peers"][-1]) == 2))
            stuck = events["peers"][-1][0]
            # 先接入的那台之后不再读取数据：drain() 永远不返回
            worker._session._clients[stuck] = (None, StalledWriter())
            arrived = loop.create_future()

            async def record_arrival() -> None:
                arrived.set_result((await reader_ok.read(3), loop.time()))

            asyncio.create_task(record_arrival())
            with patch("app.transport.network_worker.WRITE_TIMEOUT", 0.3):
                start = loop.time()
                await worker._write("", b"all")
            data, at = await asyncio.wait_for(arrived, 1)
            # 正常的客户端立刻就收到，不用等卡住的那台超时
            self.assertEqual(data, b"all")
            self.assertLess(at - start, 0.3)
            self.assertEqual(events["writes"], [("全部客户端", True, "已发送 3 字节", b"all")])
            self.assertIn("已发给 1 台客户端，1 台未送达", events["errors"][-1])
            self.assertIn(f"{stuck}（没有读取数据）", events["errors"][-1])
        finally:
            writer_stuck.close()
            writer_ok.close()
            await worker._disconnect()

    async def test_send_without_clients_reports_error(self) -> None:
        worker, events = new_worker()
        await worker._connect({"protocol": "tcp_server", "host": "127.0.0.1", "port": 0})
        await worker._write("", b"x")
        self.assertEqual(events["errors"], ["发送失败：没有已连接的客户端"])
        self.assertEqual(events["writes"], [])
        await worker._disconnect()

    async def test_reports_listen_failure(self) -> None:
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        worker, events = new_worker()
        try:
            await worker._connect(
                {"protocol": "tcp_server", "host": "127.0.0.1", "port": blocker.getsockname()[1]}
            )
        finally:
            blocker.close()
        self.assertTrue(events["errors"][0].startswith("监听失败"))
        self.assertIsNone(worker._session)


class StalledWriter:
    """只进不出的对端：drain() 永远不返回。"""

    def write(self, data: bytes) -> None:
        pass

    async def drain(self) -> None:
        await asyncio.sleep(3600)


class SendTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_times_out_when_peer_stops_reading(self) -> None:
        worker, events = new_worker()
        client = _new_session(worker, "tcp_client")
        client._writer = StalledWriter()
        server = _new_session(worker, "tcp_server")
        server._clients["192.168.1.20:5000"] = (None, StalledWriter())
        for session in (client, server):
            worker._session = session
            with patch("app.transport.network_worker.WRITE_TIMEOUT", 0.05):
                await worker._write("", b"x")
            self.assertTrue(events["errors"][-1].startswith("发送超时"))
        self.assertEqual(events["writes"], [])


async def bind_peer():
    """在当前事件循环里再开一个 UDP 端点，模拟对端设备。"""
    received: asyncio.Queue = asyncio.Queue()

    class Peer(asyncio.DatagramProtocol):
        def datagram_received(self, data: bytes, addr: tuple) -> None:
            received.put_nowait((bytes(data), addr))

    transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        Peer, local_addr=("127.0.0.1", 0)
    )
    return transport, received


class UdpTests(unittest.IsolatedAsyncioTestCase):

    async def test_replies_to_last_sender_when_no_target(self) -> None:
        worker, events = new_worker()
        await worker._connect({"protocol": "udp", "host": "127.0.0.1", "port": 0, "target_host": "", "target_port": 0})
        local_port = session_port(worker)

        await worker._write("", b"x")
        self.assertIn("目标地址", events["errors"][-1])

        transport, received = await bind_peer()
        peer = f"127.0.0.1:{transport.get_extra_info('sockname')[1]}"
        try:
            transport.sendto(b"hello", ("127.0.0.1", local_port))
            self.assertTrue(await wait_until(lambda: events["values"]))
            self.assertEqual(events["values"][0], (peer, b"hello", "udp"))
            self.assertEqual(events["peers"], [[peer]])

            await worker._write("", b"hi")
            data, addr = await asyncio.wait_for(received.get(), 3)
            self.assertEqual(data, b"hi")
            self.assertEqual(addr, ("127.0.0.1", local_port))
            self.assertEqual(events["writes"][-1][0], peer)
        finally:
            transport.close()
            await worker._disconnect()

    async def test_sends_to_fixed_target_and_resolves_hostnames(self) -> None:
        worker, events = new_worker()
        transport, received = await bind_peer()
        peer = f"127.0.0.1:{transport.get_extra_info('sockname')[1]}"
        try:
            await worker._connect({
                "protocol": "udp", "host": "127.0.0.1", "port": 0,
                "target_host": "localhost", "target_port": int(peer.rsplit(":", 1)[1]),
            })
            await worker._write("", b"fixed")
            data, _addr = await asyncio.wait_for(received.get(), 3)
            self.assertEqual(data, b"fixed")
            self.assertEqual(events["writes"][-1][0], peer)
        finally:
            transport.close()
            await worker._disconnect()

    async def test_enables_broadcast_for_broadcast_target(self) -> None:
        worker, events = new_worker()
        await worker._connect({
            "protocol": "udp", "host": "0.0.0.0", "port": 0,
            "target_host": "255.255.255.255", "target_port": 37020,
        })
        try:
            sock = worker._session._transport.get_extra_info("socket")
            self.assertEqual(sock.getsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST), 1)
            await worker._write("", b"discover")
            self.assertEqual(
                events["writes"],
                [("255.255.255.255:37020", True, "已发送 8 字节", b"discover")],
            )
            await asyncio.sleep(0.1)
            self.assertEqual(events["errors"], [])
        finally:
            await worker._disconnect()

    async def test_reports_bind_failure(self) -> None:
        blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        blocker.bind(("127.0.0.1", 0))
        worker, events = new_worker()
        try:
            await worker._connect({"protocol": "udp", "host": "127.0.0.1", "port": blocker.getsockname()[1]})
        finally:
            blocker.close()
        self.assertTrue(events["errors"][0].startswith("绑定失败"))
        self.assertIsNone(worker._session)


@unittest.skipUnless(sys.platform == "win32", "只有 Windows 会把“端口不可达”反馈为连接重置")
class UdpUnreachableTargetTests(unittest.TestCase):
    def test_reset_is_reported_and_port_survives(self) -> None:
        # 测试框架默认使用 Proactor 循环，没有这种反馈，所以和 NetworkWorker 一样自建 selector 循环
        async def scenario() -> None:
            worker, events = new_worker()
            await worker._connect({
                "protocol": "udp", "host": "127.0.0.1", "port": 0,
                "target_host": "127.0.0.1", "target_port": free_udp_port(),
            })
            await worker._write("", b"x")
            self.assertTrue(await wait_until(lambda: events["errors"]))
            self.assertEqual(events["errors"], ["UDP 提示：目标端口没有监听"])
            self.assertIsNotNone(worker._session)

            # 出错后端口仍然可用，对端发来的数据照常收到
            transport, _received = await bind_peer()
            try:
                transport.sendto(b"still here", ("127.0.0.1", session_port(worker)))
                self.assertTrue(await wait_until(lambda: events["values"]))
                self.assertEqual(events["values"][-1][1], b"still here")
            finally:
                transport.close()
                await worker._disconnect()

        loop = _new_selector_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(scenario())
        finally:
            asyncio.set_event_loop(None)
            loop.close()


if __name__ == "__main__":
    unittest.main()
