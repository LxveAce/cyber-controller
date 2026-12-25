from __future__ import annotations

import builtins
import csv
import glob
import io
import json
import os
import pathlib
import shutil
import subprocess
import webbrowser

import pytest

pytest.importorskip("flask")

from src.core.capture_store import CaptureStore

HOST = "no-such-host.invalid"
BOARD_PATH = "\\\\" + HOST + "\\share\\hs.pcap"
BSSID = "AA:BB:CC:DD:EE:FF"
@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


_fspath = os.fspath


def _names_the_host(value) -> bool:
    if isinstance(value, (list, tuple)):
        return any(_names_the_host(item) for item in value)
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if isinstance(value, os.PathLike):
        value = _fspath(value)
    return isinstance(value, str) and HOST in value.lower()


#: The modules whose every function is a stand-in, and the methods of a path object that are.
FILE_MODULES = (os, os.path, shutil, glob, subprocess, webbrowser)
PATH_METHODS = ("stat", "lstat", "exists", "is_file", "is_dir", "is_symlink", "resolve", "open",
                "read_text", "read_bytes", "write_text", "write_bytes", "iterdir", "glob",
                "rglob", "samefile", "absolute", "owner", "readlink", "touch", "mkdir", "unlink",
                "rename", "replace", "chmod")


@pytest.fixture
def share_calls(monkeypatch):
    """Count attempts to reach the test host and report the file missing. Delegate
    unrelated calls to the real functions.
    """
    calls: list[tuple[str, tuple]] = []

    def stand_in(name, real, answer, path_of=lambda *args, **kwargs: [*args, *kwargs.values()]):
        def call(*args, **kwargs):
            if _names_the_host(path_of(*args, **kwargs)):
                calls.append((name, args))
                return answer()
            return real(*args, **kwargs)
        return call

    def not_there():
        raise FileNotFoundError(BOARD_PATH)

    for module in FILE_MODULES:
        for name, real in list(vars(module).items()):
            if name.startswith("_") or isinstance(real, type) or not callable(real):
                continue
            answer = (lambda: False) if name.startswith(("is", "exists", "lexists")) else not_there
            monkeypatch.setattr(module, name, stand_in(f"{module.__name__}.{name}", real, answer))
    for module, name in ((builtins, "open"), (io, "open"), (subprocess, "Popen")):
        monkeypatch.setattr(module, name, stand_in(name, getattr(module, name), not_there))
    for name in PATH_METHODS:
        # The path is the object the method is called on; what is written into it is not.
        monkeypatch.setattr(pathlib.Path, name, stand_in(
            f"Path.{name}", getattr(pathlib.Path, name), not_there,
            path_of=lambda self, *_args, **_kwargs: self))
    return calls


def test_a_record_kept_from_before_loads_lists_and_exports_without_asking_the_disk(
        share_calls, tmp_path):
    from src.core.capture_export import captures_to_csv

    kept = tmp_path / "captures.json"
    kept.write_text(json.dumps([{
        "bssid": BSSID, "capture_type": "eapol", "ssid": "LabNet", "device_source": "COM7",
        "firmware": "marauder", "captured_at": "2026-01-02T03:04:05+00:00",
        "last_seen": "2026-01-02T03:04:05+00:00", "times_seen": 1, "pcap_path": BOARD_PATH,
        "crack_status": "uncracked", "raw": "PCAP saved to " + BOARD_PATH}]), encoding="utf-8")

    store = CaptureStore(persist_path=str(kept))
    header, row = list(csv.reader(io.StringIO(captures_to_csv(store.all()))))
    assert row[header.index("board_path")] == BOARD_PATH
    assert share_calls == []
