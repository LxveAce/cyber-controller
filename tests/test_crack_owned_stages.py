"""Stage outcomes use inert results and test-owned input files."""
from __future__ import annotations

import sys

import pytest

from src.core import crack_pipeline as cp
from src.core import tool_process


def inputs(tmp_path):
    capture = tmp_path / "sample.pcap"
    capture.write_bytes(b"sample")
    hashes = tmp_path / "sample.hc22000"
    hashes.write_text("WPA*01*sample\n", encoding="utf-8")
    wordlist = tmp_path / "words.txt"
    wordlist.write_text("example\n", encoding="utf-8")
    tools = {
        cp.CONVERTER: cp.ToolStatus(cp.CONVERTER, path="converter-stand-in"),
        cp.HASHCAT: cp.ToolStatus(cp.HASHCAT, path="hashcat-stand-in"),
        cp.AIRCRACK: cp.ToolStatus(cp.AIRCRACK, path="aircrack-stand-in"),
    }
    return str(capture), str(hashes), str(wordlist), tools


@pytest.mark.parametrize("code", [tool_process.NOT_STARTED, tool_process.CANCELLED,
                                    tool_process.TIMED_OUT, tool_process.OUTPUT_HELD])
def test_converter_runner_stop_is_not_no_handshake(tmp_path, monkeypatch, code):
    capture, hashes, _, tools = inputs(tmp_path)
    monkeypatch.setattr(cp, "_run_tool", lambda *a, **k: tool_process.CaptureResult(
        code, "", "", code is not tool_process.OUTPUT_HELD))
    lines = []

    with pytest.raises(RuntimeError) as error:
        cp.convert_capture(capture, hashes, lines.append, tools=tools)

    assert "handshake" not in str(error.value).lower()
    assert "board" not in str(error.value).lower()


@pytest.mark.parametrize("code", [tool_process.NOT_STARTED, tool_process.CANCELLED,
                                    tool_process.TIMED_OUT, tool_process.OUTPUT_HELD])
def test_hashcat_runner_stop_starts_no_readback(tmp_path, monkeypatch, code):
    _, hashes, wordlist, tools = inputs(tmp_path)
    monkeypatch.setattr(cp, "_run_tool", lambda *a, **k: tool_process.CaptureResult(
        code, "Status: Cracked\n", "", code is not tool_process.OUTPUT_HELD))
    monkeypatch.setattr(cp, "_read_show_results", lambda *a, **k: pytest.fail(
        "readback started after an uncertain run"))

    result = cp.run_hashcat(hashes, wordlist, lambda _line: None, tools=tools)

    assert not result.cracked
    assert "not in wordlist" not in result.detail
    assert "board" not in result.detail.lower()


def test_hashcat_exit_zero_with_unseen_tree_starts_no_readback(tmp_path, monkeypatch):
    _, hashes, wordlist, tools = inputs(tmp_path)
    monkeypatch.setattr(cp, "_run_tool", lambda *a, **k: tool_process.CaptureResult(
        0, "Status: Cracked\n", "", False))
    monkeypatch.setattr(cp, "_read_show_results", lambda *a, **k: pytest.fail(
        "readback started while child may still run"))

    result = cp.run_hashcat(hashes, wordlist, lambda _line: None, tools=tools)

    assert not result.cracked and "could not see" in result.detail


def test_readback_runner_stop_cannot_become_a_key(tmp_path, monkeypatch):
    _, hashes, wordlist, tools = inputs(tmp_path)
    results = iter((tool_process.CaptureResult(0, "Status: Cracked\n", "", True),
                    tool_process.CaptureResult(tool_process.CANCELLED,
                                               "WPA*01*fake:key\n", "", True)))
    monkeypatch.setattr(cp, "_run_tool", lambda *a, **k: next(results))

    result = cp.run_hashcat(hashes, wordlist, lambda _line: None, tools=tools)

    assert not result.cracked
    assert "cancel" in result.detail.lower()
    assert "not in wordlist" not in result.detail


def test_aircrack_error_output_cannot_become_a_key_or_exhaustion(tmp_path, monkeypatch):
    capture, _, wordlist, tools = inputs(tmp_path)
    monkeypatch.setattr(cp, "_run_tool", lambda *a, **k: tool_process.CaptureResult(
        255, "KEY FOUND! [ example ]\n5/5 keys tested\n", "tool error\n", True))

    result = cp.run_aircrack(capture, wordlist, lambda _line: None, tools=tools)

    assert not result.cracked
    assert "not in wordlist" not in result.detail
    assert "exit 255" in result.detail


@pytest.mark.parametrize("exit_code", [0, 1])
def test_version_probe_uses_owned_capture_with_eight_second_limit(monkeypatch, exit_code):
    calls = []

    def capture(argv, **kwargs):
        calls.append((argv, kwargs))
        return tool_process.CaptureResult(exit_code, "version 1\n", "diagnostic\n", True)

    monkeypatch.setattr(tool_process, "capture", capture)
    assert cp._probe_version(sys.executable, ("--version",)) == "version 1"
    assert calls[0][1]["whole"] == 8
