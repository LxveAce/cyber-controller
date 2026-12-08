"""A fixed seed selects requests from hand-written tables of hosts and peers. Expected results are
independent of the app's parser. A trusted proxy or any forwarding header, even an empty one,
rules out a local request. A missing Host must also fail because Werkzeug substitutes the
server's loopback address.
"""
from __future__ import annotations

import random

import pytest

pytest.importorskip("flask")

from flask import Flask, request  # noqa: E402
from werkzeug.test import EnvironBuilder  # noqa: E402

from src.ui.web import gate_api  # noqa: E402

SEED = 1561208

#: Every Host here names this computer's loopback, with or without a port.
THIS_COMPUTER = (
    "localhost", "LOCALHOST", "LocalHost:5000", "127.0.0.1", "127.0.0.2:443",
    "127.255.255.254", "[::1]", "[0:0:0:0:0:0:0:1]:5000", "[::ffff:127.0.0.1]:5000",
)
#: No Host here is taken for this computer: another name, an address that is not loopback, a
#: short or odd way of writing one, a name with something around it, and no Host at all.
NOT_THIS_COMPUTER = (
    None, "", " ", "   ", "localhost,localhost", "localhost, localhost",
    "localhost.", "localhost.:5000", "localhost.example.net", "my-localhost",
    "xlocalhost", "localhostx", "127.0.0.1.example.net", "127.1", "127.0.1",
    "0177.0.0.1", "0x7f.0.0.1", "2130706433", "127.000.000.001",
    "192.168.1.20", "192.168.1.20:5000", "example.net", "computer-alias",
    "0.0.0.0", "8.8.8.8", "[fe80::1]", "[::ffff:192.168.1.20]",
    "  localhost", "localhost  ", "localhost\t", "local\thost",
    "local\rhost", "local\nhost", "localhost\x00", "[::1", "[1:2:3]:5000",
    "::1", "::1:5000", "]localhost[", "[::1%lo]", "localhost:notaport", ":5000",
    "user@localhost", "user:pw@localhost:5000", "localhost@evil.example",
    "evil.example@localhost", "localhost,192.168.1.20", "192.168.1.20,localhost",
    "localhost 192.168.1.20", "localhost;evil.example", "localhost#evil.example",
    "evil.example#@localhost", "localhost?evil.example", "localhost/evil.example",
    "localhost\\evil.example", "localhost%2eexample.net", "localhost%00",
    "%6cocalhost", "l" * 300, "lоcalhost", "localhost。",
    "localhost．", "１２７.0.0.1", "127。0。0。1",
    "lo\xadcalhost", "localhost​", "​localhost", "[::1]​",
    "[::１]", "127.0.0.1.", "localhost:-1",
)
#: Each peer, and whether it is this computer's loopback.
PEERS = (("127.0.0.1", True), ("::1", True), ("::ffff:127.0.0.1", True),
         ("192.168.1.50", False), ("198.51.100.9", False), (None, False))
FORWARDED = ("X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "Forwarded")


def judged(host_is_here: bool, peer_is_here: bool, proxy: bool, forwarded: tuple) -> bool:
    return host_is_here and peer_is_here and not proxy and not forwarded


def requests():
    """Each request: its Host (None for none), its peer, whether a proxy is trusted, the
    forwarded headers it carries, and what the judge says."""
    rng = random.Random(SEED)
    hosts = [(host, True) for host in THIS_COMPUTER] + [(h, False) for h in NOT_THIS_COMPUTER]
    for host, here in hosts:
        peer, peer_here = rng.choice(PEERS)
        yield host, peer, False, (), judged(here, peer_here, False, ())
        yield host, "127.0.0.1", False, (), judged(here, True, False, ())
        yield host, "127.0.0.1", True, (), False
        for name in FORWARDED:
            yield host, "127.0.0.1", False, ((name, ""),), False
            yield host, "127.0.0.1", False, ((name.swapcase(), "198.51.100.9"),), False
    for _ in range(200):
        host, here = rng.choice(hosts)
        peer, peer_here = rng.choice(PEERS)
        names = rng.sample(FORWARDED, rng.randrange(0, 5))
        forwarded = tuple((name, rng.choice(("", "198.51.100.9"))) for name in names)
        proxy = bool(rng.getrandbits(1))
        yield host, peer, proxy, forwarded, judged(here, peer_here, proxy, forwarded)


@pytest.mark.parametrize("host, peer, proxy, forwarded, expected", list(requests()))
def test_made_here_agrees_with_the_judge(host, peer, proxy, forwarded, expected):
    environ = EnvironBuilder(path="/").get_environ()
    environ.update(SERVER_NAME="127.0.0.1", SERVER_PORT="5000", REMOTE_ADDR=peer)
    if host is None:
        del environ["HTTP_HOST"]
    else:
        environ["HTTP_HOST"] = host
    for name, value in forwarded:
        environ["HTTP_" + name.upper().replace("-", "_")] = value
    with Flask(__name__).request_context(environ):
        assert gate_api.made_here(proxy) is expected, (repr(host), repr(request.host))


@pytest.mark.parametrize("headers", (
    [("X-Forwarded-For", ""), ("x-forwarded-for", "")],
    [("Forwarded", ""), ("FORWARDED", "for=198.51.100.9")],
    [("X-Real-IP", ""), ("X-Forwarded-Host", "")],
))
def test_forwarded_headers_sent_twice_or_together_are_not_made_here(headers):
    environ = EnvironBuilder(path="/", headers=[("Host", "localhost"), *headers]).get_environ()
    environ["REMOTE_ADDR"] = "127.0.0.1"
    with Flask(__name__).request_context(environ):
        assert not gate_api.made_here(False)
