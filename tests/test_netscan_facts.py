import asyncio
import socket
import struct
import threading

import pytest

from src.core.netscan import Options, engine, parse_ports, parse_scope, scan


def _reset(writer):
    sock = writer.get_extra_info("socket")
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    writer.transport.abort()


async def _scan(options):
    return await scan(await parse_scope("127.0.0.1"), options, started_by="tester")


def _unbound_tcp_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _unbound_udp_port():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


LOOPS = [
    pytest.param(asyncio.SelectorEventLoop, id="selector"),
    pytest.param(asyncio.new_event_loop, id="default"),
]


@pytest.mark.parametrize("loop", LOOPS)
@pytest.mark.parametrize("hint", ["http", "redis"])
@pytest.mark.parametrize("when", ["on-accept", "after-request"])
def test_port_that_resets_after_accepting_is_open(loop, hint, when):
    async def check():
        async def listener(reader, writer):
            if when == "after-request":
                await asyncio.wait_for(reader.read(4096), 2)
            else:
                await asyncio.sleep(0.05)
            _reset(writer)

        server = await asyncio.start_server(listener, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            result = await _scan(Options(ports=(port,), discover=False, icmp=False,
                                         profile="fast", service_hints={port: hint}))
        finally:
            server.close()
            await server.wait_closed()
        finding = result.hosts[0].ports[0]
        assert (finding.state, finding.reason) == ("open", "connect")
        ended = [script for script in finding.scripts if script.id == "netscan-after-connect"]
        assert ended and ended[0].data["ended"] in {"reset", "closed"}

    asyncio.run(check(), loop_factory=loop)


def test_refused_loopback_port_is_closed_and_its_host_up(monkeypatch):
    # A refused connect on Windows takes about two seconds, so the fast profile is given a
    # six-second timeout here to let the refusal arrive with room to spare.
    parallel, rate, _timeout, retries = engine._PROFILES["fast"]
    monkeypatch.setitem(engine._PROFILES, "fast", (parallel, rate, 6.0, retries))

    async def check():
        result = await _scan(Options(ports=(_unbound_tcp_port(),), discover=False, icmp=False,
                                     profile="fast"))
        host = result.hosts[0]
        assert (host.ports[0].state, host.ports[0].reason) == ("closed", "connection-refused")
        assert host.status == "up"
        assert (result.hosts_up, result.hosts_down) == (1, 0)

    asyncio.run(check())


@pytest.mark.parametrize("discover", [True, False])
def test_host_whose_ports_all_refuse_is_up(monkeypatch, discover):
    from src.core.recon.model import Port

    # A refused connect on Windows takes about two seconds, longer than any profile's
    # timeout, so the refusal is given here rather than timed against a loopback port.
    async def refused(address, port, *args, **kwargs):
        return Port(protocol="tcp", port=port, state="closed", reason="connection-refused")

    monkeypatch.setattr(engine, "_tcp", refused)
    monkeypatch.setattr(engine, "read_neighbours", lambda: {})

    async def check():
        result = await _scan(Options(ports=(_unbound_tcp_port(),), discover=discover, icmp=False,
                                     profile="fast"))
        host = result.hosts[0]
        assert host.ports[0].state == "closed"
        assert host.status == "up"
        assert (result.hosts_up, result.hosts_down) == (1, 0)

    asyncio.run(check())


def test_host_with_no_reply_after_discovery_is_down(monkeypatch):
    from src.core.recon.model import Port

    async def silent(address, port, *args, **kwargs):
        return Port(protocol="tcp", port=port, state="filtered", reason="timeout")

    monkeypatch.setattr(engine, "_tcp", silent)
    monkeypatch.setattr(engine, "read_neighbours", lambda: {})

    async def check():
        result = await _scan(Options(ports=(1,), discover=True, icmp=False, profile="fast"))
        host = result.hosts[0]
        assert host.status == "down"
        assert host.reason == "no response, seems down"
        assert (result.hosts_up, result.hosts_down) == (0, 1)
        assert any("seem down" in note and "silent" in note for note in result.warnings)

    asyncio.run(check())


def test_udp_top_twenty_runs_with_generic_probe():
    async def check():
        # A plain socket, because the Windows asyncio datagram endpoint drops empty datagrams.
        answering = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        answering.bind(("127.0.0.1", 0))
        answering.settimeout(5)
        answering_port = answering.getsockname()[1]

        def answer():
            try:
                _data, sender = answering.recvfrom(4096)
                answering.sendto(b"here", sender)
            except OSError:
                pass

        responder = threading.Thread(target=answer, daemon=True)
        responder.start()
        silent = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        silent.bind(("127.0.0.1", 0))
        silent_port = silent.getsockname()[1]
        closed_port = _unbound_udp_port()
        try:
            ports = parse_ports("top:20", "udp") + (silent_port, closed_port, answering_port)
            result = await _scan(Options(ports=(), udp_ports=ports, discover=False, icmp=False,
                                         profile="fast"))
            silent.settimeout(1)
            received = silent.recv(4096)
        finally:
            silent.close()
            responder.join(5)
            answering.close()
        assert result.state == "done"
        found = {port.port: port for port in result.hosts[0].ports}
        assert set(found) == set(ports)
        assert found[silent_port].state == "open|filtered"
        assert found[closed_port].state == "closed"
        assert found[answering_port].state == "open"
        assert found[answering_port].service is None
        for port in (silent_port, closed_port):
            probe = [s for s in found[port].scripts if s.id == "netscan-udp-probe"]
            assert probe and probe[0].data["probe"] == "empty"
            assert found[port].service is None
        assert received == b""
        dns = [s for s in found[53].scripts if s.id == "netscan-udp-probe"]
        assert dns[0].data["probe"] == "dns"

    asyncio.run(check())


def test_udp_named_service_option_is_accepted():
    assert Options(ports=(), udp_ports=parse_ports("snmp", "udp")).udp_ports == (161,)


def test_first_contact_host_gets_hardware_address(monkeypatch):
    async def check():
        contacted = []

        async def listener(reader, writer):
            contacted.append(True)
            writer.close()

        def table():
            return {"127.0.0.1": "00:11:22:33:44:55"} if contacted else {}

        monkeypatch.setattr(engine, "read_neighbours", table)
        server = await asyncio.start_server(listener, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            result = await _scan(Options(ports=(port,), discover=True, icmp=False,
                                         services=False, profile="fast"))
        finally:
            server.close()
            await server.wait_closed()
        host = result.hosts[0]
        assert [a.addr for a in host.addresses if a.type == "mac"] == ["00:11:22:33:44:55"]
        assert "neighbour-table" in host.reason

    asyncio.run(check())


def test_mysql_greeting_on_3306_is_named_without_a_hint():
    async def check():
        greeting = b"\x1b\x00\x00\x00\x0a8.0.36\x00" + b"\x00" * 12

        async def listener(reader, writer):
            writer.write(greeting)
            await writer.drain()
            writer.close()

        try:
            server = await asyncio.start_server(listener, "127.0.0.1", 3306)
        except OSError as error:
            pytest.skip(f"loopback port 3306 is in use: {error}")
        try:
            result = await _scan(Options(ports=(3306,), discover=False, icmp=False,
                                         profile="fast"))
        finally:
            server.close()
            await server.wait_closed()
        finding = result.hosts[0].ports[0]
        assert finding.service is not None
        assert (finding.service.name, finding.service.version) == ("mysql", "8.0.36")

    asyncio.run(check())
