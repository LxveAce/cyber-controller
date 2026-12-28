"""The Rayhunter network installer tests use fakes for the Orbic and the network. Keep the password
out of logs.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from src.core import tool_process
from src.core.backends import adb_backend as a


def test_find_installer(tmp_path):
    assert a.find_installer(str(tmp_path)) is None
    sub = tmp_path / "rayhunter-vX-windows-x86_64"
    sub.mkdir()
    exe = sub / "installer.exe"
    exe.write_bytes(b"x")
    found = a.find_installer(str(tmp_path))
    assert found and found.endswith("installer.exe")


def a_mark_for_an_install():
    """A mark for an install of a test, whose work runs for as long as the test does."""
    return tool_process._write_mark("an install of the test", lambda: True)


def test_install_orbic_network_argv_and_password_masked(monkeypatch):
    monkeypatch.setattr(a, "find_installer", lambda *args, **kw: "C:/tools/installer.exe")
    captured = {}

    def fake_runner(argv, on_line):
        captured["argv"] = argv
        on_line("$ " + a._redacted_cmdline(argv))  # exercise the redaction the default runner uses
        return 0

    lines = []
    rc = a.install_orbic_network("s3cr3t-pw", lines.append, mark=a_mark_for_an_install(),
                                 admin_ip="192.168.1.1",
                                 runner=fake_runner).code
    assert rc == 0
    argv = captured["argv"]
    assert argv[1] == "orbic"
    assert "--admin-password" in argv and "s3cr3t-pw" in argv
    assert all("s3cr3t-pw" not in ln for ln in lines)                  # but NEVER echoed to the log


def test_install_orbic_network_no_installer_fails(monkeypatch):
    monkeypatch.setattr(a, "find_installer", lambda *args, **kw: None)
    lines = []
    rc = a.install_orbic_network("pw", lines.append, mark=a_mark_for_an_install(),
                                 allow_provision=False).code
    assert rc == 1
    assert any("not available" in ln for ln in lines)


def test_install_orbic_network_nonzero_exit_is_failure(monkeypatch):
    monkeypatch.setattr(a, "find_installer", lambda *args, **kw: "installer.exe")
    lines = []
    rc = a.install_orbic_network("pw", lines.append, mark=a_mark_for_an_install(),
                                 runner=lambda argv, on_line: 2).code
    assert rc == 2
    assert any("ended with an error (exit 2)" in ln for ln in lines)


class _Raw:
    def __init__(self, data):
        self._data = data

    def read(self, n, decode_content=True):
        return self._data[:n]


class _Resp:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.raw = _Raw(json.dumps(payload).encode("utf-8") if payload is not None else b"")

    def close(self):
        pass


def test_orbic_status_running(monkeypatch):
    payload = {"runtime_metadata": {"rayhunter_version": "0.12.0"}, "battery_status": {"level": 100}}
    monkeypatch.setattr(a.requests, "get", lambda *args, **kw: _Resp(200, payload))
    st = a.orbic_status("192.168.1.1")
    assert st["reachable"] and st["running"]
    assert st["version"] == "0.12.0"
    assert st["url"] == "http://192.168.1.1:8080"


def test_orbic_status_unreachable_is_not_an_error(monkeypatch):
    def boom(*args, **kw):
        raise OSError("no route")
    monkeypatch.setattr(a.requests, "get", boom)
    st = a.orbic_status("192.168.1.1")
    assert st["reachable"] is False and st["running"] is False
    assert st["version"] is None


def test_installer_tools_dir_honors_env(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_TOOLS_DIR", str(tmp_path))
    assert a.installer_tools_dir() == os.path.join(str(tmp_path), "rayhunter")


def test_subnet_conflict_shape_non_windows(monkeypatch):
    monkeypatch.setattr(a.os, "name", "posix")
    out = a.orbic_subnet_conflict()
    assert out == {"conflict": False, "orbic_iface": None, "other_ifaces": []}


def test_an_unchecked_network_is_not_reported_as_clear(monkeypatch):
    monkeypatch.setattr(a.os, "name", "posix")
    assert a.orbic_networks() is None
    monkeypatch.setattr(a.os, "name", "nt")
    monkeypatch.setattr(a.subprocess, "run", lambda *args, **kw: SimpleNamespace(stdout=""))
    assert a.orbic_networks() is None
    monkeypatch.setattr(a.subprocess, "run",
                        lambda *args, **kw: SimpleNamespace(stdout="127.0.0.1|\n"))
    clear = {"conflict": False, "orbic_iface": None, "other_ifaces": []}
    assert a.orbic_networks() == clear

    def failed(*args, **kw):
        raise OSError("no PowerShell")

    monkeypatch.setattr(a.subprocess, "run", failed)
    assert a.orbic_networks() is None
    assert a.orbic_subnet_conflict() == clear


HERE, THERE = "192.168.1.50", "192.168.1.1"


def adapter(address, netmask="255.255.255.0"):
    return [SimpleNamespace(family=a.socket.AF_INET, address=address, netmask=netmask)]


def test_the_device_is_named_by_its_route_and_hardware_address(monkeypatch):
    asked = []

    def mac(*ask):
        asked.append(ask)
        return "02:00:00:00:00:01"

    def found(adapters, source=HERE, mac=mac):
        return a.orbic_device(THERE, source_of=lambda ip: source, adapters=lambda: adapters, mac_of=mac)

    def silent(*ask):
        raise a.subprocess.TimeoutExpired("ip", 5)

    alone = {"Wi-Fi": adapter(HERE), "Ethernet": adapter("10.0.0.2")}
    both = {"Wi-Fi": adapter(HERE), "Ethernet": adapter("192.168.1.60")}
    assert found(alone) == a.OrbicDevice("Wi-Fi", HERE, "02:00:00:00:00:01")
    assert found(both, "192.168.1.60").adapter == "Ethernet"
    assert asked == [(THERE, HERE, "Wi-Fi"), (THERE, "192.168.1.60", "Ethernet")]
    # Through a gateway, through a tunnel, to this computer itself, and with no answer.
    assert found(alone, "10.0.0.2") is None
    assert found({"VPN": adapter(HERE, "255.255.255.255")}) is None
    assert found({"Wi-Fi": adapter(THERE)}, THERE) is None
    assert found(alone, mac=lambda *ask: None) is None and found(alone, mac=silent) is None
    assert len(asked) == 2

    def no_route(ip):
        raise OSError("no route")

    assert a.orbic_device(THERE, source_of=no_route, adapters=dict, mac_of=mac) is None


class Iphlpapi:
    """Windows' two calls, answering in the structures they are handed."""

    def __init__(self, *, direct=True, code=0, mac=b"\x02\0\0\0\0\x01", state=5):
        self.direct, self.code, self.mac, self.state, self.asked = direct, code, mac, state, []

    def GetBestRoute(self, to, source, route):
        self.asked.append((to.value.to_bytes(4, "little"), source.value.to_bytes(4, "little")))
        route._obj[4], route._obj[5] = 7, 3 if self.direct else 4
        return 0

    def ResolveIpNetEntry2(self, row, source):
        found = row._obj
        self.asked.append((found.interface, bytes(found.address)[:8], bytes(source._obj)[:8]))
        found.physical[:len(self.mac)] = self.mac
        found.length, found.state = len(self.mac), self.state
        return self.code


def test_the_hardware_address_is_asked_of_the_network_on_the_route_in_use(monkeypatch):
    monkeypatch.setattr(a.os, "name", "nt")
    monkeypatch.setattr(a.platform, "system", lambda: "Windows")
    api = Iphlpapi()
    assert a.ctypes.sizeof(a._Neighbour) == 88
    assert a._hardware_address(THERE, HERE, "Wi-Fi", api) == "02:00:00:00:00:01"
    there, here = bytes([192, 168, 1, 1]), bytes([192, 168, 1, 50])
    assert api.asked == [(there, here), (7, b"\x02\0\0\0" + there, b"\x02\0\0\0" + here)]
    for other in (Iphlpapi(direct=False), Iphlpapi(code=67), Iphlpapi(mac=bytes(6)), Iphlpapi(mac=b"")):
        assert a._hardware_address(THERE, HERE, "Wi-Fi", other) is None
    # Unreachable, incomplete, probe, delay, stale and permanent.
    for state in (0, 1, 2, 3, 4, 6):
        assert a._hardware_address(THERE, HERE, "Wi-Fi", Iphlpapi(state=state)) is None


OLD_MAC, NEW_MAC = "02:00:00:00:00:01", "02:00:00:00:00:02"
DIRECT = "192.168.1.1 from 192.168.1.50 dev wlan0 uid 1000"


@pytest.mark.parametrize("answers,entries,route,mac", [
    # Every frame of the exchange went to the listed address, however old the entry is.
    ([True, True], [f"{OLD_MAC} STALE", f"{OLD_MAC} DELAY"], DIRECT, OLD_MAC),
    ([True, True], [f"{OLD_MAC} REACHABLE"] * 2, DIRECT, OLD_MAC),
    # The system can call a device that has gone reachable for some time.
    ([False], [f"{OLD_MAC} REACHABLE"], DIRECT, None),
    ([True, False], [f"{OLD_MAC} REACHABLE"], DIRECT, None),
    ([True, True], [f"{OLD_MAC} STALE", f"{NEW_MAC} REACHABLE"], DIRECT, None),
    ([True], [""], DIRECT, None),
    ([], [], "192.168.1.1 from 192.168.1.50 via 192.168.1.9 dev wlan0 uid 1000", None),
    ([], [], "192.168.1.1 from 192.168.1.50 dev tun0 uid 1000", None),
    ([], [], "", None),
])
def test_on_linux_the_device_must_answer_this_check(monkeypatch, answers, entries, route, mac):
    asked, answers, entries = [], list(answers), list(entries)

    def contact(address, timeout, source_address=None):
        asked.append((address, source_address))
        if not answers.pop(0):
            # A refusal can come from this computer's own firewall.
            raise ConnectionRefusedError
        return SimpleNamespace(close=lambda: None)

    def run(command, **how):
        if command[2] == "route":
            assert command == ["ip", "-4", "route", "get", THERE, "from", HERE]
            return SimpleNamespace(stdout=route + "\n    cache\n" if route else "")
        assert command == ["ip", "-4", "neigh", "show", "to", THERE, "dev", "wlan0"]
        entry = entries.pop(0)
        return SimpleNamespace(stdout=f"192.168.1.1 lladdr {entry}\n" if entry else "192.168.1.1 FAILED\n")

    monkeypatch.setattr(a.os, "name", "posix")
    monkeypatch.setattr(a.platform, "system", lambda: "Linux")
    monkeypatch.setattr(a.socket, "create_connection", contact)
    monkeypatch.setattr(a.subprocess, "run", run)
    found = a.orbic_device(THERE, source_of=lambda ip: HERE, adapters=lambda: {"wlan0": adapter(HERE)})
    assert found == (mac and a.OrbicDevice("wlan0", HERE, mac))
    assert answers == [] and set(asked) <= {((THERE, 80), (HERE, 0))}


def test_a_system_that_cannot_confirm_a_device_names_none(monkeypatch):
    monkeypatch.setattr(a.os, "name", "posix")
    monkeypatch.setattr(a.platform, "system", lambda: "Darwin")
    monkeypatch.setattr("src.core.recon.neighbours.read_neighbours",
                        lambda: {THERE: "02:00:00:00:00:01"})
    assert a._hardware_address(THERE, HERE, "en0") is None


@pytest.mark.parametrize("allow", [True, False])
def test_the_last_check_runs_after_the_download_and_can_prevent_the_start(monkeypatch, allow):
    happened = []
    monkeypatch.setattr(a, "find_installer", lambda *args, **kw: None)
    monkeypatch.setattr(a, "provision_installer",
                        lambda on_line: happened.append("download") or "installer.exe")

    def check():
        happened.append("check")
        if not allow:
            raise RuntimeError("changed")

    def install():
        return a.install_orbic_network(
            "a-password", lambda line: None, mark=a_mark_for_an_install(), before_start=check,
            runner=lambda command, on_line: happened.append("start") or 0)

    if allow:
        assert install() == (0, True)
    else:
        with pytest.raises(RuntimeError, match="changed"):
            install()
        assert a._INSTALL_HOLD.acquire(blocking=False)
        a._INSTALL_HOLD.release()
    assert happened == ["download", "check"] + (["start"] if allow else [])


def test_valid_ipv4_accepts_good_rejects_injection():
    for good in ("192.168.1.1", "10.0.0.255", "172.16.0.1", "127.0.0.1"):
        assert a._valid_ipv4(good), good
    for bad in ("192.168.1.1'; whoami", "192.168.1", "192.168.1.1.1", "256.0.0.1",
                "192.168.1.-1", "orbic.local", "", "192.168.1.x", "0x7f.0.0.1", "1.1.1.1 "):
        assert not a._valid_ipv4(bad), bad


def test_is_local_ipv4():
    for local in ("192.168.1.1", "10.1.2.3", "172.16.0.1", "172.31.255.255", "169.254.1.1", "127.0.0.1"):
        assert a._is_local_ipv4(local), local
    for public in ("8.8.8.8", "1.1.1.1", "172.32.0.1", "172.15.0.1",
                   "192.0.2.1", "198.51.100.1", "203.0.113.1", "240.0.0.1"):  # TEST-NET/reserved: NOT local
        assert not a._is_local_ipv4(public), public


def test_valid_ipv4_rejects_leading_zero_ambiguity():
    # Some resolvers interpret a leading zero as octal, which can change the address.
    assert not a._valid_ipv4("010.0.0.1")
    assert not a._valid_ipv4("192.168.001.1")
    assert not a._valid_ipv4("1.1.1.1 ")
    assert not a._valid_ipv4("::1")
    assert not a._is_local_ipv4("010.0.0.1")


def test_orbic_status_does_not_follow_redirects(monkeypatch):
    """A redirect could leave the validated local address. It proves nothing about service status.
    """
    seen = {}

    class _Resp:
        status_code = 302

        def close(self):
            seen["closed"] = True

    def fake_get(url, **kw):
        seen["allow_redirects"] = kw.get("allow_redirects")
        return _Resp()

    monkeypatch.setattr(a.requests, "get", fake_get)
    st = a.orbic_status("192.168.1.1")
    assert seen["allow_redirects"] is False
    assert st["reachable"] is True and st["running"] is False


def test_find_installer_prefers_active_pointer_over_stale_root(tmp_path):
    """A stale installer at the root must never shadow the promoted version."""
    import os as _os
    d = str(tmp_path / "rh")
    _os.makedirs(_os.path.join(d, "v9", "rayhunter-v9"))
    with open(_os.path.join(d, "installer.exe"), "w") as f:
        f.write("STALE-ROOT")
    with open(_os.path.join(d, "v9", "rayhunter-v9", "installer.exe"), "w") as f:
        f.write("FRESH-VERSIONED")
    with open(_os.path.join(d, "ACTIVE"), "w") as f:
        f.write("v9")
    found = a.find_installer(d)
    assert found is not None
    assert open(found).read() == "FRESH-VERSIONED"


def test_find_installer_rejects_traversal_pointer(tmp_path):
    """Reject pointers outside the tools folder without falling back to a stale installer."""
    import os as _os
    d = str(tmp_path / "rh")
    _os.makedirs(d)
    # a legacy root installer that a walk-fallback would wrongly pick
    with open(_os.path.join(d, "installer.exe"), "w") as f:
        f.write("STALE")
    with open(_os.path.join(d, "ACTIVE"), "w") as f:
        f.write("../outside")
    assert a.find_installer(d) is None


def test_find_installer_corrupt_pointer_returns_none(tmp_path):
    import os as _os
    d = str(tmp_path / "rh")
    _os.makedirs(d)
    with open(_os.path.join(d, "ACTIVE"), "wb") as f:
        f.write(b"\xff\xfe\x00")                   # invalid UTF-8 pointer
    assert a.find_installer(d) is None


def test_subnet_conflict_never_shells_a_malformed_ip(monkeypatch):
    """Reject malformed addresses before starting any process."""
    monkeypatch.setattr(a.os, "name", "nt")

    def boom(*args, **kw):
        raise AssertionError("subprocess.run must not be reached for a malformed admin_ip")

    monkeypatch.setattr(a.subprocess, "run", boom)
    out = a.orbic_subnet_conflict("192.168.1.1'; Remove-Item C:\\ -Recurse -Force")
    assert out == {"conflict": False, "orbic_iface": None, "other_ifaces": []}


def test_subnet_conflict_ps_command_is_constant(monkeypatch):
    """Filter the subnet in Python so even a valid address stays out of PowerShell source."""
    monkeypatch.setattr(a.os, "name", "nt")
    captured = {}

    class _R:
        stdout = "10.9.8.7|Remote NDIS based Internet Sharing Device\n10.9.8.7|Realtek USB GbE\n"

    def fake_run(argv, **kw):
        captured["cmd"] = argv[-1]
        return _R()

    monkeypatch.setattr(a.subprocess, "run", fake_run)
    out = a.orbic_subnet_conflict("10.9.8.7")
    assert "10.9.8.7" not in captured["cmd"]
    assert out["conflict"] is True
    assert "Remote NDIS" in (out["orbic_iface"] or "")


def test_orbic_status_refuses_non_local_or_malformed_without_request(monkeypatch):
    def boom(*args, **kw):
        raise AssertionError("requests.get must not run for a non-local / invalid admin_ip")

    monkeypatch.setattr(a.requests, "get", boom)
    for bad in ("8.8.8.8", "evil.example.com", "192.168.1.1'", "1.1.1.1"):
        st = a.orbic_status(bad)
        assert st["reachable"] is False
        assert st["url"] is None
        assert "error" in st


def test_provision_installer_requires_a_checksum(tmp_path, monkeypatch):
    """Without a sidecar or a configured pin the archive cannot be verified."""
    monkeypatch.delenv("CC_RAYHUNTER_SHA256", raising=False)
    monkeypatch.setattr(a, "_github_latest", lambda repo: ("v9", [
        {"name": "pkg-windows-x86_64.zip", "browser_download_url": "https://github.com/x/pkg-windows-x86_64.zip"}]))
    monkeypatch.setattr(a, "_pick_platform_asset", lambda assets: assets[0])
    import pytest
    monkeypatch.setattr(a, "_kept_archive", lambda *args, **kw: pytest.fail("it was fetched"))
    with pytest.raises(RuntimeError, match="refusing to extract"):
        a.provision_installer(lambda s: None, directory=str(tmp_path / "rh"))


def test_provision_installer_failure_keeps_existing(tmp_path, monkeypatch):
    """Failed extraction must leave the working installer intact."""
    import os as _os

    import pytest
    d = str(tmp_path / "rh")
    _os.makedirs(_os.path.join(d, "v1"))
    old = _os.path.join(d, "v1", "installer.exe")
    with open(old, "w") as f:
        f.write("OLD-INSTALLER")
    monkeypatch.setattr(a, "_github_latest", lambda repo: ("v2", [
        {"name": "pkg.zip", "browser_download_url": "https://github.com/x/pkg.zip"},
        {"name": "pkg.zip.sha256", "browser_download_url": "https://github.com/x/pkg.zip.sha256"}]))
    monkeypatch.setattr(a, "_pick_platform_asset", lambda assets: assets[0])
    z = tmp_path / "z.zip"
    z.write_text("zip")
    import contextlib
    monkeypatch.setattr(a, "_kept_archive", lambda *args, **kw: contextlib.nullcontext(str(z)))
    from tests.github_stand_in import GitHub
    monkeypatch.setattr(a, "_OPENER", GitHub({
        "https://github.com/x/pkg.zip.sha256": b"deadbeef" * 8 + b"  pkg.zip\n"}))

    def bad_extract(zip_path, dest, on_line):
        raise RuntimeError("corrupt archive")

    monkeypatch.setattr(a, "_extract_zip", bad_extract)
    with pytest.raises(RuntimeError, match="corrupt"):
        a.provision_installer(lambda s: None, directory=d)
    assert open(old).read() == "OLD-INSTALLER"
    assert not any(n.startswith(".stage") for n in _os.listdir(d))


def test_rayhunter_api_rejects_malformed_admin_ip(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.security.web_auth import new_csrf_token
    from src.ui.web.app import create_app

    app, _sio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                           host_shell_loopback=True)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = client.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = new_csrf_token()
        csrf = sess["csrf"]
    bad = "192.168.1.1'; whoami"
    assert client.get("/api/rayhunter?admin_ip=" + bad,
                      headers={"X-CSRF-Token": csrf}).status_code == 400
    assert client.post("/api/rayhunter/install",
                       json={"admin_password": "x", "admin_ip": bad},
                       headers={"X-CSRF-Token": csrf}).status_code == 400


# The localhost status check must bound the response and refuse redirects too.

class _StatusResp:
    def __init__(self, status_code, body=b"", headers=None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}
        self.read_total = 0
        self.closed = False
        resp = self

        class _Raw:
            def read(self, n, decode_content=True):
                chunk = resp._body[:n]
                resp.read_total += len(chunk)
                return chunk

        self.raw = _Raw()

    def close(self):
        self.closed = True


def test_check_status_does_not_follow_redirects(monkeypatch):
    seen = {}
    resp = _StatusResp(302, body=b"redirected")

    def fake_get(url, **kw):
        seen["allow_redirects"] = kw.get("allow_redirects")
        seen["stream"] = kw.get("stream")
        return resp

    monkeypatch.setattr(a.requests, "get", fake_get)
    out = a.check_status(lambda _l: None)
    assert seen["allow_redirects"] is False and seen["stream"] is True
    assert out["running"] is False and out["status_code"] == 302
    assert resp.closed is True


def test_check_status_rejects_oversize_by_content_length_without_reading_body(monkeypatch):
    huge = a._STATUS_MAX_BYTES + 10_000
    resp = _StatusResp(200, body=b"x" * huge, headers={"Content-Length": str(huge)})
    monkeypatch.setattr(a.requests, "get", lambda url, **kw: resp)
    out = a.check_status(lambda _l: None)
    assert out["response"] is None and out["error"] == "response too large"
    assert out["status_code"] == 200
    assert resp.read_total == 0
    assert resp.closed is True


def test_check_status_rejects_oversize_stream_bounded_read(monkeypatch):
    """Read one byte past the cap to detect overflow even when Content-Length is missing or wrong.
    """
    huge = a._STATUS_MAX_BYTES + 50_000
    resp = _StatusResp(200, body=b"y" * huge)   # no Content-Length header
    monkeypatch.setattr(a.requests, "get", lambda url, **kw: resp)
    out = a.check_status(lambda _l: None)
    assert out["response"] is None and out["error"] == "response too large"
    assert resp.read_total == a._STATUS_MAX_BYTES + 1
    assert resp.read_total < huge
    assert resp.closed is True


def test_check_status_closes_response_on_error(monkeypatch):
    """A read error still leaves an open response to close."""
    resp = _StatusResp(200, body=b"{}")

    def boom(n, decode_content=True):
        raise OSError("stream broke")

    resp.raw.read = boom
    monkeypatch.setattr(a.requests, "get", lambda url, **kw: resp)
    out = a.check_status(lambda _l: None)
    assert out["running"] is False and out["error"] == "stream broke"
    assert resp.closed is True


def test_check_status_parses_valid_json(monkeypatch):
    payload = {"recording": True, "version": "0.12.0"}
    resp = _StatusResp(200, body=json.dumps(payload).encode("utf-8"))
    monkeypatch.setattr(a.requests, "get", lambda url, **kw: resp)
    out = a.check_status(lambda _l: None)
    assert out["running"] is True and out["status_code"] == 200
    assert out["response"] == payload and out["error"] is None
    assert resp.closed is True


def test_check_status_non_json_falls_back_to_capped_text(monkeypatch):
    resp = _StatusResp(200, body=b"plain not-json body")
    monkeypatch.setattr(a.requests, "get", lambda url, **kw: resp)
    out = a.check_status(lambda _l: None)
    assert out["running"] is True
    assert out["response"] == "plain not-json body"   # text fallback, matching the [:500] slice policy
    assert resp.closed is True


def test_check_status_connection_error_is_not_running(monkeypatch):
    def boom(*args, **kw):
        raise a.requests.ConnectionError("refused")
    monkeypatch.setattr(a.requests, "get", boom)
    out = a.check_status(lambda _l: None)
    assert out["running"] is False and out["error"] == "connection refused"
