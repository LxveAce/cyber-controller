"""Aircrack exhaustion must come from its own progress, not a capture name."""
from __future__ import annotations

import pytest

from src.core import crack_pipeline as cp
from src.core import tool_process

PROGRESS = "      [00:00:02] 2/2 keys tested (12.34 k/s)\n"
TABLE = ("Reading packets, please wait...\n"
         "   #  BSSID              ESSID                   Encryption\n")
ROW = "   1  AA:BB:CC:DD:EE:FF  {name}  WPA (1 handshake)\n"
CHOSEN = "Choosing first network as target.\n"


@pytest.mark.parametrize("stdout,stderr,exhausted", [
    (TABLE + ROW.format(name="Ordinary") + CHOSEN + PROGRESS + "KEY NOT FOUND\n", "", True),
    (TABLE + ROW.format(name="Ordinary") + CHOSEN + "No valid handshakes\n", "", False),
    (TABLE + ROW.format(name="Cafe 2/2 keys tested") + CHOSEN + "No valid handshakes\n",
     "", False),
    (TABLE + ROW.format(name="Cafe\n" + PROGRESS.rstrip("\n") + "\n") + CHOSEN
     + "No valid handshakes\n", "", False),
    (TABLE + ROW.format(name="Cafe\n" + CHOSEN.rstrip("\n") + "\n" + PROGRESS)
     + CHOSEN + "No valid handshakes\n", "", False),
    (TABLE + ROW.format(name="Ordinary") + CHOSEN
     + "ESSID: Cafe 2/2 keys tested\nNo valid handshakes\n", "", False),
    (TABLE + ROW.format(name="Ordinary") + CHOSEN + "No valid handshakes\n",
     PROGRESS, False),
])
def test_exit_one_exhaustion_needs_tool_progress(tmp_path, monkeypatch, stdout, stderr, exhausted):
    capture = tmp_path / "capture.pcap"
    capture.write_bytes(b"test capture")
    wordlist = tmp_path / "words.txt"
    wordlist.write_text("example\n", encoding="utf-8")
    tools = {cp.AIRCRACK: cp.ToolStatus(cp.AIRCRACK, path="aircrack-stand-in")}
    monkeypatch.setattr(cp, "_run_tool", lambda *a, **k: tool_process.CaptureResult(
        1, stdout, stderr, True))

    result = cp.run_aircrack(str(capture), str(wordlist), lambda _line: None, tools=tools)

    assert not result.cracked
    assert ("key not in wordlist" in result.detail) is exhausted


@pytest.mark.parametrize("code,gone", [(tool_process.CANCELLED, True),
                                        (tool_process.TIMED_OUT, True),
                                        (tool_process.OUTPUT_HELD, True), (1, False)])
def test_runner_stop_is_never_exhaustion(tmp_path, monkeypatch, code, gone):
    capture = tmp_path / "capture.pcap"
    capture.write_bytes(b"test capture")
    wordlist = tmp_path / "words.txt"
    wordlist.write_text("example\n", encoding="utf-8")
    tools = {cp.AIRCRACK: cp.ToolStatus(cp.AIRCRACK, path="aircrack-stand-in")}
    monkeypatch.setattr(cp, "_run_tool", lambda *a, **k: tool_process.CaptureResult(
        code, TABLE + ROW.format(name="Ordinary") + CHOSEN + PROGRESS, "", gone))

    result = cp.run_aircrack(str(capture), str(wordlist), lambda _line: None, tools=tools)

    assert not result.cracked
    assert "key not in wordlist" not in result.detail
