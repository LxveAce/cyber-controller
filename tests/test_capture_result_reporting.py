"""Result handling with simulated tools and offscreen Qt. No hardware, GPU or external
recovery tools are used.
"""

from __future__ import annotations

import struct
import subprocess

from src.core import crack_pipeline as cp


def test_run_hashcat_timeout_is_not_reported_as_exhausted(monkeypatch, tmp_path):
    hash_file = tmp_path / "h.hc22000"
    hash_file.write_text("WPA*01*deadbeef*aabbccddeeff*112233445566*7373696400*00*00\n", encoding="utf-8")
    wl = tmp_path / "w.txt"
    wl.write_text("password\n", encoding="utf-8")
    tools = {cp.HASHCAT: cp.ToolStatus(cp.HASHCAT, path="hashcat")}

    def _timeout(argv, timeout, on_proc=None):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout)

    monkeypatch.setattr(cp, "_run_tool", _timeout)
    monkeypatch.setattr(cp, "_read_show_results", lambda *a, **k: [])  # nothing cracked before the kill

    res = cp.run_hashcat(str(hash_file), str(wl), lambda _s: None, tools=tools, timeout=1)
    assert res.cracked is False
    assert res.detail == "timed out before exhausting the wordlist"
    assert "exhausted" not in res.detail or "before exhausting" in res.detail  # never the false claim


def test_run_hashcat_real_exhaustion_still_reads_as_not_in_wordlist(monkeypatch, tmp_path):
    hash_file = tmp_path / "h.hc22000"
    hash_file.write_text("WPA*01*deadbeef*aabbccddeeff*112233445566*7373696400*00*00\n", encoding="utf-8")
    wl = tmp_path / "w.txt"
    wl.write_text("password\n", encoding="utf-8")
    tools = {cp.HASHCAT: cp.ToolStatus(cp.HASHCAT, path="hashcat")}
    monkeypatch.setattr(cp, "_run_tool", lambda argv, timeout, on_proc=None:
                        cp.tool_process.CaptureResult(1, "Status: Exhausted", "", True))
    monkeypatch.setattr(cp, "_read_show_results", lambda *a, **k: [])
    res = cp.run_hashcat(str(hash_file), str(wl), lambda _s: None, tools=tools)
    assert res.cracked is False and "dictionary exhausted" in res.detail


def _pcapng_with_epb(frame: bytes, linktype: int = 105) -> bytes:
    """A minimal spec-valid little-endian pcapng: SHB + IDB + one Enhanced Packet Block wrapping *frame*."""
    # Section Header Block (28 bytes)
    shb = struct.pack("<IIIHHqI", 0x0A0D0D0A, 28, 0x1A2B3C4D, 1, 0, -1, 28)
    # Interface Description Block (20 bytes): linktype + reserved + snaplen
    idb = struct.pack("<IIHHII", 0x00000001, 20, linktype, 0, 65535, 20)
    # Enhanced Packet Block: iface_id, ts_high, ts_low, caplen, origlen, data (4-byte padded)
    caplen = len(frame)
    pad = (-caplen) % 4
    data = frame + b"\x00" * pad
    epb_len = 32 + len(data)  # 4 type + 4 len + 5*4 fields + data + 4 len
    epb = struct.pack("<IIIIIII", 0x00000006, epb_len, 0, 0, 0, caplen, caplen) + data + struct.pack("<I", epb_len)
    return shb + idb + epb


def test_pcapng_epb_frame_is_extracted_at_correct_offset():
    from src.core.wpa_capture import _iter_records

    frame = b"\xAA\xBB\xCC\xDD\x11\x22\x33\x44"  # 8-byte marker (linktype 105 => yielded verbatim)
    records = list(_iter_records(_pcapng_with_epb(frame)))
    assert records, "the EPB frame must be yielded (pre-fix: mis-sliced but still yielded garbage)"
    lt, got = records[-1]
    assert lt == 105
    # The original length field precedes the packet. Including it would also cut off the tail.
    assert got == frame
    assert not got.startswith(b"\x08\x00\x00\x00")


def _valid_capture(tmp_path):
    cap = tmp_path / "c.pcap"
    cap.write_bytes(b"\xd4\xc3\xb2\xa1" + b"\x00" * 20)  # any bytes; convert is mocked, only ext+exist matter
    return cap


def test_convert_capture_empty_output_is_honest_zero(monkeypatch, tmp_path):
    cap = _valid_capture(tmp_path)
    out = tmp_path / "out.hc22000"
    out.write_text("", encoding="utf-8")  # UI pre-creates the temp file -> present but empty
    tools = {cp.CONVERTER: cp.ToolStatus(cp.CONVERTER, path="hcxpcapngtool")}
    monkeypatch.setattr(cp, "_run_tool", lambda argv, timeout, on_proc=None:
                        cp.tool_process.CaptureResult(0, "", "", True))
    lines: list[str] = []
    n = cp.convert_capture(str(cap), str(out), lines.append, tools=tools)
    assert n == 0
    assert any("no PMKID or handshake" in ln for ln in lines)


def test_convert_capture_nonempty_but_zero_hashes_is_honest_zero(monkeypatch, tmp_path):
    cap = _valid_capture(tmp_path)
    out = tmp_path / "out.hc22000"
    out.write_text("garbage line with no WPA star prefix\n", encoding="utf-8")  # present, non-empty, 0 hashes
    tools = {cp.CONVERTER: cp.ToolStatus(cp.CONVERTER, path="hcxpcapngtool")}
    monkeypatch.setattr(cp, "_run_tool", lambda argv, timeout, on_proc=None:
                        cp.tool_process.CaptureResult(0, "", "", True))
    lines: list[str] = []
    n = cp.convert_capture(str(cap), str(out), lines.append, tools=tools)
    assert n == 0
    assert any("no PMKID or handshake" in ln for ln in lines)


def test_convert_capture_counts_real_hashes(monkeypatch, tmp_path):
    cap = _valid_capture(tmp_path)
    out = tmp_path / "out.hc22000"
    out.write_text("WPA*01*deadbeef*aabbccddeeff*112233445566*7373696400*00*00\n", encoding="utf-8")
    tools = {cp.CONVERTER: cp.ToolStatus(cp.CONVERTER, path="hcxpcapngtool")}
    monkeypatch.setattr(cp, "_run_tool", lambda argv, timeout, on_proc=None:
                        cp.tool_process.CaptureResult(0, "", "", True))
    n = cp.convert_capture(str(cap), str(out), lambda _s: None, tools=tools)
    assert n == 1


def test_parse_aircrack_key_with_internal_bracket():
    assert cp.parse_aircrack_output("KEY FOUND! [ pa]s w0rd ]") == "pa]s w0rd"


def test_parse_aircrack_key_with_trailing_space():
    assert cp.parse_aircrack_output("KEY FOUND! [ mypass12  ]") == "mypass12 "


def test_parse_aircrack_key_existing_cases_unchanged():
    assert cp.parse_aircrack_output("KEY FOUND! [ correcthorse ]") == "correcthorse"
    assert cp.parse_aircrack_output("      KEY FOUND! [ p@ss w0rd ]  ") == "p@ss w0rd"
    assert cp.parse_aircrack_output("Passphrase not in dictionary") is None
    assert cp.parse_aircrack_output("") is None


def test_convert_capture_passes_child_to_on_proc(monkeypatch, tmp_path):
    cap = _valid_capture(tmp_path)
    out = tmp_path / "out.hc22000"
    out.write_text("WPA*01*deadbeef*aabbccddeeff*112233445566*7373696400*00*00\n", encoding="utf-8")
    tools = {cp.CONVERTER: cp.ToolStatus(cp.CONVERTER, path="hcxpcapngtool")}
    seen = {}

    def _capture_on_proc(argv, timeout, on_proc=None):
        seen["on_proc"] = on_proc
        return cp.tool_process.CaptureResult(0, "", "", True)

    monkeypatch.setattr(cp, "_run_tool", _capture_on_proc)
    sentinel = lambda _proc: None
    cp.convert_capture(str(cap), str(out), lambda _s: None, tools=tools, on_proc=sentinel)
    assert seen.get("on_proc") is sentinel  # the killable child is wired through to Stop
