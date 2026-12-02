"""Stage outcomes use inert results and test-owned input files."""
from __future__ import annotations

import sys

import pytest

from src.core import crack_pipeline as cp
from src.core import flash_core, tool_process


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

    assert str(error.value) == flash_core.tool_ended(
        code, tools[cp.CONVERTER].path, seen_gone=code is not tool_process.OUTPUT_HELD,
        whole=120, on_port=False, writes_board=False).message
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
    assert result.tree_seen_gone is False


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


def test_stop_between_hashcat_and_readback_starts_no_readback_tool(tmp_path, monkeypatch):
    _, hashes, wordlist, tools = inputs(tmp_path)
    handles = []
    started = []

    def register(handle):
        handles.append(handle)
        if len(handles) == 2:
            handle.cancel()

    def capture(argv, *, whole, handle):
        if handle.is_cancelled():
            return tool_process.CaptureResult(tool_process.CANCELLED, "", "", True)
        started.append(argv)
        return tool_process.CaptureResult(0, "Status: Cracked\n", "", True)

    monkeypatch.setattr(tool_process, "capture", capture)
    result = cp.run_hashcat(hashes, wordlist, lambda _line: None, tools=tools,
                            on_proc=register)

    assert len(handles) == 2 and len(started) == 1
    assert not result.cracked and "cancel" in result.detail.lower()


def test_readback_nonzero_exit_is_not_a_result(tmp_path, monkeypatch):
    _, hashes, wordlist, tools = inputs(tmp_path)
    results = iter((tool_process.CaptureResult(0, "Status: Cracked\n", "", True),
                    tool_process.CaptureResult(255, "WPA*01*fake:key\n", "failed\n", True)))
    monkeypatch.setattr(cp, "_run_tool", lambda *a, **k: next(results))

    result = cp.run_hashcat(hashes, wordlist, lambda _line: None, tools=tools)

    assert not result.cracked
    assert "exit 255" in result.detail
    assert "not in wordlist" not in result.detail


def test_owned_crack_tool_runs_off_the_port(tmp_path, monkeypatch):
    calls = []

    def capture(argv, *, whole, handle):
        calls.append((argv, tool_process._on_the_port(), handle))
        return tool_process.CaptureResult(0, "out\n", "err\n", True)

    monkeypatch.setattr(tool_process, "capture", capture)
    seen = []
    result = cp._run_tool([sys.executable, "-c", "pass"], 8, on_proc=seen.append)

    assert (result.stdout, result.stderr) == ("out\n", "err\n")
    assert calls[0][1] is False and calls[0][2] is seen[0]


def test_aircrack_error_output_cannot_become_a_key_or_exhaustion(tmp_path, monkeypatch):
    capture, _, wordlist, tools = inputs(tmp_path)
    monkeypatch.setattr(cp, "_run_tool", lambda *a, **k: tool_process.CaptureResult(
        255, "KEY FOUND! [ example ]\n5/5 keys tested\n", "tool error\n", True))

    result = cp.run_aircrack(capture, wordlist, lambda _line: None, tools=tools)

    assert not result.cracked
    assert "not in wordlist" not in result.detail
    assert "exit 255" in result.detail


@pytest.mark.parametrize("code", [tool_process.NOT_STARTED, tool_process.CANCELLED,
                                    tool_process.TIMED_OUT, tool_process.OUTPUT_HELD])
def test_aircrack_runner_stop_is_not_a_key_or_exhaustion(tmp_path, monkeypatch, code):
    capture, _, wordlist, tools = inputs(tmp_path)
    monkeypatch.setattr(cp, "_run_tool", lambda *a, **k: tool_process.CaptureResult(
        code, "KEY FOUND! [ example ]\n5/5 keys tested\n", "", True))

    result = cp.run_aircrack(capture, wordlist, lambda _line: None, tools=tools)

    assert not result.cracked
    assert result.detail == flash_core.tool_ended(
        code, tools[cp.AIRCRACK].path, on_port=False, writes_board=False).message
    assert "not in wordlist" not in result.detail


@pytest.mark.parametrize("exit_code", [0, 1])
def test_version_probe_uses_owned_capture_with_eight_second_limit(monkeypatch, exit_code):
    calls = []

    def capture(argv, **kwargs):
        calls.append((argv, kwargs))
        return tool_process.CaptureResult(exit_code, "version 1\n", "diagnostic\n", True)

    monkeypatch.setattr(tool_process, "capture", capture)
    assert cp._probe_version(sys.executable, ("--version",)) == "version 1"
    assert calls[0][1]["whole"] == 8


@pytest.mark.parametrize("code,gone", [(tool_process.TIMED_OUT, True), (0, False)])
def test_version_probe_does_not_read_an_ended_or_unseen_tool(monkeypatch, code, gone):
    monkeypatch.setattr(tool_process, "capture", lambda *a, **k: tool_process.CaptureResult(
        code, "version 1\n", "", gone))

    assert cp._probe_version(sys.executable, ("--version",)) == ""
