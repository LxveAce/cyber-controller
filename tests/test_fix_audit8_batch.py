from __future__ import annotations

import json
from types import SimpleNamespace

from src.protocols import get_protocol


def test_ble_line_with_essid_in_name_is_not_misrouted_to_ap():
    p = get_protocol("marauder")
    ev = p.parse_line("BLE: 11:22:33:44:55:66 Name: myESSID RSSI: -40")
    assert ev is not None
    # A BLE name can contain ESSID without identifying an access point.
    assert ev.event_type == "ble_found"
    assert ev.data["mac"] == "11:22:33:44:55:66"


def test_genuine_scanall_ap_line_still_parses_as_ap():
    p = get_protocol("marauder")
    ev = p.parse_line("-52 Ch: 6 aa:bb:cc:dd:ee:ff ESSID: MyNet 11 15")
    assert ev is not None
    assert ev.event_type == "ap_found"
    assert ev.data["bssid"] == "aa:bb:cc:dd:ee:ff"


def test_oversized_caps_bitmask_is_left_undecoded():
    p = get_protocol("lxveos")
    # The mask exceeds the 64-bit limit.
    ev = p.parse_line("LXVEOS/1 status caps=0x100000000000000000000 heap=1000")
    assert ev is not None and ev.event_type == "device_info"
    # Leave oversized masks as text to avoid quadratic expansion.
    assert "caps_tokens" not in ev.data
    assert isinstance(ev.data.get("caps"), str)


def test_normal_caps_bitmask_still_decodes():
    p = get_protocol("lxveos")
    ev = p.parse_line("LXVEOS/1 status caps=0x007 heap=1000")
    assert ev is not None and ev.event_type == "device_info"
    assert ev.data.get("caps") == 0x007
    assert ev.data.get("caps_tokens") == ["wifi", "ble", "bt_classic"]


def test_torn_tail_repair_is_atomic(tmp_path, monkeypatch):
    from src.security import audit_trail as audit_mod
    from src.security.audit_trail import AuditTrail

    path = tmp_path / "audit.jsonl"
    trail = AuditTrail(persist_path=path)
    trail.record("connect", {"port": "COM9"})
    trail.record("flash", {"fw": "marauder"})

    # Simulate an unclean exit: a partial, unparseable trailing line appended after the good chain.
    with open(path, "a", encoding="utf-8") as fh:
        fh.write('{"timestamp":"2026-07-14T00:00:00+00:00","action":"flas')

    real_replace = audit_mod.os.replace
    calls = {"n": 0}

    def counting_replace(src, dst):
        calls["n"] += 1
        return real_replace(src, dst)

    monkeypatch.setattr(audit_mod.os, "replace", counting_replace)

    # Reloading detects the torn tail and repairs the durable file.
    reloaded = AuditTrail(persist_path=path)

    assert calls["n"] >= 1
    # And the two committed entries survive the repair (the torn tail is dropped).
    actions = [e.action for e in reloaded.entries]
    assert actions == ["connect", "flash"]
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            json.loads(line)


def test_get_device_health_does_not_alias_stored_dict():
    from src.core.health_monitor import HealthMonitor

    hm = HealthMonitor()
    hm.register_device("COMX", connection=SimpleNamespace(is_connected=True))
    store_ref = hm._device_health["COMX"]

    hm.get_device_health("COMX")

    # Readers can still hold the cached dictionary. Replace it under the lock instead of mutating
    # it in place.
    assert hm._device_health["COMX"] is not store_ref
    assert hm._device_health["COMX"]["status"] == "connected"
