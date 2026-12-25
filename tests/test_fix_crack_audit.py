from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from src.core import crack_pipeline as cp

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402

import src.ui.qt.crack_lab_tab as clt  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_worker_keeps_recovered_key_on_late_stop(qapp, monkeypatch):
    monkeypatch.setattr(cp, "detect_tools", lambda: {})
    w = clt._CrackWorker("cap.pcap", "words.txt", "native")

    def _fake_native(capture, wordlist, on_line, bssid="", should_stop=None):
        w._stop = True  # user clicks Stop the instant the passphrase verifies
        return cp.CrackResult(cracked=True, password="s3cret", ssid="Net", detail="key recovered")

    monkeypatch.setattr(cp, "run_native", _fake_native)
    got: list = []
    w.done.connect(got.append)
    w.run()
    assert got and got[0].cracked is True and got[0].password == "s3cret"


def test_worker_reports_stopped_when_nothing_cracked(qapp, monkeypatch):
    monkeypatch.setattr(cp, "detect_tools", lambda: {})
    w = clt._CrackWorker("cap.pcap", "words.txt", "native")

    def _fake_native(capture, wordlist, on_line, bssid="", should_stop=None):
        w._stop = True
        return cp.CrackResult(cracked=False, detail="key not in wordlist (dictionary exhausted)")

    monkeypatch.setattr(cp, "run_native", _fake_native)
    got: list = []
    w.done.connect(got.append)
    w.run()
    assert got and got[0].cracked is False and got[0].detail == "stopped"


def test_worker_short_circuits_hashcat_when_no_handshake(qapp, monkeypatch):
    called = {"hashcat": False}
    monkeypatch.setattr(cp, "detect_tools", lambda: {})
    monkeypatch.setattr(cp, "convert_capture", lambda *a, **k: 0)

    def _run_hashcat(*a, **k):
        called["hashcat"] = True
        return cp.CrackResult(cracked=True, password="X")

    monkeypatch.setattr(cp, "run_hashcat", _run_hashcat)
    w = clt._CrackWorker("capture.pcap", "words.txt", "hashcat")
    got: list = []
    w.done.connect(got.append)
    w.run()
    assert called["hashcat"] is False
    assert got and got[0].cracked is False and "no PMKID or handshake" in got[0].detail


def test_worker_runs_hashcat_when_hashes_extracted(qapp, monkeypatch):
    called = {"hashcat": False}
    monkeypatch.setattr(cp, "detect_tools", lambda: {})
    monkeypatch.setattr(cp, "convert_capture", lambda *a, **k: 3)

    def _run_hashcat(*a, **k):
        called["hashcat"] = True
        return cp.CrackResult(cracked=False, detail="key not in wordlist (dictionary exhausted)")

    monkeypatch.setattr(cp, "run_hashcat", _run_hashcat)
    w = clt._CrackWorker("capture.pcap", "words.txt", "hashcat")
    got: list = []
    w.done.connect(got.append)
    w.run()
    assert called["hashcat"] is True


def test_on_done_records_the_run_wordlist_not_the_combo(qapp):
    tab = clt.CrackLabTab()

    class _Caps:
        def __init__(self):
            self.calls: list = []

        def mark_cracked(self, key, password, detail, wordlist):
            self.calls.append((key, password, detail, wordlist))

    caps = _Caps()
    tab._captures = caps
    tab._active_capture_key = "cap-key-1"
    tab._worker = clt._CrackWorker("cap.pcap", "ACTUAL_LIST.txt", "native")
    # simulate the operator changing the wordlist selection mid-run
    tab._wordlist_combo.clear()
    tab._wordlist_combo.addItem("changed", "CHANGED_LIST.txt")
    tab._on_done(cp.CrackResult(cracked=True, password="pw", ssid="Net", detail="key recovered"))
    assert caps.calls, "a cracked result on a loaded capture must write back"
    assert caps.calls[0][3] == "ACTUAL_LIST.txt"
