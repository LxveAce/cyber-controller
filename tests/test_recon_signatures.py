import pytest


@pytest.mark.parametrize(
    ("port", "greeting", "http", "expected"),
    [
        (22, b"SSH-2.0-OpenSSH_9.6p1 Ubuntu-3\r\n", None, ("ssh", "OpenSSH", "9.6p1")),
        (22, b"SSH-2.0-dropbear_2024.86\r\n", None, ("ssh", "dropbear", "2024.86")),
        (21, b"220 (vsFTPd 3.0.5)\r\n", None, ("ftp", "vsFTPd", "3.0.5")),
        (21, b"220 FTP service ready\r\n", None, ("ftp", "", "")),
        (25, b"220 mail.lab ESMTP Postfix\r\n", None, ("smtp", "Postfix", "")),
        (110, b"+OK Dovecot ready.\r\n", None, ("pop3", "Dovecot", "")),
        (143, b"* OK [CAPABILITY IMAP4rev1] Dovecot ready.\r\n", None, ("imap", "Dovecot", "")),
        (80, b"", b"HTTP/1.0 200 OK\r\nServer: nginx/1.26.2\r\n\r\n", ("http", "nginx", "1.26.2")),
        (
            8000,
            b"HTTP/1.1 404 Missing\r\nserver: Apache/2.4.62 (Unix)\r\n\r\n",
            None,
            ("http", "Apache", "2.4.62"),
        ),
        (8080, b"", b"HTTP/1.0 200 OK\r\n\r\n", ("http", "", "")),
        (23, b"\xff\xfb\x01\xff\xfd\x03", None, ("telnet", "", "")),
        (5900, b"RFB 003.008\n", None, ("vnc", "", "003.008")),
        (3306, b"\x24\x00\x00\x00\x0a8.0.36\x00rest", None, ("mysql", "", "8.0.36")),
        (
            3306,
            b"\x24\x00\x00\x00\x0a5.5.5-10.11.6-MariaDB\x00rest",
            None,
            ("mysql", "MariaDB", "10.11.6"),
        ),
        (6379, b"-DENIED Redis is running in protected mode.\r\n", None, ("redis", "Redis", "")),
        (6379, b"-NOAUTH Authentication required.\r\n", None, ("redis", "", "")),
        (12345, b"this banner says nothing useful", None, None),
        (21, b"220 hello\r\n", None, None),
    ],
)
def test_service_signatures(port, greeting, http, expected):
    from src.core.recon.signatures import identify

    service = identify(port, greeting, http, None)
    if expected is None:
        assert service is None
    else:
        assert (service.name, service.product, service.version) == expected
        assert service.method == "probed"


def test_tls_alone_and_tls_http():
    from src.core.recon.signatures import TlsInfo, identify

    tls = TlsInfo(common_name="lab.example", dns_names=("lab.example",))
    service = identify(443, b"", None, tls)
    assert service.name == "ssl"
    assert service.tunnel == "ssl"
    assert service.product == ""
    http = identify(443, b"", b"HTTP/1.1 200 OK\r\nServer: Caddy\r\n\r\n", tls)
    assert (http.name, http.product, http.tunnel) == ("http", "Caddy", "ssl")


@pytest.mark.parametrize("greeting", [b"SSH-2.0-\r\n", b"SSH-2.0-"])
def test_incomplete_ssh_banner_does_not_invent_software(greeting):
    from src.core.recon.signatures import identify

    service = identify(22, greeting, None, None)
    assert (service.name, service.product, service.version) == ("ssh", "", "")


def test_empty_server_header_does_not_consume_the_next_header():
    from src.core.recon.signatures import identify

    service = identify(80, b"", b"HTTP/1.0 200 OK\r\nServer: \r\nX-Test: value\r\n\r\n", None)
    assert (service.name, service.product, service.version) == ("http", "", "")


@pytest.mark.parametrize("header", [b"", b"Server: actual/1.0\r\n"])
def test_server_product_comes_only_from_headers(header):
    from src.core.recon.signatures import identify

    response = b"HTTP/1.0 200 OK\r\n" + header + b"\r\nServer: body-only/9.9\r\n"
    service = identify(80, b"", response, None)
    assert (service.product, service.version) == (("actual", "1.0") if header else ("", ""))
