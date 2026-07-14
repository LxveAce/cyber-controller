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


def _client_trusting_localhost(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    # ISOLATE the persistent gate config to a throwaway file — this test drives FAILED logins, and
    # the web path calls physical_key.record_failed_attempt(), which would otherwise write a real
    # lockout into ~/.cyber-controller/access_gate.json (the machine's actual access gate) and lock
    # the owner out + poison every later web-login test. Never let a test touch the real gate.
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    # Take the persistent (global) lockout out of the decision so ONLY the per-IP RateLimiter runs —
    # otherwise the shared brute-force counter trips first and masks the per-client separation.
    monkeypatch.setattr(app_mod.physical_key, "lockout_status",
                        lambda: {"locked": False, "remaining_secs": 0, "failed_attempts": 0})
    dm, fe = DeviceManager(), FlashEngine()
    bus = EventBus()
    pool = TargetPool(bus)
    # Trust the test client's loopback peer as the proxy.
    app, _sio = app_mod.create_app(dm, fe, bus, pool, trusted_proxies=["127.0.0.1"])
    app.config.update(TESTING=True)
    return app.test_client()


def test_ratelimit_is_per_real_client_behind_trusted_proxy(monkeypatch, tmp_path):
    client = _client_trusting_localhost(monkeypatch, tmp_path)
    hdr_a = {**_basic("admin", "wrong"), "X-Forwarded-For": "198.51.100.10"}
    hdr_b = {**_basic("admin", "wrong"), "X-Forwarded-For": "198.51.100.99"}

    for _ in range(8):
        assert client.get("/", headers=hdr_a).status_code == 401
    assert client.get("/", headers=hdr_a).status_code == 429

    # A different client behind the same proxy still has its own budget.
    assert client.get("/", headers=hdr_b).status_code == 401
