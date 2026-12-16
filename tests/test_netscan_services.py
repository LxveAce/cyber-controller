import asyncio

import pytest

from src.core.netscan import Options, parse_scope, scan


@pytest.mark.parametrize(
    ("kind", "reply", "expected_request"),
    [
        ("ssh", b"SSH-2.0-Example_1.2\r\n", None),
        ("smtp", b"220 mail.example.test ESMTP ExampleSMTP/1.2\r\n", None),
        ("ftp", b"220 ExampleFTP/1.2 ready\r\n", None),
        ("pop3", b"+OK ExamplePOP/1.2 ready\r\n", None),
        ("imap", b"* OK ExampleIMAP/1.2 ready\r\n", None),
        ("mysql", b"\x1b\x00\x00\x00\x0aExampleSQL-1.2\x00" + b"\x00" * 12, None),
        ("redis", b"+PONG\r\n", b"PING\r\n"),
        ("vnc", b"RFB 003.008\n", None),
        ("telnet", b"\xff\xfb\x01welcome\r\n", None),
        ("http", b"HTTP/1.0 200 OK\r\nServer: ExampleHTTP/1.2\r\n"
         b"Content-Type: text/html\r\n\r\n<title>Example page</title>", b"GET /"),
    ],
)
def test_service_readers_on_loopback(kind, reply, expected_request):
    async def check():
        seen = []

        async def listener(reader, writer):
            if expected_request is not None:
                seen.append(await asyncio.wait_for(reader.read(4096), 2))
            writer.write(reply)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        server = await asyncio.start_server(listener, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            scope = await parse_scope("127.0.0.1")
            result = await scan(scope, Options(ports=(port,), discover=False, icmp=False,
                                               profile="fast", service_hints={port: kind}),
                                started_by="tester")
        finally:
            server.close()
            await server.wait_closed()
        assert result.state == "done"
        finding = result.hosts[0].ports[0]
        assert finding.state == "open"
        assert finding.service is not None
        assert finding.service.name == kind
        assert finding.scripts
        assert any(script.data["bytes_hex"] for script in finding.scripts)
        if expected_request is not None:
            assert seen and expected_request in seen[0]
        if kind == "ssh":
            assert finding.service.product == "Example"
            assert finding.service.version == "1.2"

    asyncio.run(check())
