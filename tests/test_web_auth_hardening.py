"""Web-remote auth hardening (deep review round 2):

- #7 a request with NO credentials must not count toward the web login's lockout (else an
  unauthenticated cross-site GET, or the browser's normal pre-auth 401 handshake, can lock the
  sign-in).
- #5 the network surface must never trigger the physical duress wipe (allow_wipe=False).
- #6 a wildcard (0.0.0.0) bind must add the machine's real LAN origin, or LAN Socket.IO handshakes are rejected.

Isolated via CC_GATE_CONFIG (temp file).
"""

from __future__ import annotations

import base64
import socket

import pytest

pk = pytest.importorskip("src.security.physical_key")
from src.core.cross_comm import EventBus, TargetPool  # noqa: E402
from src.core.device_manager import DeviceManager  # noqa: E402
from src.core.flash_engine import FlashEngine  # noqa: E402
from src.security import web_lockout  # noqa: E402
from src.ui.web import app as webapp  # noqa: E402


def _make_client(monkeypatch):
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    app, _sio = webapp.create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(EventBus()))
    app.config.update(TESTING=True)
    return app.test_client()


def _basic(user, pw):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}


def test_no_credentials_does_not_increment_lockout(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    client = _make_client(monkeypatch)
    for _ in range(4):
        assert client.get("/").status_code == 401  # no Authorization header
    assert web_lockout.status()["failed_attempts"] == 0, "a no-credential request must not count"


def test_presented_wrong_credentials_still_counts(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    client = _make_client(monkeypatch)
    assert client.get("/", headers=_basic("admin", "wrong")).status_code == 401
    assert web_lockout.status()["failed_attempts"] == 1, "a wrong password was not counted"
    assert pk.lockout_status()["failed_attempts"] == 0, "and it is no failure at the access gate"


def test_allow_wipe_false_never_triggers_duress_wipe(tmp_path, monkeypatch):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    calls = {"n": 0}
    monkeypatch.setattr(pk, "trigger_duress_wipe", lambda: (calls.__setitem__("n", calls["n"] + 1), True)[1])
    pk.set_wipe_on_failures(3)
    for _ in range(5):
        st = pk.record_failed_attempt(allow_wipe=False)
        assert st["wipe_triggered"] is False
    assert calls["n"] == 0, "the web path (allow_wipe=False) must never fire the duress wipe"
    # sanity: the LOCAL path (allow_wipe=True) fires on ITS OWN counter reaching the threshold — the 5 web
    # failures above did not pre-load it, so it takes a full 3 local failures to trip.
    assert pk.record_failed_attempt(allow_wipe=True)["wipe_triggered"] is False  # wipe counter -> 1
    assert pk.record_failed_attempt(allow_wipe=True)["wipe_triggered"] is False  # wipe counter -> 2
    assert pk.record_failed_attempt(allow_wipe=True)["wipe_triggered"] is True   # wipe counter -> 3
    assert calls["n"] == 1


def test_web_failures_do_not_preload_the_local_wipe(tmp_path, monkeypatch):
    # allow_wipe=False must not just skip firing — it must not ADVANCE the wipe-arming counter either,
    # or a network actor could pre-load it so the owner's next local slip trips the wipe early.
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "access_gate.json"))
    calls = {"n": 0}
    monkeypatch.setattr(pk, "trigger_duress_wipe", lambda: (calls.__setitem__("n", calls["n"] + 1), True)[1])
    pk.set_wipe_on_failures(3)
    for _ in range(5):  # 5 web failures — the wipe counter must stay at 0
        pk.record_failed_attempt(allow_wipe=False)
    assert calls["n"] == 0
    assert pk.record_failed_attempt(allow_wipe=True)["wipe_triggered"] is False  # local #1 -> counter 1
    pk.record_failed_attempt(allow_wipe=True)                                    # local #2 -> counter 2
    assert calls["n"] == 0, "web failures must not have pre-loaded the wipe counter"
    assert pk.record_failed_attempt(allow_wipe=True)["wipe_triggered"] is True   # local #3 -> threshold
    assert calls["n"] == 1


def test_wildcard_bind_adds_enumerated_lan_origin(monkeypatch):
    monkeypatch.setattr(socket, "gethostname", lambda: "testhost")
    monkeypatch.setattr(socket, "gethostbyname_ex", lambda n: ("testhost", [], ["192.168.1.50"]))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
    origins = webapp._compute_allowed_origins("0.0.0.0", 8443)
    assert "http://192.168.1.50:8443" in origins
    assert "https://192.168.1.50:8443" in origins
    assert "http://127.0.0.1:8443" in origins  # localhost still present


@pytest.mark.parametrize("host", ["::1", "::"])
def test_an_ipv6_bind_accepts_the_ipv6_loopback_origin(monkeypatch, host):
    # A browser that reaches the app as http://[::1]:<port> sends that as its Origin. Without
    # it in the list the sign-in works and every live update is refused.
    monkeypatch.setattr(socket, "gethostname", lambda: "testhost")
    monkeypatch.setattr(socket, "gethostbyname_ex", lambda n: ("testhost", [], []))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
    origins = webapp._compute_allowed_origins(host, 5000)
    assert "http://[::1]:5000" in origins and "https://[::1]:5000" in origins
    assert "http://127.0.0.1:5000" in origins


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0", "localhost"])
def test_an_ipv4_bind_does_not_list_an_origin_nothing_listens_on(monkeypatch, host):
    monkeypatch.setattr(socket, "gethostname", lambda: "testhost")
    monkeypatch.setattr(socket, "gethostbyname_ex", lambda n: ("testhost", [], []))
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [])
    assert not any("[::1]" in origin for origin in webapp._compute_allowed_origins(host, 5000))
