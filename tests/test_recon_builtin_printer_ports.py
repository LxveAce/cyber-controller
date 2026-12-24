import socket
import threading

import pytest


@pytest.fixture
def engine(monkeypatch):
    from src.core.recon import builtin_scan

    monkeypatch.setattr(builtin_scan, "read_neighbours", lambda: {})
    return builtin_scan


def _silent_printer(port):
    server = socket.socket()
    try:
        server.bind(("127.0.0.1", port))
    except OSError as error:
        server.close()
        pytest.skip(f"loopback port {port} is in use: {error}")
    server.listen()
    received = []

    def serve():
        client, _ = server.accept()
        with client:
            client.settimeout(3)
            data = b""
            try:
                while chunk := client.recv(4096):
                    data += chunk
            except OSError:
                pass
            received.append(data)

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    return server, worker, received


def _scan(engine, **options):
    from src.core.recon.targets import parse_targets

    return engine.run_scan(
        parse_targets("127.0.0.1"),
        engine.BuiltinOptions(ports=(9100,), discovery=False, names=False, timeout_s=0.5,
                              **options),
        on_output=lambda line: None,
        on_host=lambda host: None,
        on_progress=lambda value: None,
        should_cancel=lambda: False,
        scan_id="20261224-120000-abcd",
    )


@pytest.mark.parametrize(
    ("options", "expected"),
    [({}, b""), ({"probe_every_port": True}, b"HEAD / HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n")],
)
def test_silent_printer_port_gets_bytes_only_when_asked(engine, options, expected):
    server, worker, received = _silent_printer(9100)
    try:
        result = _scan(engine, **options)
        worker.join(5)
    finally:
        server.close()
    assert result.hosts[0].ports[0].state == "open"
    assert received == [expected]
    labelled = any("9100" in warning and "print" in warning for warning in result.warnings)
    assert labelled == bool(options)
    assert ("--allports" in result.command) == bool(options)
