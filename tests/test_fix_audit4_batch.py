"""Serial writes and external tools are simulated. No hardware is used."""

from __future__ import annotations

import pytest


def _converter_tools():
    import src.core.crack_pipeline as cp
    return cp, {cp.CONVERTER: cp.ToolStatus(cp.CONVERTER, path="/x/hcxpcapngtool")}


def test_convert_capture_raises_on_converter_failure(monkeypatch, tmp_path):
    cp, tools = _converter_tools()
    cap = tmp_path / "cap.pcapng"
    cap.write_bytes(b"\x0a\x0d\x0d\x0a")        # any bytes; validate_capture checks name+existence
    out = tmp_path / "out.hc22000"
    monkeypatch.setattr(
        cp, "_run_tool",
        lambda argv, timeout, on_proc=None: cp.tool_process.CaptureResult(
            1, "", "fatal: could not read pcapng magic", True))
    lines: list[str] = []
    with pytest.raises(RuntimeError) as ei:
        cp.convert_capture(str(cap), str(out), lines.append, tools=tools)
    msg = str(ei.value)
    assert "exit 1" in msg
    assert "could not read pcapng magic" in msg
    assert any(ln.startswith("[hcx:err]") for ln in lines), "converter stderr must be streamed"


def test_convert_capture_zero_exit_empty_output_stays_honest_negative(monkeypatch, tmp_path):
    # An empty output is valid when the converter succeeds but finds no hashes.
    cp, tools = _converter_tools()
    cap = tmp_path / "cap.pcapng"
    cap.write_bytes(b"\x0a\x0d\x0d\x0a")
    out = tmp_path / "out.hc22000"
    out.write_text("", encoding="utf-8")          # UI pre-creates an empty temp path
    monkeypatch.setattr(cp, "_run_tool", lambda argv, timeout, on_proc=None:
                        cp.tool_process.CaptureResult(0, "", "", True))
    lines: list[str] = []
    n = cp.convert_capture(str(cap), str(out), lines.append, tools=tools)
    assert n == 0
    assert any("nothing to crack" in ln for ln in lines)


def test_native_crack_stops_on_out_of_range_wordlist(tmp_path):
    import src.core.native_crack as nc

    hs = nc.Handshake(kind="pmkid", essid="e", ap_mac=b"\x00" * 6, sta_mac=b"\x11" * 6,
                      pmkid=b"\x22" * 16)
    wl = tmp_path / "w.txt"
    # Rejected lines never advance tried. Stop must still work when every line is rejected.
    wl.write_text("\n".join("ab" for _ in range(50)) + "\n", encoding="utf-8")
    calls = {"n": 0}

    def stop() -> bool:
        calls["n"] += 1
        return True

    res = nc.crack([hs], str(wl), should_stop=stop, progress_every=10)
    assert res.detail == "stopped", "Stop must fire on lines SCANNED, not only on candidates TRIED"
    assert res.tried == 0, "no in-range candidate was tried; the honest count stays 0"
    assert calls["n"] >= 1, "should_stop() must actually be consulted"


def _router():
    from src.core.cross_comm import AutoRouter, EventBus
    return AutoRouter(EventBus(), lambda port, cmd: None)


def test_tuple_cooldown_keys_disambiguate_colon_targets():
    from src.core.cross_comm import RoutingRule

    r = _router()
    r.add_rule(RoutingRule(name="wifi", cooldown=60))
    r.add_rule(RoutingRule(name="wifi:ap", cooldown=60))  # names are free-form / may hold colons
    # Both names and BSSIDs can contain colons. A joined key could clear a sibling's cooldown.
    r._cooldowns[("wifi", "ap:aa:bb")] = 100.0
    r._cooldowns[("wifi:ap", "aa:bb")] = 200.0
    assert r.remove_rule("wifi") is True
    assert ("wifi", "ap:aa:bb") not in r._cooldowns, "the removed rule's own stamp must be dropped"
    assert ("wifi:ap", "aa:bb") in r._cooldowns, "a sibling rule's live cooldown must NOT be wiped"


def _capture_socket_handlers(monkeypatch) -> dict:
    from src.ui.web import app as webapp

    captured: dict = {}
    orig_on = webapp.SocketIO.on

    def patched_on(self, message, namespace=None):
        deco = orig_on(self, message, namespace=namespace)

        def capturing(handler):
            captured[message] = handler
            return deco(handler)

        return capturing

    monkeypatch.setattr(webapp.SocketIO, "on", patched_on)
    return captured


class _SpyConn:
    """Record writes so even a bare newline from an empty command is visible."""

    is_connected = True

    def __init__(self) -> None:
        self.writes: list[str] = []

    def write(self, data: str) -> None:
        self.writes.append(data)


def _web_env(monkeypatch, tmp_path):
    # Isolate failed logins so a persistent lockout cannot affect later web tests.
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


def test_send_command_rejects_empty_command(monkeypatch, tmp_path):
    pytest.importorskip("flask")
    from flask import session

    from src.core.cross_comm import EventBus, TargetPool
    from src.core.device_manager import DeviceManager
    from src.core.flash_engine import FlashEngine
    from src.models.device import Device
    from src.ui.web import app as webapp

    _web_env(monkeypatch, tmp_path)
    emitted: list[dict] = []
    captured = _capture_socket_handlers(monkeypatch)
    monkeypatch.setattr(webapp, "emit",
                        lambda _evt, payload=None, **k: emitted.append(payload or {}))

    dm = DeviceManager()
    dm.add_device(Device(port="COM3", name="Marauder", firmware="marauder", connected=True))
    spy = _SpyConn()
    dm._connections["COM3"] = spy

    app, _sio = webapp.create_app(dm, FlashEngine(), EventBus(), TargetPool())
    handler = captured["send_command"]

    with app.test_request_context(environ_base={"REMOTE_ADDR": "127.0.0.1"}):
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        handler({"port": "COM3", "command": ""})
        assert spy.writes == [], "an empty command must NOT reach conn.write() (no bare newline)"
        assert any("[Empty command ignored]" in (p.get("line", "")) for p in emitted)

        handler({"port": "COM3", "command": "scan"})
        assert spy.writes == ["scan"], "a non-empty command must still be written"
