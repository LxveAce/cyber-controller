"""A path a board names is the board's words, never a file of this computer.

Anything near a board can make it print a line, and the path in such a line can name a share
on a host: asking Windows whether that is a file signs the person in to that host. So the host
here is a made-up name, and every call that could reach it is a stand-in that counts the call
and never passes the path on.
"""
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
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.target_ingest import TargetIngestor
from src.protocols.base import ParsedEvent
from src.ui.web.app import create_app

HOST = "no-such-host.invalid"
BOARD_PATH = "\\\\" + HOST + "\\share\\hs.pcap"
BSSID = "AA:BB:CC:DD:EE:FF"
TOKEN = {"X-CSRF-Token": "tok"}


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
    """Every call that could open a file or a share, each in place of the real one: every
    function of os, os.path, shutil, glob, subprocess and webbrowser, open, and the methods of a
    path object that touch the disk. A call that names the made-up host is counted and answered
    as for a file that is not there. Every other call goes to the real function."""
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


class _Board:
    """A protocol that reads each line as the event the test gave it."""

    def __init__(self, events: dict[str, ParsedEvent]) -> None:
        self._events = events

    def parse_line(self, line: str) -> ParsedEvent | None:
        return self._events.get(line)


class _Port:
    def __init__(self) -> None:
        self.port = "COM7"
        self._readers: list = []

    def on_line(self, reader) -> None:
        self._readers.append(reader)

    def feed(self, line: str) -> None:
        for reader in self._readers:
            reader(line)


#: A PMKID line as the cracker reads it, for the network of BSSID.
LINE = "WPA*01*2582a8281bf9d4308d6f5731d0e61c61*aabbccddeeff*112233445566*546573744e6574***"
#: An EAPOL line of the same network: type 02, with the nonce and the frame after the MIC.
EAPOL_LINE = ("WPA*02*3f8b2a9c1d4e5f60718293a4b5c6d7e8*aabbccddeeff*112233445566*546573744e6574*"
              + "ab" * 32 + "*0103007502010a" + "00" * 8 + "*02")
#: What the board's lines are read as: a handshake, a handshake with an inline line, and a line
#: naming the share as where the board wrote the capture before it.
EVENTS = {
    "handshake": ParsedEvent(event_type="handshake_captured", data={"bssid": BSSID},
                             raw="handshake"),
    "inline": ParsedEvent(event_type="handshake_captured",
                          data={"bssid": BSSID, "line": LINE, "kind": "pmkid"}, raw="inline"),
    "inline eapol": ParsedEvent(event_type="handshake_captured",
                                data={"bssid": BSSID, "line": EAPOL_LINE, "kind": "eapol"},
                                raw="inline eapol"),
    "saved": ParsedEvent(event_type="pcap_saved", data={"path": BOARD_PATH},
                         raw="PCAP saved to " + BOARD_PATH),
}


def _ingested(store: CaptureStore, *lines: str) -> CaptureStore:
    """Feed the lines, by their names in EVENTS, through the ingestor."""
    port = _Port()
    TargetIngestor(TargetPool(EventBus()), captures=store).attach(port, _Board(EVENTS))
    for line in lines:
        port.feed(line)
    return store


#: After a handshake the board's path goes onto its record, and with none before it onto a
#: record of its own with no BSSID.
AFTER_A_HANDSHAKE, ON_ITS_OWN = ("handshake", "saved"), ("saved",)


def _client(store: CaptureStore):
    app, socketio = create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(),
                               capture_store=store)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
        sess["user"] = "admin"
    return client, socketio


@pytest.mark.parametrize("lines", [AFTER_A_HANDSHAKE, ON_ITS_OWN],
                         ids=["after a handshake", "on its own"])
def test_a_capture_whose_board_named_a_share_is_listed_as_not_crackable(share_calls, lines):
    store = _ingested(CaptureStore(), *lines)
    assert [c.pcap_path for c in store.all()] == [BOARD_PATH]
    client, _socketio = _client(store)

    answer = client.get("/api/captures")

    assert answer.status_code == 200
    assert [row["crackable"] for row in answer.get_json()["captures"]] == [False]
    assert HOST not in json.dumps(answer.get_json())
    assert share_calls == []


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
    client, _socketio = _client(store)
    listed = client.get("/api/captures").get_json()
    exported = client.get("/api/captures/export").get_data(as_text=True)
    header, row = list(csv.reader(io.StringIO(captures_to_csv(store.all()))))

    assert [c.pcap_path for c in store.all()] == [BOARD_PATH]
    assert ([(r["ssid"], r["crackable"]) for r in listed["captures"]], listed["unread"]) == (
        [("LabNet", False)], 0)
    assert HOST not in json.dumps(listed) and HOST not in exported
    assert row[header.index("board_path")] == BOARD_PATH
    assert share_calls == []


def test_the_line_s_file_is_gone_when_a_start_is_refused_and_when_the_crack_ends(
        wordlist, monkeypatch, tmp_path):
    import tempfile

    from src.core import crack_pipeline

    made_in = tmp_path / "temp"
    made_in.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(made_in))
    monkeypatch.setattr(crack_pipeline, "run_native", lambda *_args, **_kwargs: (
        crack_pipeline.CrackResult(cracked=False, detail="key not in wordlist")))
    store = _ingested(CaptureStore(), "inline")
    client, socketio = _client(store)
    socketio.emit = lambda *_args, **_kwargs: None
    started: list = []
    socketio.start_background_task = lambda work, *args: started.append((work, args))

    first = _crack(client, store, wordlist, "native")
    second = _crack(client, store, wordlist, "native")
    while_it_runs = list(made_in.iterdir())
    inside_scratch = [made.suffix for made in while_it_runs[0].iterdir()]
    for work, args in started:
        work(*args)

    assert (first.status_code, second.status_code, len(started)) == (202, 409, 1)
    assert len(while_it_runs) == 1
    assert while_it_runs[0].name.startswith("cc-crack-")
    assert inside_scratch == [".hc22000"]
    assert list(made_in.iterdir()) == []


@pytest.fixture
def made_in(monkeypatch, tmp_path):
    """A temp folder of the test's own, for the crack's line file."""
    import tempfile

    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def _a_crack_that_finds_nothing(monkeypatch):
    from src.core import crack_pipeline

    monkeypatch.setattr(crack_pipeline, "run_native", lambda *_args, **_kwargs: (
        crack_pipeline.CrackResult(cracked=False, detail="key not in wordlist")))


def test_the_line_s_file_is_gone_and_nothing_starts_when_it_cannot_be_written(
        wordlist, monkeypatch, made_in):
    from src.core import crack_pipeline

    _a_crack_that_finds_nothing(monkeypatch)
    write = crack_pipeline.write_hc22000

    def disk_full(_line, _path):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(crack_pipeline, "write_hc22000", disk_full)
    store = _ingested(CaptureStore(), "inline")
    client, socketio = _client(store)
    started: list = []
    socketio.start_background_task = lambda work, *args: started.append(work)

    failed = _crack(client, store, wordlist, "native")
    left = list(made_in.iterdir())
    monkeypatch.setattr(crack_pipeline, "write_hc22000", write)
    again = _crack(client, store, wordlist, "native")

    assert (failed.status_code, failed.get_json()) == (500, {"error": (
        "The capture's line could not be written to a file for the crack, so no crack was "
        "started.")})
    assert left == []
    assert (again.status_code, len(started)) == (202, 1)


def test_the_line_s_file_is_gone_and_the_next_crack_starts_when_the_first_could_not_start(
        wordlist, monkeypatch, made_in):
    _a_crack_that_finds_nothing(monkeypatch)
    store = _ingested(CaptureStore(), "inline")
    client, socketio = _client(store)
    socketio.emit = lambda *_args, **_kwargs: None

    def no_thread(*_args):
        raise RuntimeError("can't start new thread")

    socketio.start_background_task = no_thread
    failed = _crack(client, store, wordlist, "native")
    left = list(made_in.iterdir())
    started: list = []
    socketio.start_background_task = lambda work, *args: started.append((work, args))
    again = _crack(client, store, wordlist, "native")

    assert (failed.status_code, left) == (500, [])
    assert (again.status_code, len(started)) == (202, 1)


def test_a_line_s_file_that_cannot_be_removed_is_said_in_the_log_and_hides_nothing(
        wordlist, monkeypatch, made_in, caplog):
    _a_crack_that_finds_nothing(monkeypatch)
    store = _ingested(CaptureStore(), "inline")
    client, socketio = _client(store)
    said: list = []
    socketio.emit = lambda event, data, *_args, **_kwargs: said.append((event, data))
    started: list = []
    socketio.start_background_task = lambda work, *args: started.append((work, args))
    remove = shutil.rmtree

    def held(path, *args, **kwargs):
        if os.path.dirname(path) == str(made_in):
            raise PermissionError(13, "The process cannot access the file")
        return remove(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", held)
    first = _crack(client, store, wordlist, "native")
    caplog.clear()
    with caplog.at_level("WARNING", logger="src.ui.web.app"):
        for work, args in started:
            work(*args)
    again = _crack(client, store, wordlist, "native")

    assert (first.status_code, again.status_code) == (202, 202)
    assert ("crack_done", {"cracked": False, "key": store.all()[0].key,
                           "detail": "key not in wordlist"}) in said
    assert [r.getMessage() for r in caplog.records if r.name == "src.ui.web.app"] == [
        "The crack's scratch folder could not be removed: The process cannot access the file"]


#: Nothing in the app fetches a file from a board, and the app does not look for one here.
NOTHING_TO_CRACK_FROM = ("has nothing this app can crack from. If the board saved a file for "
                         "it, that file is on the board.")
REFUSED = "This capture " + NOTHING_TO_CRACK_FROM
ENGINES = ("native", "aircrack", "hashcat")

#: Runs the page's own crackSelect on a fake document and prints what it put in the run card.
SELECT_ON_THE_PAGE = """
const fs = require('fs'), vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('  function crackSelect(c) {');
if (start < 0) throw new Error('crackSelect is not in the page');
let depth = 0, end = start;
for (let i = source.indexOf('{', start); i < source.length; i++) {
  if (source[i] === '{') depth++;
  else if (source[i] === '}' && --depth === 0) { end = i + 1; break; }
}
const shown = { style: {}, textContent: '' };
const context = vm.createContext({
  document: { getElementById: (id) => (id === 'crack-sel' ? shown : null) },
  crackUpdateRunEnabled: () => {},
});
vm.runInContext(source.slice(start, end), context);
context.crackSelect(JSON.parse(process.argv[2]));
process.stdout.write(shown.textContent);
"""


def test_the_page_says_a_capture_has_nothing_to_crack_from_and_where_a_board_s_file_is():
    import shutil
    from pathlib import Path

    node = shutil.which("node") or next(
        (p for p in (r"C:\nvm4w\nodejs\node.exe", "/c/nvm4w/nodejs/node.exe")
         if os.path.exists(p)), None)
    if not node:
        pytest.skip("node is not available to run the page's script")
    page = Path(__file__).resolve().parents[1] / "src" / "ui" / "web" / "static" / "reform.js"
    capture = {"key": "eapol:" + BSSID.lower(), "ssid": "LabNet", "bssid": BSSID,
               "type": "eapol", "crackable": False}

    done = subprocess.run([node, "-e", SELECT_ON_THE_PAGE, str(page), json.dumps(capture)],
                          capture_output=True, encoding="utf-8", timeout=60)

    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout == "\u201cLabNet\u201d " + NOTHING_TO_CRACK_FROM


def _crack(client, store: CaptureStore, wordlist, engine: str):
    return client.post("/api/crack/run", headers=TOKEN, json={
        "consent": True, "capture_key": store.all()[0].key, "wordlist": str(wordlist),
        "engine": engine})


@pytest.fixture
def wordlist(tmp_path):
    words = tmp_path / "words.txt"
    words.write_text("made-up-for-a-test\n", encoding="utf-8")
    return words


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("lines", [AFTER_A_HANDSHAKE, ON_ITS_OWN],
                         ids=["after a handshake", "on its own"])
def test_a_crack_of_a_capture_whose_board_named_a_share_is_refused_in_words_that_say_so(
        share_calls, wordlist, lines, engine):
    store = _ingested(CaptureStore(), *lines)
    client, socketio = _client(store)
    started: list = []
    socketio.start_background_task = lambda work, *args: started.append(work)

    answer = _crack(client, store, wordlist, engine)

    assert (answer.status_code, answer.get_json()) == (400, {"error": REFUSED})
    assert started == []
    assert share_calls == []


@pytest.mark.parametrize("engine", ["native", "hashcat"])
def test_a_capture_with_an_inline_line_is_crackable_and_cracked_from_that_line(
        share_calls, wordlist, monkeypatch, engine):
    from src.core import crack_pipeline

    store = _ingested(CaptureStore(), "handshake", "saved", "inline", "saved")
    inline = store.get("pmkid:" + BSSID.lower())
    assert (inline.hc22000_line, inline.pcap_path) == (LINE, BOARD_PATH)
    client, socketio = _client(store)
    socketio.emit = lambda *_args, **_kwargs: None
    handed: list[tuple[str, str, str]] = []
    stops: list[tuple] = []
    tools = {"hashcat": crack_pipeline.ToolStatus("hashcat", path="hashcat-stand-in")}

    class Tool:
        terminated = False

        def terminate(self):
            self.terminated = True

    def engine_given(name):
        def run(capture, words, _on_line, **given):
            with open(capture, encoding="utf-8") as staged:
                handed.append((name, staged.read().strip(), words))
            # What the engine is handed to stop: the tool it starts, or the flag it asks.
            tool = Tool()
            if "on_proc" in given:
                given["on_proc"](tool)
            should_stop = given.get("should_stop", lambda: None)
            before = should_stop()
            client.post("/api/crack/stop", headers=TOKEN)
            stops.append((sorted(given), given.get("bssid"), given.get("tools") is tools,
                          before, should_stop(), tool.terminated))
            return crack_pipeline.CrackResult(cracked=False, detail="key not in wordlist")
        return run

    for name in ("run_native", "run_aircrack", "run_hashcat", "convert_capture"):
        monkeypatch.setattr(crack_pipeline, name, engine_given(name))
    monkeypatch.setattr(crack_pipeline, "detect_tools", lambda: tools)
    started: list = []
    socketio.start_background_task = lambda work, *args: started.append((work, args))

    listed = client.get("/api/captures").get_json()["captures"]
    answer = client.post("/api/crack/run", headers=TOKEN, json={
        "consent": True, "capture_key": inline.key, "wordlist": str(wordlist),
        "engine": engine})
    for work, args in started:
        work(*args)

    assert {row["key"]: row["crackable"] for row in listed} == {
        inline.key: True, "eapol:" + BSSID.lower(): False}
    assert answer.status_code == 202
    assert handed == [({"native": "run_native", "hashcat": "run_hashcat"}[engine], LINE,
                       str(wordlist))]
    assert stops == [{
        "native": (["bssid", "should_stop"], BSSID, False, False, True, False),
        "hashcat": (["on_proc", "tools"], None, True, None, None, True)}[engine]]
    assert share_calls == []


@pytest.mark.parametrize("line, engines", [
    ("inline", "native or hashcat engine: they crack"),
    ("inline eapol", "hashcat engine: it cracks"),
], ids=["a PMKID line", "an EAPOL line"])
def test_aircrack_is_refused_for_a_capture_that_has_only_its_line_before_anything_is_written(
        share_calls, wordlist, monkeypatch, made_in, line, engines):
    """The real aircrack engine, up to the start of its tool, which is a stand-in."""
    from src.core import crack_pipeline

    store = _ingested(CaptureStore(), line)
    client, socketio = _client(store)
    said: list = []
    socketio.emit = lambda event, data, *_args, **_kwargs: said.append((event, data))
    tool_runs: list = []
    monkeypatch.setattr(crack_pipeline, "detect_tools", lambda: {
        crack_pipeline.AIRCRACK: crack_pipeline.ToolStatus(crack_pipeline.AIRCRACK,
                                                           path="aircrack-ng-stand-in")})
    monkeypatch.setattr(crack_pipeline, "_run_tool", lambda argv, *_args, **_kwargs: (
        tool_runs.append(argv) or crack_pipeline.tool_process.CaptureResult(
            0, "1/1 keys tested", "", True)))
    started: list = []
    socketio.start_background_task = lambda work, *args: started.append((work, args))

    answer = _crack(client, store, wordlist, "aircrack")
    made = list(made_in.iterdir())
    for work, args in started:
        work(*args)

    assert (answer.status_code, answer.get_json()) == (400, {"error": (
        "The aircrack engine reads a capture file, and this capture has only its hash line. "
        f"Choose the {engines} from the line.")})
    assert (made, started, tool_runs, said) == ([], [], [], [])
    assert share_calls == []


def test_the_engines_the_refusal_names_are_the_ones_the_pipeline_says_crack_the_line(
        wordlist, monkeypatch):
    from src.core import crack_pipeline

    store = _ingested(CaptureStore(), "inline")
    client, _socketio = _client(store)
    monkeypatch.setattr(crack_pipeline, "engines_for_hashline", lambda _line: ("hashcat",))

    answer = _crack(client, store, wordlist, "aircrack")

    assert answer.get_json()["error"].endswith(
        "Choose the hashcat engine: it cracks from the line.")
