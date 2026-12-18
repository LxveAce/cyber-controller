"""Passive capture planning and failure cleanup."""

from types import SimpleNamespace

from src.core.hostradio import deepscan


def adapter(name, bands=("2.4",), **changes):
    return dict(interface=name, external=True, type="managed", driver="ath9k_htc",
                monitor=True, bands=list(bands), label=name, **changes)


def test_spare_allocation_keeps_every_band_managed():
    selected, reasons = deepscan._allocate(
        [adapter("wide", ("2.4", "5", "6")), adapter("low"),
         adapter("backup", ("2.4", "5", "6"))], "auto", 3, set(), False)
    assert [row["interface"] for row in selected] == ["low", "wide"]
    assert reasons["backup"] == "Needed to keep its bands scanned"


def test_route_adapter_is_never_selected():
    selected, reasons = deepscan._allocate(
        [adapter("route"), adapter("spare")], "auto", 3, {"route"}, False)
    assert [row["interface"] for row in selected] == ["spare"]
    assert "Connected" in reasons["route"]


def test_tshark_management_line_becomes_observation():
    raw = bytearray(8 + 24 + 12 + 2)
    raw[2:4] = (8).to_bytes(2, "little")
    raw[8:10] = bytes.fromhex("8000")
    line = "\t".join(("1700000000", "0x08", "FF:FF:FF:FF:FF:FF",
                      "10:22:33:44:55:66", "10:22:33:44:55:66", "2412", "-42",
                      "test", "1", raw.hex()))
    parsed = deepscan._parse_line(line, "wlan1")
    assert parsed is not None
    frame, stamp = parsed
    assert frame["subtype"] == 0x80
    row = deepscan._observation(frame, stamp)
    assert row.address == "10:22:33:44:55:66"
    assert row.channel == 1
    assert row.source.family == "deepscan"


def test_missing_privilege_leaves_requested_but_inactive(monkeypatch):
    monkeypatch.setattr(deepscan.sys, "platform", "linux")
    monkeypatch.setattr(deepscan.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(deepscan, "_privilege", lambda iw, tshark: "needs privilege: CAP_NET_ADMIN on iw")
    scan = deepscan.DeepScan(SimpleNamespace(load_settings=lambda: {}))
    status = scan.start("balanced", [adapter("wlan1")])
    assert status["requested"] is True
    assert status["running"] is False
    assert status["reason"].startswith("needs privilege")


def test_failed_capture_launch_leaves_adapter_unchanged(monkeypatch):
    spare = adapter("wlan1", phy="phy1", mac="02:01:02:03:04:05", usb_id="1234:5678")
    calls = []

    def capture(argv, *, whole):
        calls.append(argv)
        info = (f"Interface wlan1\n\tifindex 7\n\twiphy 1\n\taddr {spare['mac']}\n"
                "\ttype managed\n\tchannel 6 (2437 MHz)")
        return SimpleNamespace(code=0, seen_gone=True, stdout=info)

    def fail_tree(argv, env):
        calls.append(argv)
        raise OSError("capture failed")

    monkeypatch.setattr(deepscan, "_default_route", set)
    monkeypatch.setattr(deepscan.recovery, "linux_link", lambda name: spare)
    monkeypatch.setattr(deepscan.tool_process, "capture", capture)
    monkeypatch.setattr(deepscan.tool_process, "OwnedTree", fail_tree)
    scan = deepscan.DeepScan(SimpleNamespace())
    worker = deepscan._Listener(spare, [])
    scan._run(worker, "/bin/tshark", "/bin/iw")
    read, launch = calls
    assert read == ["/bin/iw", "dev", "wlan1", "info"]
    assert launch[0] == "/bin/tshark"
    assert worker.stop.is_set()


def test_watch_names_include_personal_entries_and_maker_table():
    ctx = SimpleNamespace(load_settings=lambda: {"alerts": {"watch": ["Apple"]}})
    names = deepscan._watch_makers(ctx)
    assert "Apple" in names
    assert "hikvision" in names
    assert "apple" in deepscan.FrameRules(names).watch_makers


def test_saved_tshark_path_is_used_for_capability_and_start(monkeypatch, tmp_path):
    program = tmp_path / "tshark.exe"
    program.touch()
    calls = []

    def capture(argv, *, whole):
        calls.append(argv)
        return SimpleNamespace(code=0, seen_gone=True, stdout="TShark (Wireshark) 4.0.0")

    monkeypatch.setattr(deepscan.tool_process, "capture", capture)
    monkeypatch.setattr(deepscan.shutil, "which", lambda name: "/bin/iw")
    monkeypatch.setattr(deepscan, "_privilege", lambda iw, tshark: "needs privilege")
    monkeypatch.setattr(deepscan.sys, "platform", "linux")
    ctx = SimpleNamespace(load_settings=lambda: {"hostradio": {"tshark_path": str(program)}},
                          service=lambda name: SimpleNamespace(adapters=lambda: [adapter("wlan1")]))
    scan = deepscan.DeepScan(ctx)
    assert scan.capabilities()[0]["reason"] == "needs privilege"
    assert scan.start("balanced", [adapter("wlan1")])["reason"] == "needs privilege"
    assert calls == [[str(program), "--version"], [str(program), "--version"]]


def test_listener_status_exposes_accepted_frames():
    scan = deepscan.DeepScan(SimpleNamespace())
    worker = deepscan._Listener(adapter("wlan1"), [])
    worker.frames = 7
    worker.dropped = 2
    scan._listeners.append(worker)
    assert scan.status()["listeners"][0]["frames"] == 7
    assert scan.status()["listeners"][0]["dropped"] == 2
