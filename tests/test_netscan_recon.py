import asyncio
import time

import pytest

from src.core.netscan import Options, parse_scope
from src.core.recon.scan_store import ScanStore
from src.core.recon.service import ReconService, ReconStopped


async def _finished(service, scan_id):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        result, _progress = service.get(scan_id)
        if result.state in {"done", "cancelled", "failed"} and scan_id not in service._live:
            return result
        await asyncio.sleep(0.02)
    raise AssertionError(f"scan {scan_id} did not finish")


def test_netscan_round_trip_through_recon_service(tmp_path):
    async def check():
        async def greeting(_reader, writer):
            writer.write(b"SSH-2.0-Example_1.2\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(greeting, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        store_path = tmp_path / "scans"
        service = ReconService(ScanStore(store_path), find_nmap=lambda _path: None)
        try:
            scope = await parse_scope("127.0.0.1")
            started = service.start_netscan(
                scope, Options(ports=(port,), discover=False, icmp=False, profile="fast"),
                "Native inventory", "tester")
            assert started.engine == "netscan" and started.state == "running"
            assert any(item.id == started.id for item in service.list())
            result = await _finished(service, started.id)
            assert result.state == "done"
            assert result.hosts[0].ports[0].state == "open"
            assert service.exists(started.id)
            loaded = ReconService(ScanStore(store_path), find_nmap=lambda _path: None)
            replay, _progress = loaded.get(started.id)
            assert replay.engine == result.engine
            assert replay.hosts[0].ports[0].service == result.hosts[0].ports[0].service
            assert replay.hosts[0].ports[0].scripts == result.hosts[0].ports[0].scripts
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(check())


def test_netscan_cancel_through_recon_service_is_saved(tmp_path):
    async def check():
        accepted = asyncio.Event()

        async def slow(_reader, writer):
            accepted.set()
            await asyncio.sleep(2)
            writer.close()

        server = await asyncio.start_server(slow, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        store_path = tmp_path / "scans"
        service = ReconService(ScanStore(store_path), find_nmap=lambda _path: None)
        try:
            scope = await parse_scope("127.0.0.1")
            started = service.start_netscan(
                scope, Options(ports=(port,), discover=False, icmp=False,
                               profile="polite"), "Native inventory", "tester")
            await asyncio.wait_for(accepted.wait(), 3)
            assert service.cancel(started.id)
            result = await _finished(service, started.id)
            assert result.state == "cancelled"
            loaded = ReconService(ScanStore(store_path), find_nmap=lambda _path: None)
            replay, _progress = loaded.get(started.id)
            assert replay.state == "cancelled"
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(check())


def test_a_scan_admitted_before_stop_all_is_not_started(tmp_path):
    started = []
    service = ReconService(ScanStore(tmp_path / "scans"), find_nmap=lambda _path: None,
                           start_thread=lambda run, label: started.append(label))
    scope = asyncio.run(parse_scope("127.0.0.1"))
    options = Options(ports=(9,), discover=False, icmp=False, profile="fast")
    admitted = service.admit()
    assert service.cancel_network() == []
    with pytest.raises(ReconStopped):
        service.start_netscan(scope, options, "Native inventory", "tester", admitted=admitted)
    assert service.list() == [] and started == []
    again = service.start_netscan(scope, options, "Native inventory", "tester",
                                  admitted=service.admit())
    assert again.state == "running" and len(started) == 1
