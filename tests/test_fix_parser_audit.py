"""Untrusted coordinates, repeated network observations and malformed saved macros. Playback
is synchronous and uses no hardware.
"""

from __future__ import annotations

import json

from tests.support.macro_runs import NO_BOARD


def test_dm_to_dd_rejects_out_of_range():
    from src.core.wardrive import _dm_to_dd
    assert _dm_to_dd("9999.99", "N", 90.0) is None
    assert _dm_to_dd("18099.99", "E", 180.0) is None
    assert abs(_dm_to_dd("4807.038", "N", 90.0) - 48.1173) < 0.001   # valid lat survives
    assert abs(_dm_to_dd("01131.000", "E", 180.0) - 11.5167) < 0.001  # valid lon survives


def test_parse_nmea_out_of_range_is_not_a_fix():
    from src.core.wardrive import parse_nmea
    bad = parse_nmea("$GPGGA,120000.00,9999.99,N,18099.99,E,1,05,1.0,10.0,M,,,,*00")
    assert bad is not None
    assert bad.has_fix is False        # impossible coordinate -> no usable position
    good = parse_nmea("$GPGGA,120000.00,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47")
    assert good.has_fix is True
    assert abs(good.lat - 48.1173) < 0.01 and abs(good.lon - 11.5167) < 0.01


def _wigle_row(mac: str, auth: str, ch: int, rssi: int, lat: str) -> str:
    cols = [""] * 14
    cols[0], cols[2], cols[4], cols[6], cols[7] = mac, auth, str(ch), str(rssi), lat
    return ",".join(cols)


def test_summarize_wigle_csv_dedupes_by_mac():
    from src.core.wardrive import WIGLE_HEADER, summarize_wigle_csv
    text = "WigleWifi-1.6\n" + WIGLE_HEADER + "\n" + "\n".join([
        _wigle_row("AA:BB:CC:DD:EE:01", "[WPA2-PSK]", 6, -80, "37.0"),   # same BSSID, weak
        _wigle_row("AA:BB:CC:DD:EE:01", "[WPA2-PSK]", 6, -70, "37.0"),   # ...stronger re-sighting
        _wigle_row("AA:BB:CC:DD:EE:01", "[WPA2-PSK]", 6, -50, "37.0"),   # ...strongest
        _wigle_row("AA:BB:CC:DD:EE:02", "[OPEN]", 36, -60, "37.0"),      # a distinct 5 GHz network
    ]) + "\n"
    s = summarize_wigle_csv(text)
    assert s["networks"] == 2
    assert s["wpa"] == 1 and s["open"] == 1
    assert s["band_24ghz"] == 1 and s["band_5ghz"] == 1
    assert s["with_gps"] == 2
    assert s["rssi_strongest"] == -50               # strongest-per-network kept


def test_from_dict_coerces_bad_delay_ms():
    from src.core.macro_recorder import Macro
    m = Macro.from_dict({"name": "m", "steps": [
        {"command": "a", "delay_ms": "100"},     # JSON string
        {"command": "b", "delay_ms": -5},        # negative
        {"command": "c", "delay_ms": 10 ** 12},  # absurd -> clamped
        {"command": "d"},                        # missing -> default 0
    ]})
    assert [s.delay_ms for s in m.steps] == [100, 0, 3_600_000, 0]
    assert all(isinstance(s.delay_ms, int) for s in m.steps)


def test_play_notifies_complete_on_a_bad_step_instead_of_wedging(tmp_path):
    # Direct construction bypasses from_dict. A bad delay is refused before any step is sent, and
    # the UI is told.
    from src.core.macro_recorder import Macro, MacroRecorder, MacroStep
    rec = MacroRecorder(macros_dir=tmp_path)
    macro = Macro(name="m", steps=[MacroStep(command="a"), MacroStep(command="b", delay_ms="bad")])  # type: ignore[arg-type]
    sent: list[str] = []
    done: list = []
    rec.play(macro, send_command=sent.append,
             complete_callback=lambda ok, msg: done.append((ok, msg)), async_=False, **NO_BOARD)
    assert done, "completion callback must fire even on a malformed step (no silent thread death)"
    assert done[0][0] is False
    assert sent == []


def test_list_saved_macros_survives_bad_utf8_file(tmp_path):
    from src.core.macro_recorder import MacroRecorder
    rec = MacroRecorder(macros_dir=tmp_path)
    (tmp_path / "good.json").write_text(json.dumps({"name": "good", "steps": [{"command": "scanap"}]}), encoding="utf-8")
    (tmp_path / "bad.json").write_bytes(b"\xff\xfe not valid utf-8 \x80\x81")
    names = [m["name"] for m in rec.list_saved_macros()]
    assert "good" in names
