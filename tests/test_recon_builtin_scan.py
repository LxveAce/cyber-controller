import asyncio
import errno
import ipaddress
import socket
import ssl
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

#: The most a test waits for another thread to get somewhere. It ends a test that would hang, and
#: no test is paced by it.
HAND_OVER_LIMIT = 60.0


@pytest.fixture
def engine(monkeypatch):
    from src.core.recon import builtin_scan

    monkeypatch.setattr(builtin_scan, "read_neighbours", lambda: {})
    return builtin_scan


class Reader:
    def __init__(self, greeting=b""):
        self.greeting = greeting

    async def read(self, size):
        greeting, self.greeting = self.greeting, b""
        return greeting[:size]


class Writer:
    def __init__(self):
        self.data = b""
        self.closed = False
        self.transport = self

    def write(self, data):
        self.data += data

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    def abort(self):
        self.closed = True

    async def wait_closed(self):
        pass


def scan(engine, *, text="127.0.0.1", ports=(12345,), connection=None, **options):
    from src.core.recon.targets import parse_targets

    callbacks = {"output": [], "hosts": [], "progress": []}
    kwargs = {} if connection is None else {"open_connection": connection}
    result = engine.run_scan(
        parse_targets(text),
        engine.BuiltinOptions(ports=ports, discovery=False, names=False, **options),
        on_output=callbacks["output"].append,
        on_host=callbacks["hosts"].append,
        on_progress=callbacks["progress"].append,
        should_cancel=lambda: False,
        scan_id="20261111-120000-abcd",
        **kwargs,
    )
    return result, callbacks


@contextmanager
def listener(handler, context=None):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    stopped = threading.Event()
    errors = []
    clients = []

    def serve_client(client):
        try:
            with client:
                client.settimeout(3)
                if context is not None:
                    with context.wrap_socket(client, server_side=True) as secure:
                        handler(secure)
                else:
                    handler(client)
        except OSError as error:
            if not stopped.is_set():
                errors.append(error)

    def serve():
        while not stopped.is_set():
            try:
                client, _ = server.accept()
            except OSError:
                return
            worker = threading.Thread(target=serve_client, args=(client,), daemon=True)
            clients.append(worker)
            worker.start()

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        yield server.getsockname()[1]
    finally:
        stopped.set()
        server.close()
        for client in clients:
            client.join(3)
        assert not errors


async def no_greeting_connection(host, port):
    assert host in ("127.0.0.1", "::1")
    reader, writer = await asyncio.open_connection(host, port)

    class NoGreeting:
        first = True

        async def read(self, size):
            if self.first:
                self.first = False
                return b""
            return await reader.read(size)

    return NoGreeting(), writer


@pytest.mark.parametrize(
    ("text", "expected"),
    [("22,80,8000-8002", (22, 80, 8000, 8001, 8002)), ("80,22,80", (22, 80))],
)
def test_port_lists(engine, text, expected):
    assert engine.parse_ports(text) == expected


def test_all_and_common_ports(engine):
    assert engine.parse_ports("-") == tuple(range(1, 65536))
    assert engine.parse_ports("common") == engine.COMMON_PORTS
    assert 140 <= len(engine.COMMON_PORTS) <= 170
    assert len(set(engine.COMMON_PORTS)) == len(engine.COMMON_PORTS)


@pytest.mark.parametrize("text", ["", "0", "65536", "80-22", "junk", "22,,80"])
def test_bad_ports(engine, text):
    with pytest.raises(ValueError, match=r"\.$"):
        engine.parse_ports(text)


def test_ssh_listener(engine):
    def greet(client):
        client.sendall(b"SSH-2.0-OpenSSH_9.6p1\r\n")

    with listener(greet) as port:
        result, callbacks = scan(engine, ports=(port,))
    service = result.hosts[0].ports[0].service
    assert result.hosts[0].ports[0].state == "open"
    assert (service.name, service.product, service.version, service.method) == (
        "ssh",
        "OpenSSH",
        "9.6p1",
        "probed",
    )
    assert result.engine == "builtin" and result.state == "done"
    assert result.scanner.startswith("Cyber Controller ")
    assert result.hosts_up == result.hosts_total == 1
    assert callbacks["hosts"] == result.hosts
    assert callbacks["progress"][-1] == 100
    assert callbacks["output"]


def test_http_listener(engine, monkeypatch):
    requests = []

    def http(client):
        requests.append(client.recv(2048))
        client.sendall(b"HTTP/1.0 200 OK\r\nServer: nginx/1.26.2\r\n\r\n")

    with listener(http) as port:
        monkeypatch.setattr(engine, "HTTP_PORTS", {port})
        result, _ = scan(engine, ports=(port,), connection=no_greeting_connection)
    service = result.hosts[0].ports[0].service
    assert (service.name, service.product, service.version) == ("http", "nginx", "1.26.2")
    assert requests == [b"HEAD / HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n"]


def test_self_signed_tls_names(engine, tmp_path, monkeypatch):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "lab.example")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("lab.example"),
                    x509.DNSName("other.example"),
                    x509.DNSName("*.example"),
                    x509.IPAddress(ipaddress.ip_address("::1")),
                ]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    certfile, keyfile = tmp_path / "cert.pem", tmp_path / "key.pem"
    certfile.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certfile, keyfile)

    def http(client):
        client.recv(2048)
        client.sendall(b"HTTP/1.0 200 OK\r\nServer: Caddy\r\n\r\n")

    with listener(http, context) as port:
        monkeypatch.setattr(engine, "TLS_PORTS", (port,))
        result, _ = scan(engine, ports=(port,), connection=no_greeting_connection)
    host = result.hosts[0]
    assert {name.name for name in host.hostnames} == {"lab.example", "other.example", "::1"}
    assert all(name.type == "" for name in host.hostnames)
    script = host.ports[0].scripts[0]
    assert script.id == "ssl-cert"
    assert script.data == {
        "common_name": "lab.example",
        "dns_names": ["lab.example", "other.example", "*.example"],
        "ip_addresses": ["::1"],
    }
    assert host.ports[0].service.tunnel == "ssl"


def test_unbound_loopback_port_is_closed(engine):
    reserved = socket.socket()
    reserved.bind(("127.0.0.1", 0))
    errors = []

    async def connection(host, port):
        try:
            return await asyncio.open_connection(host, port)
        except OSError as exc:
            errors.append((repr(exc), exc.errno, getattr(exc, "winerror", None)))
            raise

    try:
        result, _ = scan(
            engine,
            ports=(reserved.getsockname()[1],),
            services=False,
            timeout_s=5,
            connection=connection,
        )
    finally:
        reserved.close()
    assert result.hosts[0].ports[0].state == "closed", errors


@pytest.mark.parametrize("failure", [TimeoutError(), OSError(errno.ENETUNREACH, "unreachable")])
def test_timeout_and_unreachable_are_filtered(engine, failure):
    async def connection(host, port):
        assert host == "127.0.0.1"
        raise failure

    result, _ = scan(engine, connection=connection, services=False)
    assert result.hosts[0].ports[0].state == "filtered"


def test_closed_port_summary(engine):
    async def connection(host, port):
        raise ConnectionRefusedError()

    result, _ = scan(
        engine, ports=tuple(range(20000, 20011)), connection=connection, services=False
    )
    host = result.hosts[0]
    assert host.ports == []
    assert [(group.state, group.count) for group in host.extraports] == [("closed", 11)]


@pytest.mark.parametrize(
    ("failure", "status", "reason"),
    [
        (ConnectionRefusedError(), "up", "conn-refused"),
        (TimeoutError(), "down", "no response, seems down"),
    ],
)
def test_discovery_outcomes(engine, failure, status, reason):
    from src.core.recon.targets import parse_targets

    lines = []

    async def connection(host, port):
        raise failure

    result = engine.run_scan(
        parse_targets("127.0.0.1"),
        engine.BuiltinOptions(ports=(20000,), services=False, names=False),
        on_output=lines.append,
        on_host=lambda host: None,
        on_progress=lambda value: None,
        should_cancel=lambda: False,
        scan_id="discovery",
        open_connection=connection,
    )
    assert (result.hosts[0].status, result.hosts[0].reason) == (status, reason)
    if status == "down":
        assert not result.hosts[0].ports
        assert "127.0.0.1 seems down (no response)." in lines
        assert "Scan done: 0 up, 1 seem down (no response)." in lines
        assert any("seem down" in note and "silent" in note for note in result.warnings)


def test_cancel_retains_finished_hosts_and_stops_connecting(engine):
    from src.core.recon.targets import parse_targets

    completed, calls, calls_at_cancel = [], [], []

    async def connection(host, port):
        assert not completed
        calls.append((host, port))
        return Reader(), Writer()

    def finished(host):
        if not completed:
            calls_at_cancel.extend(calls)
        completed.append(host)

    result = engine.run_scan(
        parse_targets("127.0.0.1 ::1"),
        engine.BuiltinOptions(
            ports=(12345,), discovery=False, services=False, names=False, concurrency=1
        ),
        on_output=lambda line: None,
        on_host=finished,
        on_progress=lambda value: None,
        should_cancel=lambda: bool(completed),
        scan_id="cancel",
        open_connection=connection,
    )
    assert result.state == "cancelled"
    assert result.hosts
    assert result.hosts == completed
    assert calls == calls_at_cancel


def test_estimate_and_connection_limit(engine):
    from src.core.recon.targets import parse_targets

    active = maximum = calls = 0

    async def connection(host, port):
        nonlocal active, maximum, calls
        assert host in ("127.0.0.1", "::1")
        calls += 1
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0)
        active -= 1
        return Reader(), Writer()

    targets = parse_targets("127.0.0.1 ::1")
    options = engine.BuiltinOptions(
        ports=(20, 21, 22, 23), discovery=False, services=False, names=False, concurrency=2
    )
    engine.run_scan(
        targets,
        options,
        on_output=lambda line: None,
        on_host=lambda host: None,
        on_progress=lambda value: None,
        should_cancel=lambda: False,
        scan_id="estimate",
        open_connection=connection,
    )
    assert engine.estimate(targets, options) == calls == 8
    assert maximum == 2
    assert engine.estimate(parse_targets("lab.example"), options) == 4


def test_names_neighbours_and_table_service(engine, monkeypatch):
    reads = []
    monkeypatch.setattr(socket, "gethostbyaddr", lambda ip: ("loopback.example", [], [ip]))
    monkeypatch.setattr(socket, "getservbyport", lambda port, protocol: "fixture-service")
    monkeypatch.setattr(
        engine, "read_neighbours", lambda: reads.append(True) or {"127.0.0.1": "00:11:22:33:44:55"}
    )
    monkeypatch.setattr(engine, "lookup_vendor", lambda mac: "Fixture Vendor")

    async def connection(host, port):
        return Reader(b"unknown service\r\n"), Writer()

    from src.core.recon.targets import parse_targets

    result = engine.run_scan(
        parse_targets("127.0.0.1"),
        engine.BuiltinOptions(ports=(12345,), discovery=False),
        on_output=lambda line: None,
        on_host=lambda host: None,
        on_progress=lambda value: None,
        should_cancel=lambda: False,
        scan_id="names",
        open_connection=connection,
    )
    host = result.hosts[0]
    assert [(name.name, name.type) for name in host.hostnames] == [("loopback.example", "PTR")]
    assert [(addr.addr, addr.vendor) for addr in host.addresses if addr.type == "mac"] == [
        ("00:11:22:33:44:55", "Fixture Vendor")
    ]
    assert (host.ports[0].service.name, host.ports[0].service.method) == (
        "fixture-service",
        "table",
    )
    assert reads == [True]


def test_tls_certificate_survives_a_non_http_service(engine, monkeypatch):
    from src.core.recon.signatures import TlsInfo

    monkeypatch.setattr(engine, "_certificate_names", lambda der: (TlsInfo("tls.example"), False))

    class TlsWriter(Writer):
        async def start_tls(self, context, **kwargs):
            assert context.verify_mode == ssl.CERT_NONE

        def get_extra_info(self, name):
            return self

        def getpeercert(self, binary):
            return b"fixture certificate"

        async def drain(self):
            raise ConnectionResetError()

    async def connection(host, port):
        return Reader(), TlsWriter()

    result, _ = scan(engine, ports=(443,), connection=connection)
    port = result.hosts[0].ports[0]
    assert port.service.name == "ssl"
    assert port.scripts[0].data["common_name"] == "tls.example"


def test_plain_http_on_a_tls_port_falls_back_after_handshake_error(engine):
    calls = []

    class NotTls(Writer):
        async def start_tls(self, context, **kwargs):
            raise ssl.SSLError("not TLS")

    class HttpReader(Reader):
        async def read(self, size):
            return b"HTTP/1.0 200 OK\r\nServer: fixture/1.0\r\n\r\n"

    async def connection(host, port):
        calls.append((host, port))
        if len(calls) == 1:
            return Reader(), NotTls()
        return HttpReader(), Writer()

    result, _ = scan(engine, ports=(443,), connection=connection)
    port = result.hosts[0].ports[0]
    assert (port.service.name, port.service.product) == ("http", "fixture")
    assert len(calls) == 2


def test_hostname_port_check_bound_and_unscanned_log(engine, monkeypatch):
    from src.core.recon.targets import parse_targets

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 0, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
        ],
    )
    calls = []

    async def connection(host, port):
        calls.append((host, port))
        return Reader(), Writer()

    result, callbacks = scan(
        engine, text="lab.example", ports=(12345,), connection=connection, services=False
    )
    assert calls == [("127.0.0.1", 12345)]
    assert engine.estimate(
        parse_targets("lab.example"), engine.BuiltinOptions(ports=(12345,), discovery=False)
    ) == len(calls)
    assert [(name.name, name.type) for name in result.hosts[0].hostnames] == [
        ("lab.example", "user")
    ]
    assert any("::1 (not scanned)" in line for line in callbacks["output"])


@pytest.mark.parametrize("text", ["missing.example", "missing.example 127.0.0.1"])
def test_resolution_failure_warns_and_continues(engine, monkeypatch, text):
    def resolve(*args, **kwargs):
        raise socket.gaierror("fixture")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)

    async def connection(host, port):
        assert host == "127.0.0.1"
        return Reader(), Writer()

    result, callbacks = scan(engine, text=text, connection=connection, services=False)
    assert result.warnings == ["Could not resolve target 'missing.example'."]
    assert result.warnings[0] in callbacks["output"]
    if text == "missing.example":
        assert result.state == "failed"
        assert result.message == "No targets could be resolved."
    else:
        assert result.state == "done"
        assert len(result.hosts) == 1


def test_http_headers_can_arrive_in_separate_reads(engine, monkeypatch):
    monkeypatch.setattr(engine, "HTTP_PORTS", {12345})
    chunks = iter([b"", b"HTTP/1.0 200 OK\r\nSer", b"ver: fixture/2.0\r\n\r\n"])

    class Fragmented:
        async def read(self, size):
            return next(chunks, b"")

    async def connection(host, port):
        return Fragmented(), Writer()

    result, _ = scan(engine, connection=connection)
    service = result.hosts[0].ports[0].service
    assert (service.name, service.product, service.version) == ("http", "fixture", "2.0")


def test_http_probe_keeps_headers_received_before_timeout(engine, monkeypatch):
    monkeypatch.setattr(engine, "HTTP_PORTS", {12345})
    chunks = iter([b"", b"HTTP/1.0 200 OK\r\nServer: fixture/2.0\r\n"])

    class PartialResponse:
        async def read(self, size):
            chunk = next(chunks, None)
            if chunk is None:
                raise TimeoutError()
            return chunk

    async def connection(host, port):
        return PartialResponse(), Writer()

    result, _ = scan(engine, connection=connection)
    service = result.hosts[0].ports[0].service
    assert (service.name, service.product, service.version) == ("http", "fixture", "2.0")


def test_discovery_port_checks_stay_within_estimate(engine):
    from src.core.recon.targets import parse_targets

    calls = []
    writers = []

    async def connection(host, port):
        calls.append((host, port))
        writer = Writer()
        writers.append(writer)
        return Reader(), writer

    targets = parse_targets("127.0.0.1")
    options = engine.BuiltinOptions(ports=(12345,), services=False, names=False)
    result = engine.run_scan(
        targets,
        options,
        on_output=lambda line: None,
        on_host=lambda host: None,
        on_progress=lambda value: None,
        should_cancel=lambda: False,
        scan_id="discovery-limit",
        open_connection=connection,
    )
    assert result.hosts[0].reason == "syn-ack"
    assert len(calls) <= engine.estimate(targets, options)
    assert all(writer.closed for writer in writers)


def test_filtered_summary_counts_every_port(engine):
    async def connection(host, port):
        raise TimeoutError()

    result, _ = scan(
        engine, ports=tuple(range(20000, 20011)), connection=connection, services=False
    )
    host = result.hosts[0]
    assert host.ports == []
    assert [(group.state, group.count) for group in host.extraports] == [("filtered", 11)]


def test_reverse_dns_cancellation_does_not_wait_for_system_resolver(engine, monkeypatch):
    released = threading.Event()
    entered = threading.Event()
    lookups = []

    def resolve(address):
        lookups.append(threading.current_thread())
        entered.set()
        released.wait(3)
        return "late.example", [], [address]

    monkeypatch.setattr(socket, "gethostbyaddr", resolve)
    try:
        assert asyncio.run(engine._reverse_name("127.0.0.1", 1.0, entered.is_set)) == ""
        assert entered.is_set()
    finally:
        released.set()
        for lookup in lookups:
            lookup.join(2)


def test_cancel_during_forward_dns_keeps_completed_hosts(engine, monkeypatch):
    from src.core.recon.targets import parse_targets

    entered, released, cancelled, finished = (threading.Event() for _ in range(4))
    host_finished = threading.Event()
    lookups, connections, results, errors = [], [], [], []

    def resolve(*args, **kwargs):
        lookups.append(threading.current_thread())
        entered.set()
        released.wait(2)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

    async def connection(host, port):
        connections.append((host, port))
        return Reader(), Writer()

    def run():
        try:
            results.append(
                engine.run_scan(
                    parse_targets("127.0.0.1 blocked.example"),
                    engine.BuiltinOptions(
                        ports=(12345,), discovery=False, services=False, names=False, timeout_s=1
                    ),
                    on_output=lambda line: None,
                    on_host=lambda host: host_finished.set(),
                    on_progress=lambda value: None,
                    should_cancel=cancelled.is_set,
                    scan_id="dns-cancel",
                    open_connection=connection,
                )
            )
        except BaseException as error:
            errors.append(error)
        finally:
            finished.set()

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    try:
        assert entered.wait(1)
        assert host_finished.wait(1)
        cancelled.set()
        assert finished.wait(0.3), "Cancellation waited for the blocked resolver"
        assert not errors
        assert results[0].state == "cancelled"
        assert len(results[0].hosts) == 1
        assert connections == [("127.0.0.1", 12345)]
    finally:
        released.set()
        worker.join(2)
        for lookup in lookups:
            lookup.join(2)


def test_forward_dns_deadline_warns_and_scans_next_literal(engine, monkeypatch):
    """The lookup answers only once the test is over, and the scan looks at its deadline only
    once the lookup has begun, however late the lookup's thread runs."""
    entered, released = threading.Event(), threading.Event()
    lookups = []

    def resolve(*args, **kwargs):
        lookups.append(threading.current_thread())
        entered.set()
        released.wait(HAND_OVER_LIMIT)
        return [(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 0, 0, 0))]

    class LookupBegun(threading.Thread):
        def start(self):
            super().start()
            assert entered.wait(HAND_OVER_LIMIT), "the lookup did not begin"

    monkeypatch.setattr(engine, "threading", SimpleNamespace(Thread=LookupBegun))
    # Slots of its own: a lookup an earlier test left running holds a shared one until it returns.
    monkeypatch.setattr(engine, "_DNS_SLOTS", threading.BoundedSemaphore(4))

    async def connection(host, port):
        assert host in ("127.0.0.1", "::1")
        return Reader(), Writer()

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    try:
        result, callbacks = scan(
            engine,
            text="blocked.example 127.0.0.1",
            connection=connection,
            services=False,
            timeout_s=0.01,
        )
        assert entered.is_set()
        assert result.state == "done" and len(result.hosts) == 1
        assert result.warnings == [
            "Could not resolve target 'blocked.example' before the deadline."
        ]
        assert result.warnings[0] in callbacks["output"]
    finally:
        released.set()
        for lookup in lookups:
            lookup.join(HAND_OVER_LIMIT)


def test_dns_work_is_bounded_across_scans_and_recovers(engine, monkeypatch):
    from src.core.recon.targets import parse_targets

    released = threading.Event()
    occupied = threading.Event()
    active = peak = calls = 0
    lookups = []
    forward_calls = []
    lock = threading.Lock()

    def reverse(address):
        nonlocal active, peak, calls
        with lock:
            lookups.append(threading.current_thread())
            active += 1
            peak = max(peak, active)
            calls += 1
            if calls == 4:
                occupied.set()
        try:
            released.wait()
            return "recovered.example", [], [address]
        finally:
            with lock:
                active -= 1

    async def connection(host, port):
        raise ConnectionRefusedError()

    def forward(*args, **kwargs):
        forward_calls.append(args[0])
        assert released.is_set(), "Forward DNS bypassed the occupied shared slots"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

    def run(text):
        return engine.run_scan(
            parse_targets(text),
            engine.BuiltinOptions(ports=(12345,), discovery=False, services=False, timeout_s=0.01),
            on_output=lambda line: None,
            on_host=lambda host: None,
            on_progress=lambda value: None,
            should_cancel=lambda: False,
            scan_id="dns-cap",
            open_connection=connection,
        )

    monkeypatch.setattr(socket, "gethostbyaddr", reverse)
    monkeypatch.setattr(socket, "getaddrinfo", forward)
    try:
        assert len(run("127.0.0.1-3").hosts) == 3
        assert len(run("127.0.0.4-6").hosts) == 3
        assert occupied.wait(HAND_OVER_LIMIT), "the four reverse lookups did not start"
        blocked = run("waiting.example 127.0.0.7")
        assert len(blocked.hosts) == 1
        assert blocked.warnings == [
            "Could not resolve target 'waiting.example' before the deadline."
        ]
        assert forward_calls == []
        assert (active, peak, calls) == (4, 4, 4)
    finally:
        released.set()
        for lookup in lookups:
            lookup.join(HAND_OVER_LIMIT)
            assert not lookup.is_alive()
    result = run("127.0.0.1")
    assert [(name.name, name.type) for name in result.hosts[0].hostnames] == [
        ("recovered.example", "PTR")
    ]
    assert active == 0 and peak == 4 and calls == 5
    assert len(run("waiting.example").hosts) == 1
    assert forward_calls == ["waiting.example"]
    assert active == 0 and peak == 4 and calls == 6


@pytest.mark.parametrize("mode", ["plain", "tls-fallback", "cancel"])
def test_close_deadline_aborts_before_reusing_connection_capacity(engine, mode):
    from src.core.recon.targets import parse_targets

    live = peak = aborts = calls = 0
    cancelled = False

    class SlowClose(Writer):
        def __init__(self):
            super().__init__()
            self.transport = self
            self.aborted = False

        async def wait_closed(self):
            raise TimeoutError()

        async def start_tls(self, context, **kwargs):
            raise ssl.SSLError("not TLS")

        def abort(self):
            nonlocal live, aborts
            if not self.aborted:
                live -= 1
                aborts += 1
                self.aborted = True

    async def connection(host, port):
        nonlocal live, peak, calls, cancelled
        live += 1
        peak = max(peak, live)
        calls += 1
        if mode == "cancel":
            cancelled = True
        return Reader(), SlowClose()

    result = engine.run_scan(
        parse_targets("127.0.0.1"),
        engine.BuiltinOptions(
            ports=(443,) if mode == "tls-fallback" else (20000, 20001, 20002),
            discovery=False,
            names=False,
            services=mode == "tls-fallback",
            concurrency=1,
        ),
        on_output=lambda line: None,
        on_host=lambda host: None,
        on_progress=lambda value: None,
        should_cancel=lambda: cancelled,
        scan_id="close-cap",
        open_connection=connection,
    )
    assert live == 0 and peak == 1 and aborts == calls
    assert result.state == ("cancelled" if mode == "cancel" else "done")


def test_tls_fallback_failure_releases_original_writer_once(engine):
    calls = 0
    close_calls = 0

    class PendingClose(Writer):
        def __init__(self):
            super().__init__()
            self.transport = self
            self.close_waiter = asyncio.get_running_loop().create_future()

        async def start_tls(self, context, **kwargs):
            raise ssl.SSLError("not TLS")

        async def wait_closed(self):
            await self.close_waiter

        def close(self):
            nonlocal close_calls
            close_calls += 1
            super().close()

        def abort(self):
            def finish():
                if not self.close_waiter.done():
                    self.close_waiter.set_result(None)

            loop = asyncio.get_running_loop()
            loop.call_soon(lambda: loop.call_soon(finish))

    async def connection(host, port):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise ConnectionRefusedError()
        return Reader(), PendingClose()

    result, _ = scan(engine, ports=(443,), connection=connection, timeout_s=0.1)
    assert result.state == "done" and result.hosts[0].ports[0].state == "open"
    assert calls == 2
    assert close_calls == 1


def test_delayed_abort_keeps_shared_close_waiter_usable(engine):
    async def check():
        loop = asyncio.get_running_loop()
        shared = loop.create_future()

        class DelayedAbort(Writer):
            async def wait_closed(self):
                await shared

            def abort(self):
                def finish():
                    if not shared.done():
                        shared.set_result(None)

                loop.call_soon(lambda: loop.call_soon(finish))

        writer = DelayedAbort()
        await engine._close(writer, 0.1)
        assert shared.done() and not shared.cancelled()
        await engine._close(writer, 0.1)

    asyncio.run(check())


@pytest.mark.parametrize("services", (False, True))
@pytest.mark.parametrize("concurrency", (1, 3))
def test_abort_deadline_fails_scan_before_opening_more_connections(engine, services, concurrency):
    calls = []
    writers = []

    class NeverClosed(Writer):
        def __init__(self):
            super().__init__()
            self.close_calls = 0
            self.waiter = asyncio.get_running_loop().create_future()

        def close(self):
            self.close_calls += 1

        async def wait_closed(self):
            await self.waiter

        async def start_tls(self, *args, **kwargs):
            raise ssl.SSLError("handshake failed")

    async def connection(host, port):
        calls.append((host, port))
        writer = NeverClosed()
        writers.append(writer)
        return Reader(), writer

    result, _ = scan(
        engine,
        ports=(443, 20001, 20002, 20003),
        connection=connection,
        services=services,
        concurrency=concurrency,
        timeout_s=0.01,
    )
    assert result.state == "failed"
    assert result.message == "A connection did not close after it was aborted."
    assert calls == [("127.0.0.1", port) for port in (443, 20001, 20002)[:concurrency]]
    assert len(writers) == concurrency
    assert all(writer.close_calls == 1 and writer.waiter.cancelled() for writer in writers)


def test_silent_hosts_run_concurrently_with_bounded_admission(engine):
    from src.core.recon.targets import parse_targets

    active = peak = host_peak = calls = 0
    by_host = {}
    started = time.monotonic()

    async def connection(host, port):
        nonlocal active, peak, host_peak, calls
        assert ipaddress.ip_address(host).is_loopback
        active += 1
        calls += 1
        by_host[host] = by_host.get(host, 0) + 1
        peak = max(peak, active)
        host_peak = max(host_peak, len(by_host))
        try:
            await asyncio.get_running_loop().create_future()
        finally:
            active -= 1
            by_host[host] -= 1
            if not by_host[host]:
                del by_host[host]

    result = engine.run_scan(
        parse_targets("127.0.0.1-200"),
        engine.BuiltinOptions(services=False, names=False, timeout_s=0.2, concurrency=200),
        on_output=lambda line: None,
        on_host=lambda host: None,
        on_progress=lambda value: None,
        should_cancel=lambda: time.monotonic() - started > 2.5,
        scan_id="silent-range",
        open_connection=connection,
    )
    elapsed = time.monotonic() - started
    assert result.state == "done" and len(result.hosts) == 200, (elapsed, len(result.hosts))
    assert calls == 200 * len(engine.DISCOVERY_PORTS)
    assert elapsed < 2.5
    assert 1 < host_peak <= 64 and peak <= 200
    assert active == 0 and not by_host


@pytest.mark.parametrize("ports, expected", [("common", "common"), ("-", "-"), ("22,80", "22,80")])
def test_recorded_command_uses_port_shorthand(engine, ports, expected):
    from src.core.recon.targets import parse_targets

    result = engine.run_scan(
        parse_targets("127.0.0.1"),
        engine.BuiltinOptions(ports=engine.parse_ports(ports), names=False),
        on_output=lambda line: None,
        on_host=lambda host: None,
        on_progress=lambda value: None,
        should_cancel=lambda: True,
        scan_id="command",
    )
    assert result.command == f"builtin -p {expected} 127.0.0.1"


def test_recorded_command_says_when_live_host_discovery_was_skipped(engine):
    from src.core.recon.targets import parse_targets

    result = engine.run_scan(
        parse_targets("127.0.0.1"),
        engine.BuiltinOptions(ports=(22,), discovery=False, names=False),
        on_output=lambda line: None,
        on_host=lambda host: None,
        on_progress=lambda value: None,
        should_cancel=lambda: True,
        scan_id="command",
    )
    assert result.command == "builtin -Pn -p 22 127.0.0.1"


def test_malformed_certificate_gives_one_warning_and_no_names(engine):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from cryptography.x509.oid import NameOID

    key = ed25519.Ed25519PrivateKey.generate()
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "invalid.example")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(2)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, None)
        .public_bytes(serialization.Encoding.DER)
    )

    class InvalidCertificate(Writer):
        async def start_tls(self, context, **kwargs):
            pass

        def get_extra_info(self, name):
            return self

        def getpeercert(self, binary):
            return b"\x31" + certificate[1:]

    async def connection(host, port):
        return Reader(), InvalidCertificate()

    result, _ = scan(engine, ports=(443,), connection=connection)
    assert result.warnings == ["Could not read certificate names from 127.0.0.1:443."]
    assert result.hosts[0].hostnames == []
    assert result.hosts[0].ports[0].scripts[0].data == {
        "common_name": "",
        "dns_names": [],
        "ip_addresses": [],
    }


def test_hosts_share_live_connection_cap_and_return_address_order(engine):
    active = peak = host_peak = 0
    by_host = {}

    class LiveWriter(Writer):
        def __init__(self, host):
            super().__init__()
            self.host = host

        async def wait_closed(self):
            nonlocal active
            await asyncio.sleep(0.02 if self.host == "127.0.0.10" else 0.001)
            active -= 1
            by_host[self.host] -= 1
            if not by_host[self.host]:
                del by_host[self.host]

    async def connection(host, port):
        nonlocal active, peak, host_peak
        active += 1
        by_host[host] = by_host.get(host, 0) + 1
        peak = max(peak, active)
        host_peak = max(host_peak, len(by_host))
        return Reader(), LiveWriter(host)

    result, callbacks = scan(
        engine,
        text="127.0.0.10 127.0.0.2 127.0.0.1 ::1",
        ports=(20000, 20001, 20002),
        connection=connection,
        services=False,
        concurrency=5,
    )
    addresses = [host.addresses[0].addr for host in result.hosts]
    assert addresses == ["127.0.0.1", "127.0.0.2", "127.0.0.10", "::1"]
    assert [host.addresses[0].addr for host in callbacks["hosts"]] != addresses
    assert all(len(host.ports) == 3 for host in result.hosts)
    assert peak == 5 and host_peak > 1 and active == 0 and not by_host


def test_cancel_across_hosts_keeps_completed_results_and_closes_every_writer(engine):
    from src.core.recon.targets import parse_targets

    completed, writers, calls, calls_at_cancel = [], [], [], []

    class SlowWriter(Writer):
        async def wait_closed(self):
            await asyncio.sleep(0.001)

    async def connection(host, port):
        assert not completed
        calls.append((host, port))
        writer = SlowWriter()
        writers.append(writer)
        return Reader(), writer

    def finished(host):
        if not completed:
            calls_at_cancel.extend(calls)
        completed.append(host)

    result = engine.run_scan(
        parse_targets("127.0.0.1-200"),
        engine.BuiltinOptions(
            ports=(20000, 20001), discovery=False, services=False, names=False, concurrency=4
        ),
        on_output=lambda line: None,
        on_host=finished,
        on_progress=lambda value: None,
        should_cancel=lambda: bool(completed),
        scan_id="multi-cancel",
        open_connection=connection,
    )
    assert result.state == "cancelled" and completed
    assert calls == calls_at_cancel and len(calls) < 400
    assert all(writer.closed for writer in writers)
    assert {id(host) for host in result.hosts} == {id(host) for host in completed}
    assert all(len(host.ports) == 2 for host in result.hosts)


def test_fatal_close_across_hosts_stops_work_and_keeps_finished_hosts(engine):
    calls, stuck = [], []

    class NeverClosed(Writer):
        def __init__(self):
            super().__init__()
            self.waiter = asyncio.get_running_loop().create_future()
            self.close_calls = 0

        def close(self):
            self.close_calls += 1
            super().close()

        async def wait_closed(self):
            await self.waiter

    async def connection(host, port):
        calls.append((host, port))
        if host == "127.0.0.1":
            return Reader(), Writer()
        writer = NeverClosed()
        stuck.append(writer)
        return Reader(), writer

    result, callbacks = scan(
        engine,
        text="127.0.0.1-200",
        ports=(20000,),
        connection=connection,
        services=False,
        concurrency=3,
        timeout_s=0.01,
    )
    assert result.state == "failed"
    assert result.message == "A connection did not close after it was aborted."
    assert [host.addresses[0].addr for host in result.hosts] == ["127.0.0.1"]
    assert callbacks["hosts"] == result.hosts
    assert len(calls) == 4 and len(stuck) == 3
    assert all(writer.close_calls == 1 and writer.waiter.cancelled() for writer in stuck)


def test_host_callback_failure_drains_other_hosts(engine):
    from src.core.recon.targets import parse_targets

    writers = []

    async def connection(host, port):
        writer = Writer()
        writers.append(writer)
        return Reader(), writer

    def broken_callback(host):
        raise RuntimeError("fixture callback failed")

    with pytest.raises(RuntimeError, match="fixture callback failed"):
        engine.run_scan(
            parse_targets("127.0.0.1-200"),
            engine.BuiltinOptions(
                ports=(20000, 20001), discovery=False, services=False, names=False, concurrency=3
            ),
            on_output=lambda line: None,
            on_host=broken_callback,
            on_progress=lambda value: None,
            should_cancel=lambda: False,
            scan_id="callback-error",
            open_connection=connection,
        )
    assert writers and all(writer.closed for writer in writers)


@pytest.mark.parametrize("with_common_name", [False, True])
def test_certificate_names_tolerate_missing_optional_fields(engine, with_common_name):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from cryptography.x509.oid import NameOID

    key = ed25519.Ed25519PrivateKey.generate()
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "lab.example")])
    now = datetime.now(timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(issuer if with_common_name else x509.Name([]))
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(3)
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
    )
    if not with_common_name:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName("san.example")]), critical=False
        )
    certificate = builder.sign(key, None).public_bytes(serialization.Encoding.DER)
    names, changed = engine._certificate_names(certificate)
    assert not changed
    assert names.common_name == ("lab.example" if with_common_name else "")
    assert names.dns_names == (() if with_common_name else ("san.example",))
    assert names.ip_addresses == ()


@pytest.fixture
def certificate_factory():
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from cryptography.x509.oid import NameOID

    key = ed25519.Ed25519PrivateKey.generate()

    def make(common_name="lab.example", alternatives=()):
        attributes = (
            []
            if common_name is None
            else [x509.NameAttribute(NameOID.COMMON_NAME, common_name, _validate=False)]
        )
        now = datetime.now(timezone.utc)
        builder = (
            x509.CertificateBuilder()
            .subject_name(x509.Name(attributes))
            .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "issuer.example")]))
            .public_key(key.public_key())
            .serial_number(4)
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1))
        )
        if alternatives:
            builder = builder.add_extension(
                x509.SubjectAlternativeName(alternatives), critical=False
            )
        return builder.sign(key, None).public_bytes(serialization.Encoding.DER)

    return make


def certificate_scan(engine, certificate, ports=(443,)):
    class CertificateWriter(Writer):
        async def start_tls(self, context, **kwargs):
            assert context.verify_mode == ssl.CERT_NONE

        def get_extra_info(self, name):
            return self

        def getpeercert(self, binary):
            return certificate

    async def connection(host, port):
        if host == "127.0.0.1":
            return Reader(), CertificateWriter()
        return Reader(b"SSH-2.0-OpenSSH_9.6\r\n"), Writer()

    return scan(engine, text="127.0.0.1-3", ports=ports, connection=connection)


@pytest.mark.parametrize("failure", ["invalid-version", "no-certificate"])
def test_certificate_failure_keeps_other_hosts(engine, certificate_factory, failure):
    certificate = certificate_factory()
    if failure == "invalid-version":
        marker = bytes.fromhex("a003020102")
        assert certificate.count(marker) == 1
        certificate = certificate.replace(marker, bytes.fromhex("a003020107"))
    else:
        certificate = None
    result, _ = certificate_scan(engine, certificate)
    assert result.state == "done" and len(result.hosts) == 3
    assert all(host.ports[0].state == "open" for host in result.hosts)
    assert result.warnings == ["Could not read certificate names from 127.0.0.1:443."]
    assert result.hosts[0].hostnames == []
    assert result.hosts[0].ports[0].scripts[0].data == {
        "common_name": "",
        "dns_names": [],
        "ip_addresses": [],
    }
    assert all(host.ports[0].service.name == "ssh" for host in result.hosts[1:])


def test_certificate_names_limit_count_across_common_dns_and_ip(engine, certificate_factory):
    from cryptography import x509

    certificate = certificate_factory(
        alternatives=[
            x509.IPAddress(ipaddress.ip_address("::1")),
            *(x509.DNSName(f"host{i}.example") for i in range(20000)),
        ]
    )
    result, _ = certificate_scan(engine, certificate)
    host = result.hosts[0]
    script = host.ports[0].scripts[0]
    assert result.state == "done" and len(result.hosts) == 3
    assert script.data == {
        "common_name": "lab.example",
        "dns_names": [f"host{i}.example" for i in range(98)],
        "ip_addresses": ["::1"],
    }
    assert len(host.hostnames) == len(script.output.splitlines()) == 100
    assert result.warnings == ["Certificate names from 127.0.0.1:443 were omitted or cleaned."]


def test_certificate_names_clean_controls_and_discard_long_or_empty_values(
    engine, certificate_factory
):
    from cryptography import x509

    certificate = certificate_factory(
        "x" * 60000,
        [
            x509.DNSName("good.example"),
            x509.DNSName("b" * 254),
            x509.DNSName("\r\n\x00"),
            x509.DNSName("c" * 253),
            x509.DNSName("clean\x1b\x00.example"),
        ],
    )
    result, _ = certificate_scan(engine, certificate)
    script = result.hosts[0].ports[0].scripts[0]
    assert script.data == {
        "common_name": "",
        "dns_names": ["good.example", "c" * 253, "clean.example"],
        "ip_addresses": [],
    }
    assert script.output == "good.example\n" + "c" * 253 + "\nclean.example"
    assert result.warnings == ["Certificate names from 127.0.0.1:443 were omitted or cleaned."]


def test_certificate_common_name_removes_unicode_controls(engine, certificate_factory):
    result, _ = certificate_scan(
        engine, certificate_factory("a\r\n\x1b\x00\x85\u202e\u2028\u2029.example")
    )
    host = result.hosts[0]
    assert [name.name for name in host.hostnames] == ["a.example"]
    assert host.ports[0].scripts[0].data["common_name"] == "a.example"
    assert result.warnings == ["Certificate names from 127.0.0.1:443 were omitted or cleaned."]


@pytest.mark.parametrize("common_name, count", [(None, 100), ("lab.example", 99)])
def test_certificate_name_boundary_is_inclusive(engine, certificate_factory, common_name, count):
    from cryptography import x509

    certificate = certificate_factory(
        common_name, [x509.DNSName(f"h{i}.example") for i in range(count)]
    )
    result, _ = certificate_scan(engine, certificate)
    assert len(result.hosts[0].hostnames) == 100
    assert result.warnings == []


def test_certificate_hostnames_are_deduplicated_across_ports(engine, certificate_factory):
    from cryptography import x509

    certificate = certificate_factory(
        "same.example",
        [
            x509.DNSName("same.example"),
            *(x509.DNSName(f"h{i}.example") for i in range(98)),
        ],
    )
    result, _ = certificate_scan(engine, certificate, ports=(443, 8443))
    names = [name.name for name in result.hosts[0].hostnames]
    assert len(names) == len(set(names)) == 99
    assert result.warnings == []


def test_certificate_extraction_does_not_swallow_cancellation(engine, monkeypatch):
    def cancelled(certificate):
        raise asyncio.CancelledError

    monkeypatch.setattr(engine, "_certificate_names", cancelled)
    with pytest.raises(asyncio.CancelledError):
        certificate_scan(engine, b"unused")
