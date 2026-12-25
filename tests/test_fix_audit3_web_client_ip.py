"""Sharing a proxy address would merge clients' rate limits and audit identities. Only a
trusted peer can supply forwarding information.
"""
from __future__ import annotations

import base64

import pytest

app_mod = pytest.importorskip("src.ui.web.app")
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from tests.held_clock import HeldClock  # noqa: E402

_resolve = app_mod._resolve_client_ip


def test_no_trusted_proxies_returns_remote_addr_ignoring_xff():
    assert _resolve("203.0.113.7", "1.2.3.4", frozenset()) == "203.0.113.7"


def test_untrusted_peer_ignores_xff():
    assert _resolve("203.0.113.7", "9.9.9.9", frozenset({"127.0.0.1"})) == "203.0.113.7"


def test_trusted_proxy_recovers_real_client():
    assert _resolve("127.0.0.1", "203.0.113.7", frozenset({"127.0.0.1"})) == "203.0.113.7"


def test_trusted_proxy_takes_rightmost_nontrusted_hop_defeating_client_spoof():
    """Read from the right because clients can forge earlier entries."""
    xff = "5.5.5.5, 203.0.113.7"
    assert _resolve("127.0.0.1", xff, frozenset({"127.0.0.1"})) == "203.0.113.7"


def test_chain_of_trusted_proxies_skips_all_trusted_hops():
    xff = "203.0.113.7, 10.0.0.2"  # client, then inner trusted proxy 10.0.0.2
    trusted = frozenset({"127.0.0.1", "10.0.0.2"})
    assert _resolve("127.0.0.1", xff, trusted) == "203.0.113.7"


def test_trusted_proxy_empty_xff_falls_back_to_proxy():
    assert _resolve("127.0.0.1", "", frozenset({"127.0.0.1"})) == "127.0.0.1"


def test_trusted_proxy_all_hops_trusted_falls_back_to_proxy():
    assert _resolve("127.0.0.1", "10.0.0.2", frozenset({"127.0.0.1", "10.0.0.2"})) == "127.0.0.1"


def test_none_remote_addr_is_unknown():
    assert _resolve(None, "", frozenset()) == "unknown"


def _basic(user: str, pw: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}


def _client_trusting_localhost(monkeypatch, tmp_path, clock):
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    # This test makes failed sign-ins, and the web login counts those in a file beside the
    # gate's settings. Point both at a throwaway folder, or the count would outlive this test
    # and lock the sign-in of every web test after it.
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    # Take that count out of the decision, so that only the limiter per address is at work.
    open_count = {"locked": False, "remaining_secs": 0, "failed_attempts": 0, "shared": False}
    monkeypatch.setattr(app_mod.web_lockout, "status", lambda _address: open_count)
    monkeypatch.setattr(app_mod.web_lockout, "take_attempt", lambda _address: open_count)
    monkeypatch.setattr(app_mod.web_lockout, "record_success", lambda _address: None)
    dm, fe = DeviceManager(), FlashEngine()
    bus = EventBus()
    pool = TargetPool(bus)
    # Trust the test client's loopback peer as the proxy.
    app, _sio = app_mod.create_app(dm, fe, bus, pool, trusted_proxies=["127.0.0.1"], clock=clock)
    app.config.update(TESTING=True)
    return app.test_client()


def test_ratelimit_is_per_real_client_behind_trusted_proxy(monkeypatch, tmp_path):
    clock = HeldClock()
    client = _client_trusting_localhost(monkeypatch, tmp_path, clock)
    hdr_a = {**_basic("admin", "wrong"), "X-Forwarded-For": "198.51.100.10"}
    hdr_b = {**_basic("admin", "wrong"), "X-Forwarded-For": "198.51.100.99"}

    for _ in range(8):
        assert client.get("/", headers=hdr_a).status_code == 401
    assert client.get("/", headers=hdr_a).status_code == 429

    # A different client behind the same proxy still has its own budget.
    assert client.get("/", headers=hdr_b).status_code == 401

    # The budget is per minute: a second short of it A is still refused, and a minute on A may
    # try again.
    clock.now += 59
    assert client.get("/", headers=hdr_a).status_code == 429
    clock.now += 1
    assert client.get("/", headers=hdr_a).status_code == 401
