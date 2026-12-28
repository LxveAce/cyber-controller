from dataclasses import replace
from unittest.mock import Mock

import pytest

from src.core import tool_process
from src.core.field.sdr import Receiver
from src.core.sdr import discovery, owner, programs, runner
from tests.receiver_binary import binary


def test_program_requires_a_known_local_name_and_matching_banner(tmp_path, monkeypatch):
    path = binary(tmp_path)
    capture = Mock(return_value=tool_process.CaptureResult(1, "", "Usage: rtl_test -d index", True))
    monkeypatch.setattr(tool_process, "capture", capture)
    settings = {"sdr": {"program_paths": {"rtl_test": str(path)}}}
    monkeypatch.setattr(programs, "load_settings", lambda: settings)
    with pytest.raises(ValueError):
        programs.find("unknown")
    with pytest.raises(ValueError):
        programs.verify(path, "rtl_fm")
    with pytest.raises(ValueError):
        programs.verify("rtl_test.exe", "rtl_test")
    capture.assert_not_called()
    assert programs.find("rtl_test").path == str(path)
    capture.assert_called_once_with([str(path), "--help"], whole=3)
    capture.return_value = tool_process.CaptureResult(0, "Usage: rtl_fm", "", True)
    with pytest.raises(ValueError):
        programs.verify(path, "rtl_test")


def test_claim_lasts_until_its_last_worker_releases_it():
    registry = owner.build(None)
    stick = "rtlsdr:index0"
    first = registry.claim(stick, "listen")
    second = registry.claim(stick, "listen", share=True)
    with pytest.raises(owner.Busy):
        registry.claim(stick, "sweep", share=True)
    registry.release(first)
    registry.cancel_all()
    assert second.cancel.is_set()
    assert registry.owner_of(stick) == "listen"
    registry.release(second)
    registry.claim(stick, "listen")
    registry.release(first)
    assert registry.owner_of(stick) == "listen"
    registry.close()
    with pytest.raises(owner.Busy):
        registry.claim("lora:1-2", "read")


RTL = """Found 2 device(s):
  0:  Realtek, RTL2838UHIDIR, SN: 1234
  1:  Realtek, RTL2838UHIDIR, SN:
"""
HACKRF = """Found HackRF
Index: 0
Serial number: 0000000000000000aabbccdd
Board ID Number: 2 (HackRF One)
"""


@pytest.fixture
def inventory(monkeypatch):
    monkeypatch.setattr(discovery, "_usb_sticks", lambda: [])
    monkeypatch.setattr(discovery, "_other_rtl_user", lambda: False)
    monkeypatch.setattr(programs, "find", lambda name: programs.ProgramInfo(name, name, "help"))
    capture = Mock(side_effect=[
        tool_process.CaptureResult(1, "", RTL, True),
        tool_process.CaptureResult(0, HACKRF, "", True),
    ])
    monkeypatch.setattr(tool_process, "capture", capture)
    devices = discovery.list_receivers()
    capture.side_effect = None
    return devices, capture


def test_inventory_and_hackrf_check_match_serial(inventory):
    devices, capture = inventory
    assert [d.id for d in devices] == ["rtlsdr:1234", "rtlsdr:index1", "hackrf:0000000000000000aabbccdd"]
    stick = devices[2]
    assert stick.product == "HackRF One"
    capture.return_value = tool_process.CaptureResult(0, HACKRF, "", True)
    assert discovery.check(stick)["ok"]
    capture.return_value = tool_process.CaptureResult(0, HACKRF.replace("aabb", "0000"), "", True)
    assert not discovery.check(stick)["ok"]


def test_rtl_health_requires_full_test_and_matching_stick(inventory):
    devices, capture = inventory
    stick = devices[0]
    startup = "lost at least 16 bytes\nreal sample rate: 2048000\n"
    info = RTL + "Using device 0: RTL2838\nFound R820T tuner\nSupported gain values (2): 0 49.6\n"
    result = tool_process.CaptureResult(tool_process.TIMED_OUT, startup, info, True)
    capture.return_value = result
    report = discovery.check(stick)
    capture.assert_called_with(["rtl_test", "-d", "0"], whole=5)
    assert report["ok"] and report["sample_loss"] == 16 and "49.6" in report["detail"]
    assert Receiver.from_json({**stick.to_json(), "last_check": report}).last_check == report
    for bad in (replace(result, code=0), replace(result, code=tool_process.CANCELLED),
                replace(result, stderr=info.replace("1234", "4321")),
                replace(result, stdout="real sample rate: 2048000\nlost at least 2 bytes\n"),
                replace(result, stdout=""), replace(result, seen_gone=False)):
        capture.return_value = bad
        assert not discovery.check(stick)["ok"]
    capture.reset_mock()
    assert not discovery.check(replace(stick, owner="listen"))["ok"]
    capture.assert_not_called()


def test_runner_separates_binary_and_finishes_partial_lines(monkeypatch):
    tree = Mock(output=1, error=2)
    tree.process.poll.return_value = 0
    tree.gone.return_value = True
    streams = {1: iter([b"\x00\xff\n", b""]), 2: iter([b"one\r", b"\ntwo", b""])}
    monkeypatch.setattr(runner.os, "read", lambda fd, size: next(streams[fd]))
    start = Mock(return_value=tree)
    lines, chunks = [], []
    end = runner.run_program(["rtl_fm"], on_line=lines.append, on_bytes=chunks.append,
                             should_cancel=lambda: False, start_tree=start)
    start.assert_called_once_with(["rtl_fm"], None, split=True)
    assert end.ok and lines == ["one", "two"] and chunks == [b"\x00\xff\n"]
    tree.close.assert_called_once()


def test_runner_stops_the_tree_on_cancellation():
    tree = Mock()
    tree.gone.return_value = False
    tree.end.return_value = True
    end = runner.run_program(["rtl_test"], on_line=Mock(), should_cancel=Mock(side_effect=[False, True]),
                             start_tree=Mock(return_value=tree))
    assert end.code is tool_process.CANCELLED and end.seen_gone and not end.ok
    tree.end.assert_called_once()
    tree.close.assert_called_once()
