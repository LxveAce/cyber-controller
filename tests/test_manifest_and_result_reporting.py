"""These tests use fakes without invoking hardware, GPU jobs, esptool or external tools."""

from __future__ import annotations

import json

import pytest

from src.core import crack_pipeline as cp
from src.core import flash_core as fc


def _write_manifest(tmp_path, files):
    (tmp_path / "img.bin").write_bytes(b"\x00" * 16)  # a present file; only the offset is on trial
    (tmp_path / "bundle.json").write_text(
        json.dumps({"chip": "esp32", "files": files}), encoding="utf-8")
    return str(tmp_path)


def test_manifest_rejects_unparseable_offset_hex(tmp_path):
    bundle = _write_manifest(tmp_path, [{"file": "img.bin", "offset_hex": "0xZZ"}])
    with pytest.raises(ValueError, match="unparseable offset"):
        fc.read_bundle_manifest(bundle)


def test_manifest_rejects_nonnumeric_offset(tmp_path):
    bundle = _write_manifest(tmp_path, [{"file": "img.bin", "offset": "not-a-number"}])
    with pytest.raises(ValueError, match="unparseable offset"):
        fc.read_bundle_manifest(bundle)


def test_manifest_accepts_valid_offsets_and_bundle_offset_never_raises(tmp_path):
    bundle = _write_manifest(tmp_path, [{"file": "img.bin", "offset_hex": "0x10000"}])
    manifest = fc.read_bundle_manifest(bundle)
    # The contract: after a successful read, _bundle_offset can never raise on a returned entry.
    assert fc._bundle_offset(manifest["files"][0]) == 0x10000


def test_manifest_accepts_decimal_offset(tmp_path):
    bundle = _write_manifest(tmp_path, [{"file": "img.bin", "offset": 65536}])
    manifest = fc.read_bundle_manifest(bundle)
    assert fc._bundle_offset(manifest["files"][0]) == 65536


def _capture_and_wordlist(tmp_path):
    cap = tmp_path / "c.pcap"
    cap.write_bytes(b"\xd4\xc3\xb2\xa1" + b"\x00" * 32)  # real file/ext; _run_tool is mocked

    wl = tmp_path / "w.txt"
    wl.write_text("password\nletmein\n", encoding="utf-8")
    return str(cap), str(wl)


def _aircrack_tools():
    return {cp.AIRCRACK: cp.ToolStatus(cp.AIRCRACK, path="aircrack-ng")}


def test_run_aircrack_no_handshake_is_not_reported_as_exhausted(monkeypatch, tmp_path):
    cap, wl = _capture_and_wordlist(tmp_path)
    # aircrack bailed: it never printed a "keys tested" line and exited non-zero with an error.
    monkeypatch.setattr(
        cp, "_run_tool",
        lambda a, t, on_proc=None: cp.tool_process.CaptureResult(
            1, "No networks found, exiting.\n", "no valid handshakes", True))
    res = cp.run_aircrack(cap, wl, lambda _s: None, tools=_aircrack_tools())
    assert res.cracked is False
    assert "dictionary exhausted" not in res.detail
    assert "tested no keys" in res.detail


def test_run_aircrack_real_exhaustion_still_reads_as_not_in_wordlist(monkeypatch, tmp_path):
    cap, wl = _capture_and_wordlist(tmp_path)
    # aircrack actually ran the wordlist (a "keys tested" progress line) and found nothing.
    out = "      [00:00:02] 2/2 keys tested (12.34 k/s)\n\n            KEY NOT FOUND\n"
    monkeypatch.setattr(cp, "_run_tool", lambda argv, timeout, on_proc=None:
                        cp.tool_process.CaptureResult(1, out, "", True))
    res = cp.run_aircrack(cap, wl, lambda _s: None, tools=_aircrack_tools())
    assert res.cracked is False
    assert "dictionary exhausted" in res.detail


def test_run_aircrack_key_found_still_wins(monkeypatch, tmp_path):
    cap, wl = _capture_and_wordlist(tmp_path)
    out = "      [00:00:01] 1/2 keys tested\n\nKEY FOUND! [ letmein ]\n"
    monkeypatch.setattr(cp, "_run_tool", lambda argv, timeout, on_proc=None:
                        cp.tool_process.CaptureResult(0, out, "", True))
    res = cp.run_aircrack(cap, wl, lambda _s: None, tools=_aircrack_tools())
    assert res.cracked is True and res.password == "letmein"


def _hash_and_wordlist(tmp_path):
    hf = tmp_path / "h.hc22000"
    hf.write_text("WPA*01*deadbeef*aabbccddeeff*112233445566*7373696400*00*00\n", encoding="utf-8")
    wl = tmp_path / "w.txt"
    wl.write_text("password\n", encoding="utf-8")
    return str(hf), str(wl)


def test_run_hashcat_exit0_empty_readback_is_not_exhausted(monkeypatch, tmp_path):
    hf, wl = _hash_and_wordlist(tmp_path)
    tools = {cp.HASHCAT: cp.ToolStatus(cp.HASHCAT, path="hashcat")}
    # hashcat exited 0 (a crack), but --show returned nothing (potfile race / read failure).
    monkeypatch.setattr(cp, "_run_tool", lambda a, t, on_proc=None:
                        cp.tool_process.CaptureResult(0, "Cracked", "", True))
    monkeypatch.setattr(cp, "_read_show_results", lambda *a, **k: [])
    res = cp.run_hashcat(hf, wl, lambda _s: None, tools=tools)
    assert res.cracked is False
    assert "dictionary exhausted" not in res.detail
    assert "exit 0" in res.detail and "not trustworthy" in res.detail


def test_run_hashcat_exit0_with_readback_reports_the_key(monkeypatch, tmp_path):
    hf, wl = _hash_and_wordlist(tmp_path)
    tools = {cp.HASHCAT: cp.ToolStatus(cp.HASHCAT, path="hashcat")}
    monkeypatch.setattr(cp, "_run_tool", lambda a, t, on_proc=None:
                        cp.tool_process.CaptureResult(0, "Cracked", "", True))
    monkeypatch.setattr(
        cp, "_read_show_results",
        lambda *a, **k: [{"ssid": "Net", "bssid": "aa:bb:cc:dd:ee:ff", "password": "s3cret"}])
    res = cp.run_hashcat(hf, wl, lambda _s: None, tools=tools)
    assert res.cracked is True and res.password == "s3cret"
