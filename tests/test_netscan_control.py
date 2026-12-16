import asyncio
import time

from src.core.netscan import Control, Options, parse_scope, probes, scan


def test_slow_loopback_greeting_times_out_without_losing_open_port():
    async def check():
        async def slow(_reader, writer):
            await asyncio.sleep(2)
            writer.close()

        server = await asyncio.start_server(slow, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            scope = await parse_scope("127.0.0.1")
            began = time.monotonic()
            result = await scan(scope, Options(ports=(port,), discover=False,
                                               icmp=False, profile="fast"),
                                started_by="tester")
            elapsed = time.monotonic() - began
        finally:
            server.close()
            await server.wait_closed()
        assert result.state == "done"
        assert result.hosts[0].ports[0].state == "open"
        assert result.hosts[0].ports[0].service is None
        assert elapsed < 1.5

    asyncio.run(check())


def test_cancel_keeps_finished_host_and_resume_skips_it(monkeypatch):
    async def check():
        async def greeting(_reader, writer):
            writer.write(b"SSH-2.0-Example_1.2\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(greeting, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        original = asyncio.open_connection

        async def delayed_open(address, selected_port, *args, **kwargs):
            if address == "127.0.0.2":
                await asyncio.sleep(5)
            return await original(address, selected_port, *args, **kwargs)

        monkeypatch.setattr(probes.asyncio, "open_connection", delayed_open)
        control = Control()
        completed = []

        def first_host(host):
            completed.append(host.key)
            control.cancel()

        try:
            scope = await parse_scope("127.0.0.1-2")
            options = Options(ports=(port,), discover=False, services=False,
                              icmp=False, profile="polite")
            partial = await scan(scope, options, started_by="tester", control=control,
                                 on_host=first_host)
            assert partial.state == "cancelled"
            assert [host.key for host in partial.hosts] == ["127.0.0.1"]
            monkeypatch.setattr(probes.asyncio, "open_connection", original)
            resumed_hosts = []
            resumed = await scan(scope, options, started_by="tester", previous=partial,
                                 on_host=lambda host: resumed_hosts.append(host.key))
        finally:
            server.close()
            await server.wait_closed()

        assert resumed.state == "done"
        assert {host.key for host in resumed.hosts} == set(scope.addresses)
        assert resumed_hosts == ["127.0.0.2"]
        assert completed == ["127.0.0.1"]

    asyncio.run(check())
