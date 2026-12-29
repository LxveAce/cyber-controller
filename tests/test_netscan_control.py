import asyncio

from src.core.netscan import Control, Options, parse_scope, probes, scan, timing

HANG = 120


async def finished(scanning):
    # A cancelled scan returns a result, so wait_for would hand back a scan it had to stop.
    async with asyncio.timeout(HANG) as guard:
        result = await scanning
    assert not guard.expired(), f"The scan did not return within {HANG} seconds"
    return result


def allow_slow_connects(monkeypatch, profile):
    # A busy computer can take longer than the profile allows to complete a loopback connect.
    parallel, per_second, _timeout, retries = timing._PROFILES[profile]
    monkeypatch.setitem(timing._PROFILES, profile, (parallel, per_second, HANG, retries))


def test_slow_loopback_greeting_times_out_without_losing_open_port(monkeypatch):
    allow_slow_connects(monkeypatch, "fast")

    async def check():
        let_go = asyncio.Event()

        async def silent(_reader, writer):
            await let_go.wait()
            writer.close()

        server = await asyncio.start_server(silent, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            scope = await parse_scope("127.0.0.1")
            result = await finished(scan(scope, Options(ports=(port,), discover=False,
                                                        icmp=False, profile="fast"),
                                         started_by="tester"))
        finally:
            let_go.set()
            server.close()
            await server.wait_closed()
        assert result.state == "done"
        assert result.hosts[0].ports[0].state == "open"
        assert result.hosts[0].ports[0].service is None
        # A greeting or an early close by the server would have left a script.
        assert result.hosts[0].ports[0].scripts == []

    asyncio.run(check())


def test_cancel_keeps_finished_host_and_resume_skips_it(monkeypatch):
    allow_slow_connects(monkeypatch, "polite")

    async def check():
        async def greeting(_reader, writer):
            writer.write(b"SSH-2.0-Example_1.2\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(greeting, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        original = asyncio.open_connection
        second_opening = asyncio.Event()
        never = asyncio.Event()

        async def delayed_open(address, selected_port, *args, **kwargs):
            if address == "127.0.0.2":
                second_opening.set()
                await never.wait()
            # The first host cancels the scan as it finishes, and the second must be in flight then.
            await second_opening.wait()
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
            partial = await finished(scan(scope, options, started_by="tester", control=control,
                                          on_host=first_host))
            assert partial.state == "cancelled"
            assert [host.key for host in partial.hosts] == ["127.0.0.1"]
            monkeypatch.setattr(probes.asyncio, "open_connection", original)
            resumed_hosts = []
            resumed = await finished(scan(scope, options, started_by="tester", previous=partial,
                                          on_host=lambda host: resumed_hosts.append(host.key)))
        finally:
            server.close()
            await server.wait_closed()

        assert resumed.state == "done"
        assert {host.key for host in resumed.hosts} == set(scope.addresses)
        assert resumed_hosts == ["127.0.0.2"]
        assert completed == ["127.0.0.1"]

    asyncio.run(check())
