import asyncio
import json
import socket

from src.core.netscan import Control, Options, Scope, parse_ports, parse_scope, preview, scan
from src.core.recon.model import scan_from_json, scan_to_json


def test_scope_ports_and_preview():
    async def check():
        scope = await parse_scope("127.0.0.1-3 ::1", "127.0.0.2")
        assert scope.addresses == ("127.0.0.1", "127.0.0.3", "::1")
        assert set(scope.classes.values()) == {"loopback"}
        assert not scope.needs_consent
        assert parse_ports("5,7-9") == (5, 7, 8, 9)
        assert len(parse_ports("top:5")) == 5
        assert "Active inventory scan" in preview(scope, Options(ports=(22,)), "tester")
    asyncio.run(check())


def test_consent_uses_addresses_even_if_scope_metadata_is_incomplete():
    scope = Scope(("203.0.113.1",), addresses=("203.0.113.1",), classes={})
    assert scope.needs_consent


def test_loopback_tcp_scan_records_evidence_and_closed_port(tmp_path):
    async def check():
        async def greeting(_reader, writer):
            writer.write(b"SSH-2.0-Example_1.2\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(greeting, "127.0.0.1", 0)
        open_port = server.sockets[0].getsockname()[1]
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        closed_port = closed.getsockname()[1]
        closed.close()
        events = []
        records = []
        activity_path = tmp_path / "activity.jsonl"
        try:
            scope = await parse_scope("127.0.0.1")
            result = await scan(scope, Options(ports=(open_port, closed_port), discover=False,
                                               icmp=False, profile="fast"),
                                started_by="tester", on_event=events.append,
                                on_record=records.append, activity_path=activity_path)
        finally:
            server.close()
            await server.wait_closed()
        assert result.state == "done"
        assert result.hosts_up == 1
        ports = {port.port: port for port in result.hosts[0].ports}
        assert ports[open_port].state == "open"
        assert ports[open_port].service.name == "ssh"
        assert ports[open_port].service.product == "Example"
        assert ports[open_port].service.version == "1.2"
        assert ports[open_port].scripts[0].data["bytes_hex"].startswith("5353482d")
        assert ports[closed_port].state in {"closed", "filtered"}
        assert any(event["kind"] == "port" for event in events)
        assert len(records) == 1
        assert records[0]["ports"] == 2
        assert json.loads(activity_path.read_text()) == json.loads(json.dumps(records[0]))
        assert scan_from_json(scan_to_json(result)).hosts[0].key == "127.0.0.1"
    asyncio.run(check())


def test_loopback_ipv6_and_cancel():
    async def check():
        async def silent(_reader, writer):
            await asyncio.sleep(2)
            writer.close()

        try:
            server = await asyncio.start_server(silent, "::1", 0)
        except OSError:
            return
        port = server.sockets[0].getsockname()[1]
        control = Control()
        try:
            scope = await parse_scope("::1")
            task = asyncio.create_task(scan(scope, Options(ports=(port,), discover=False,
                                                          profile="polite"),
                                            started_by="tester", control=control))
            await asyncio.sleep(0.05)
            control.cancel()
            result = await task
        finally:
            server.close()
            await server.wait_closed()
        assert result.state == "cancelled"
    asyncio.run(check())


def test_pause_then_silent_listener():
    async def check():
        async def silent(_reader, writer):
            await asyncio.sleep(1)
            writer.close()

        server = await asyncio.start_server(silent, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        control = Control()
        control.pause()
        events = []
        try:
            scope = await parse_scope("127.0.0.1")
            task = asyncio.create_task(scan(scope, Options(ports=(port,), discover=False,
                                                          profile="fast"),
                                            started_by="tester", control=control,
                                            on_event=events.append))
            await asyncio.sleep(0.05)
            assert not any(event["kind"] == "port" for event in events)
            control.resume()
            result = await task
        finally:
            server.close()
            await server.wait_closed()
        assert result.state == "done"
        assert result.hosts[0].ports[0].state == "open"
        assert result.hosts[0].ports[0].service is None
    asyncio.run(check())
