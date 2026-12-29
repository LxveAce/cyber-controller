"""The native engine reads synthetic captures in place. no_real_tool fails the test if an
external program would run. Events control background work. Timeouts only catch hangs."""
from __future__ import annotations

import builtins
import logging
import os
import tempfile
import threading

import pytest

pytest.importorskip("flask")

from flask.wrappers import Request

from src.core import crack_pipeline, local_paths, tool_process
from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.lifecycle import ScopeClosedError
from src.models.capture import CaptureRecord
from src.ui.web import crack_file_api, server_lifecycle
from src.ui.web.app import create_app
from tests import capture_vectors as vectors
from tests.test_a_path_in_a_request_is_on_this_computer import judged_on_this_computer

HEADERS = {"X-CSRF-Token": "tok"}
AP, STA = bytes.fromhex("02aabbccdd01"), bytes.fromhex("02aabbccdd02")
PASSPHRASE = vectors.PASSPHRASE.decode()
TOOLS = {name: crack_pipeline.ToolStatus(name, path=f"{name}-stand-in")
         for name in (crack_pipeline.CONVERTER, crack_pipeline.HASHCAT, crack_pipeline.AIRCRACK)}
CONSENT = "per-run authorized-use consent is required"


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


@pytest.fixture(autouse=True)
def no_real_tool(monkeypatch):
    monkeypatch.setattr(crack_pipeline, "detect_tools",
                        lambda: pytest.fail("the real tools were looked for and asked"))
    monkeypatch.setattr(tool_process, "capture",
                        lambda *a, **k: pytest.fail("a real tool was started"))


@pytest.fixture
def scratch(monkeypatch, tmp_path):
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


class Records:
    def __init__(self):
        self.made = []

    def record(self, action, details):
        self.made.append((action, details))


class Rig:
    """The app, a signed-in client and its socket. Work the app starts runs in the request,
    or on a thread of its own with ``threads=True``."""

    def __init__(self, monkeypatch, store=None, threads=False, **options):
        self.records = Records()
        self.store = store if store is not None else CaptureStore()
        self.app, self.socketio = create_app(
            DeviceManager(), FlashEngine(), EventBus(), TargetPool(), audit=self.records,
            capture_store=self.store, **options)
        self.threads, self.started, self.work, self.closed = threads, [], [], False
        monkeypatch.setattr(self.socketio, "start_background_task", self._start)
        self.client = self.app.test_client()
        with self.client.session_transaction() as sess:
            sess["authenticated"] = True
            sess["cred_gen"] = self.app.extensions["cc_web_credentials"].generation
            sess["csrf"] = "tok"
            sess["user"] = "admin"
        self.socket = self.socketio.test_client(self.app, flask_test_client=self.client,
                                                auth={"csrf": "tok"})

    def _start(self, target, *args, **how):
        self.started.append(target)
        if not self.threads:
            return target(*args, **how)
        thread = threading.Thread(target=target, args=args, kwargs=how, daemon=True)
        thread.start()
        self.work.append(thread)
        return thread

    def crack(self, data, **how):
        return self.client.post("/api/crack/file", json=data, headers=HEADERS, **how)

    def received(self):
        got = self.socket.get_received()
        return ([e["args"][0]["line"] for e in got if e["name"] == "crack_log"],
                [e["args"][0] for e in got if e["name"] == "crack_done"])

    def begin_close(self):
        self.closed = True
        self.app.extensions["cc_begin_close"]()

    def join(self):
        for thread in self.work:
            thread.join(30)
            assert not thread.is_alive(), "the work did not end"


def running(rig) -> list:
    return [entry.label for entry in rig.app.extensions["cc_runtime_work"].snapshot()]


@pytest.fixture
def rigs(monkeypatch):
    made = []

    def make(**options):
        rig = Rig(monkeypatch, **options)
        made.append(rig)
        return rig

    yield make
    for rig in made:
        rig.join()
        if not rig.closed:
            rig.begin_close()
        rig.app.extensions["cc_finish_close"]()


def asked_for(path, wordlist, engine="native", consent=True) -> dict:
    return {"consent": consent, "path": str(path), "wordlist": str(wordlist), "engine": engine}


def capture(tmp_path, *, name=b"Lab net", passphrase=vectors.PASSPHRASE, file="own.pcap"):
    net = vectors.Network(ap=AP, sta=STA, name=name, passphrase=passphrase)
    path = tmp_path / file
    path.write_bytes(vectors.pcap([net]).data)
    return path


def wordlist(tmp_path, *lines, file="words.txt"):
    path = tmp_path / file
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    return path


def saved_capture(name="Lab net") -> CaptureStore:
    net = vectors.Network(ap=AP, sta=STA, name=name.encode(), passphrase=vectors.PASSPHRASE)
    store = CaptureStore()
    store.add(CaptureRecord(bssid="02:aa:bb:cc:dd:01", ssid=name, capture_type="pmkid",
                            device_source="board", hc22000_line=vectors.hc22000_lines([net])[0]))
    return store


def test_a_file_of_ones_own_is_cracked_by_its_path(rigs, tmp_path):
    rig = rigs(store=saved_capture())
    path = capture(tmp_path)
    before = path.read_bytes()
    words = wordlist(tmp_path, "not the passphrase", PASSPHRASE)

    answer = rig.crack(asked_for(path, words))

    assert answer.status_code == 202 and answer.get_json() == {"started": True}
    lines, (done,) = rig.received()
    assert done["cracked"] is True and done["key"] == ""
    assert done["password"] == PASSPHRASE and done["ssid"] == "Lab net"
    assert lines[0] == "[consent affirmed] own.pcap · words.txt · engine=native"
    assert f"RECOVERED -> Lab net: {PASSPHRASE}" in lines
    (record,) = rig.store.all()
    assert record.crack_status != "cracked" and record.password == ""
    assert path.read_bytes() == before


def full(text: str) -> bool:
    return text.startswith("/") or (len(text) > 2 and text[1] == ":" and text[2] in "\\/")


@pytest.fixture
def asked(monkeypatch):
    """Stand-ins for the calls through which the route asks the file system about a path. A
    path of a shape under test (two separators at its start, a device name in a part, or not
    full) is recorded and never handed to the real call."""
    seen = []

    def standing_in(real, answer):
        def call(path, *args, **kwargs):
            if isinstance(path, (str, bytes, os.PathLike)):
                text = os.fsdecode(path)
                if not (judged_on_this_computer(text) and full(text)):
                    seen.append(text)
                    return answer()
            return real(path, *args, **kwargs)
        return call

    def raise_os_error():
        raise OSError(5, "stand-in: not asked")

    monkeypatch.setattr(os.path, "isfile", standing_in(os.path.isfile, lambda: False))
    monkeypatch.setattr(os.path, "getsize", standing_in(os.path.getsize, raise_os_error))
    monkeypatch.setattr(os, "stat", standing_in(os.stat, raise_os_error))
    monkeypatch.setattr(builtins, "open", standing_in(builtins.open, raise_os_error))
    return seen


BS = "\\"
NOT_HERE = [BS + BS + "198.51.100.9" + BS + "share" + BS + "c.pcap",
            "//198.51.100.9/share/c.pcap",
            "/" + BS + "198.51.100.9" + BS + "share" + BS + "c.pcap",
            BS + BS + "." + BS + "COM3",
            "c.pcap"]


@pytest.mark.parametrize("consent", [None, "true", 1, False])
def test_nothing_is_asked_before_consent(rigs, asked, tmp_path, consent):
    rig = rigs()
    data = asked_for(BS + BS + "198.51.100.9" + BS + "share" + BS + "c.pcap",
                     tmp_path / "COM3", consent=consent)
    if consent is None:
        del data["consent"]

    answer = rig.crack(data)

    assert answer.status_code == 403 and answer.get_json() == {"error": CONSENT}
    assert asked == [] and rig.started == []


def devices(tmp_path):
    return [str(tmp_path / "COM3"), str(tmp_path / "nul.pcap"),
            str(tmp_path / "LPT1" / "c.pcap")]


def test_a_capture_off_this_computer_is_refused_before_it_is_asked(rigs, asked, tmp_path):
    rig = rigs()
    words = wordlist(tmp_path, PASSPHRASE)
    for path in NOT_HERE + devices(tmp_path):
        answer = rig.crack(asked_for(path, words))
        assert answer.status_code == 400, path
        assert answer.get_json() == {"error": local_paths.refusal(path)}, path
    assert asked == [] and rig.started == []


def test_a_wordlist_off_this_computer_is_refused_before_it_is_asked(rigs, asked, tmp_path):
    rig = rigs()
    path = capture(tmp_path)
    for words in NOT_HERE + devices(tmp_path):
        answer = rig.crack(asked_for(path, words))
        assert answer.status_code == 400, words
        assert answer.get_json() == {"error": local_paths.refusal(words)}, words
    assert asked == [] and rig.started == []


def refused_words(call, *args) -> str:
    with pytest.raises(ValueError) as refused:
        call(*args)
    return str(refused.value)


def test_an_input_the_engine_cannot_read_starts_nothing(rigs, scratch, tmp_path):
    rig = rigs()
    pcap = capture(tmp_path)
    hashes = tmp_path / "own.hc22000"
    hashes.write_text("WPA*01*00\n", encoding="utf-8")
    text = tmp_path / "own.txt"
    text.write_text("not a capture", encoding="utf-8")
    missing = tmp_path / "missing.pcap"
    words = wordlist(tmp_path, PASSPHRASE)
    empty = wordlist(tmp_path, file="empty.txt")
    check, lists = crack_pipeline.validate_crack_input, crack_pipeline.validate_wordlist
    cases = [
        (asked_for(hashes, words, "aircrack"), refused_words(check, str(hashes), "aircrack")),
        (asked_for(missing, words), refused_words(check, str(missing), "native")),
        (asked_for(text, words), refused_words(check, str(text), "native")),
        (asked_for(pcap, words, "brute"), "Choose the native, hashcat or aircrack engine."),
        (asked_for(pcap, empty), refused_words(lists, str(empty))),
        ({"consent": True, "path": str(pcap)}, refused_words(lists, "")),
    ]
    for data, words_said in cases:
        answer = rig.crack(data)
        assert answer.status_code == 400, data
        assert answer.get_json() == {"error": words_said}, data
    assert rig.started == [] and list(scratch.iterdir()) == []
    assert rig.crack(asked_for(pcap, words)).status_code == 202


def test_an_engine_named_in_other_letters_is_the_engine(rigs, tmp_path):
    rig = rigs()
    answer = rig.crack(asked_for(capture(tmp_path), wordlist(tmp_path, PASSPHRASE), " Native "))
    assert answer.status_code == 202
    lines, (done,) = rig.received()
    assert lines[0].endswith("engine=native") and done["cracked"] is True


@pytest.fixture
def installed(tmp_path, monkeypatch):
    folder = tmp_path / "wordlists"
    folder.mkdir()
    monkeypatch.setenv("CC_WORDLIST_DIR", str(folder))
    path = folder / "list.txt"
    path.write_text(PASSPHRASE + "\n", encoding="utf-8")
    return path


@pytest.fixture
def held(monkeypatch):
    """The native engine held until the test lets it go."""
    entered, release = threading.Event(), threading.Event()

    def run_native(capture, wordlist, on_line, bssid="", should_stop=None):
        entered.set()
        assert release.wait(30), "the test never let the crack go"
        return crack_pipeline.CrackResult(detail="let go")

    monkeypatch.setattr(crack_pipeline, "run_native", run_native)
    return entered, release


def test_a_saved_crack_and_a_file_crack_are_one_at_a_time(rigs, held, installed, tmp_path):
    entered, release = held
    store = saved_capture()
    rig = rigs(store=store, threads=True)
    path = capture(tmp_path)
    key = store.all()[0].key
    saved = {"consent": True, "capture_key": key, "wordlist": str(installed)}

    assert rig.crack(asked_for(path, installed)).status_code == 202
    assert entered.wait(30)
    try:
        assert rig.client.post("/api/crack/run", json=saved, headers=HEADERS).status_code == 409
        assert rig.crack(asked_for(path, installed)).status_code == 409
        deleted = rig.client.delete("/api/wordlists/list.txt", headers=HEADERS)
        assert deleted.status_code == 409 and installed.exists()
    finally:
        release.set()
        rig.join()

    entered.clear()
    release.clear()
    assert rig.client.post("/api/crack/run", json=saved, headers=HEADERS).status_code == 202
    assert entered.wait(30)
    try:
        assert rig.crack(asked_for(path, installed)).status_code == 409
    finally:
        release.set()
        rig.join()
    assert rig.crack(asked_for(path, installed)).status_code == 202
    rig.join()
    _lines, done = rig.received()
    assert [event["key"] for event in done] == ["", key, ""]


class Then:
    """The start lock, after which *then* is called each time it is let go."""

    def __init__(self, lock, then):
        self.lock, self.then = lock, then

    def __enter__(self):
        self.lock.acquire()
        return self

    def __exit__(self, *_error):
        self.lock.release()
        self.then()


@pytest.fixture
def owned(monkeypatch):
    """The crack owner the route is handed, and a place for what is done each time the route
    lets its start lock go."""
    seen = {"then": lambda: None}
    register = crack_file_api.register

    def registering(*args, owner, start_lock, **kwargs):
        seen["owner"] = owner
        register(*args, owner=owner, start_lock=Then(start_lock, lambda: seen["then"]()),
                 **kwargs)

    monkeypatch.setattr(crack_file_api, "register", registering)
    return seen


IDLE = {"busy": False, "stop": False, "handle": None, "key": "", "wordlist": ""}


def test_a_close_right_after_a_start_is_let_go_waits_for_its_crack(rigs, owned, monkeypatch,
                                                                    tmp_path):
    rig = rigs(threads=True)
    tracker = rig.app.extensions["cc_runtime_work"]
    closed = []

    def close():
        rig.begin_close()
        try:
            tracker.close(0)
        except TimeoutError as still:
            closed.append(str(still))
        else:
            closed.append("nothing to wait for")

    def close_on_another_thread():
        owned["then"] = lambda: None
        closing = threading.Thread(target=close, daemon=True)
        closing.start()
        closing.join(30)
        assert not closing.is_alive(), "the close did not end"

    def crack_file(capture, wordlist, engine, on_line, *, should_stop=None, on_proc=None):
        return crack_pipeline.CrackResult(detail=f"asked to stop: {should_stop()}")

    monkeypatch.setattr(crack_pipeline, "crack_file", crack_file)
    owned["then"] = close_on_another_thread
    data = asked_for(capture(tmp_path), wordlist(tmp_path, PASSPHRASE))

    answer = rig.crack(data)

    assert answer.status_code == 202 and answer.get_json() == {"started": True}
    assert closed == ["still running after the close wait: crack"]
    rig.join()
    _lines, (done,) = rig.received()
    assert done["detail"] == "asked to stop: True"
    assert owned["owner"] == {**IDLE, "stop": True} and running(rig) == []
    assert rig.crack(data).status_code == 503


def test_a_reservation_that_fails_leaves_the_crack_free(rigs, owned, monkeypatch, tmp_path):
    reserve = server_lifecycle.WorkTracker.reserve
    failures = [RuntimeError("the tracker failed")]

    def failing_once(tracker, label="work", **how):
        if label == "crack" and failures:
            raise failures.pop()
        return reserve(tracker, label, **how)

    monkeypatch.setattr(server_lifecycle.WorkTracker, "reserve", failing_once)
    rig = rigs()
    data = asked_for(capture(tmp_path), wordlist(tmp_path, PASSPHRASE))

    answer = rig.crack(data)

    assert owned["owner"] == IDLE and running(rig) == [] and rig.started == []
    assert answer.status_code == 500
    assert answer.get_json() == {
        "error": "The crack could not be started, so nothing was cracked. Start it again."}
    assert rig.received() == ([], [])
    assert rig.crack(data).status_code == 202
    _lines, (done,) = rig.received()
    assert done["cracked"] is True


def test_a_reservation_refused_for_the_close_is_the_closing_answer(rigs, owned, monkeypatch,
                                                                    tmp_path):
    reserve = server_lifecycle.WorkTracker.reserve

    def closed(tracker, label="work", **how):
        if label == "crack":
            raise ScopeClosedError("web runtime is closing")
        return reserve(tracker, label, **how)

    monkeypatch.setattr(server_lifecycle.WorkTracker, "reserve", closed)
    rig = rigs()

    answer = rig.crack(asked_for(capture(tmp_path), wordlist(tmp_path, PASSPHRASE)))

    assert answer.status_code == 503
    assert answer.get_json() == {"error": "Cyber Controller is closing, so this was not started."}
    assert owned["owner"] == IDLE and rig.started == []


def test_a_request_admitted_before_the_close_began_starts_no_crack(rigs, monkeypatch,
                                                                    tmp_path):
    rig = rigs()
    check = crack_pipeline.validate_wordlist

    def close_begins_meanwhile(path):
        rig.begin_close()
        return check(path)

    monkeypatch.setattr(crack_pipeline, "validate_wordlist", close_begins_meanwhile)
    answer = rig.crack(asked_for(capture(tmp_path), wordlist(tmp_path, PASSPHRASE)))
    assert answer.status_code == 503
    assert answer.get_json() == {"error": "Cyber Controller is closing, so this was not started."}
    assert rig.started == []
    assert "crack" not in running(rig)


@pytest.mark.parametrize("action", ["stop", "close"])
def test_stop_and_close_reach_a_file_crack(rigs, scratch, monkeypatch, tmp_path, action):
    rig = rigs(threads=True)
    registered, release = threading.Event(), threading.Event()
    handles, started_with = [], []

    def convert_capture(capture, out, on_line, tools=None, on_proc=None):
        handle = tool_process.CaptureHandle()
        handles.append(handle)
        on_proc(handle)
        registered.set()
        assert release.wait(30), "the test never let the converter go"
        return 1

    def capture_stand_in(argv, *, whole, handle):
        started_with.append(handle.is_cancelled())
        return tool_process.CaptureResult(tool_process.CANCELLED, "", "", True)

    monkeypatch.setattr(crack_pipeline, "detect_tools", lambda: TOOLS)
    monkeypatch.setattr(crack_pipeline, "convert_capture", convert_capture)
    monkeypatch.setattr(tool_process, "capture", capture_stand_in)
    words = wordlist(tmp_path, PASSPHRASE)

    assert rig.crack(asked_for(capture(tmp_path), words, "hashcat")).status_code == 202
    try:
        assert registered.wait(30)
        assert "crack" in running(rig)
        if action == "stop":
            stopped = rig.client.post("/api/crack/stop", json={}, headers=HEADERS)
            assert stopped.status_code == 200
        else:
            rig.begin_close()
        assert handles[0].is_cancelled()
    finally:
        release.set()
        rig.join()

    assert started_with == [True], "a stage after Stop was handed a handle not yet cancelled"
    _lines, (done,) = rig.received()
    assert done["cracked"] is False and done["key"] == ""
    assert "exhausted" not in done["detail"] and "not in wordlist" not in done["detail"]
    assert list(scratch.iterdir()) == []
    assert "crack" not in running(rig)


WRITES_A_KEY = b"x\r\nRECOVERED -> home: hunter22"
WRITES_AN_END = b"[done] key not in wordlist"


@pytest.mark.parametrize("name", [WRITES_A_KEY, WRITES_AN_END])
def test_a_network_name_in_the_capture_sets_nothing(rigs, tmp_path, caplog, name):
    rig = rigs()
    path = capture(tmp_path, name=name, passphrase=b"a passphrase not in the list")
    words = wordlist(tmp_path, "not the passphrase", PASSPHRASE)

    with caplog.at_level(logging.DEBUG):
        assert rig.crack(asked_for(path, words)).status_code == 202
    lines, (done,) = rig.received()

    assert done["cracked"] is False and done["key"] == ""
    assert not any(line.startswith("RECOVERED") for line in lines)
    assert lines[-1].startswith("[done] key not in wordlist (")
    assert all(name.decode() not in record.getMessage() for record in caplog.records)
    assert rig.crack(asked_for(path, words)).status_code == 202


def test_a_network_name_that_writes_a_key_is_shown_as_it_is_when_cracked(rigs, tmp_path):
    rig = rigs()
    path = capture(tmp_path, name=WRITES_A_KEY)

    assert rig.crack(asked_for(path, wordlist(tmp_path, PASSPHRASE))).status_code == 202
    lines, (done,) = rig.received()

    assert done["cracked"] is True and done["ssid"] == WRITES_A_KEY.decode()
    assert [line for line in lines if line.startswith("RECOVERED")] == [
        f"RECOVERED -> {WRITES_A_KEY.decode()}: {PASSPHRASE}"]


def test_an_engine_that_fails_ends_the_run_and_lets_the_next_start(rigs, monkeypatch, tmp_path):
    rig = rigs()

    def broken(*_args, **_kwargs):
        raise RuntimeError("hcxpcapngtool timed out converting the capture")

    monkeypatch.setattr(crack_pipeline, "crack_file", broken)
    path, words = capture(tmp_path), wordlist(tmp_path, PASSPHRASE)

    assert rig.crack(asked_for(path, words)).status_code == 202
    lines, (done,) = rig.received()
    assert lines[-1] == "[error] hcxpcapngtool timed out converting the capture"
    assert done == {"cracked": False, "key": "",
                    "detail": "hcxpcapngtool timed out converting the capture"}
    assert rig.crack(asked_for(path, words)).status_code == 202


ONLY_HERE = ("A capture file is cracked by its path only at this computer: in the app's own "
             "window, or in a browser on it. Nothing was read on this computer. A capture in "
             "Captured Handshakes can still be cracked from this device.")
FORMS = {
    "forwarded": ({}, {"headers": {**HEADERS, "X-Forwarded-For": "198.51.100.9"}}),
    "behind a trusted proxy": ({"trusted_proxies": ["127.0.0.1"]}, {}),
    "from another device": ({}, {"environ_base": {"REMOTE_ADDR": "192.168.1.50"}}),
}


def noting(real, folder: str, seen: list):
    """*real*, which first notes every path of *folder* it is asked about."""
    def call(path, *args, **kwargs):
        if isinstance(path, (str, bytes, os.PathLike)) and folder in os.fsdecode(path):
            seen.append(os.fsdecode(path))
        return real(path, *args, **kwargs)
    return call


@pytest.mark.parametrize("form", sorted(FORMS))
def test_a_file_is_cracked_by_its_path_only_at_this_computer(rigs, tmp_path, form):
    options, how = FORMS[form]
    rig = rigs(**options)
    data = asked_for(capture(tmp_path), wordlist(tmp_path, PASSPHRASE))
    read = []
    with pytest.MonkeyPatch.context() as mp:
        for owner, name in ((os.path, "isfile"), (os.path, "getsize"), (os, "stat"),
                            (builtins, "open")):
            mp.setattr(owner, name, noting(getattr(owner, name), str(tmp_path), read))
        answer = rig.client.post("/api/crack/file", json=data, **{"headers": HEADERS, **how})

    assert answer.status_code == 403
    assert answer.get_json() == {"error": ONLY_HERE}
    # The app looks at its own gate before any request goes on, whatever the request names.
    asked = [path for path in read if path != str(tmp_path / "gate.json")]
    assert asked == [], "a file of this computer was asked about for a request made elsewhere"
    assert rig.started == [] and rig.records.made == []
    assert rig.received() == ([], [])


BODIES = {"not JSON": b"not json", "over the limit": b"x" * (256 * 1024 + 1), "empty": b"",
          "with the token in it": b'{"_csrf": "tok", "consent": true}'}


@pytest.fixture
def bodies_read(monkeypatch):
    """The paths of the requests whose body was read."""
    read = []
    get_data = Request.get_data

    def reading(request, *args, **kwargs):
        read.append(request.path)
        return get_data(request, *args, **kwargs)

    monkeypatch.setattr(Request, "get_data", reading)
    return read


@pytest.mark.parametrize("token", ["in the header", "only in the body"])
@pytest.mark.parametrize("body", sorted(BODIES))
def test_the_body_of_a_request_from_another_device_is_never_read(rigs, bodies_read, body, token):
    rig = rigs()
    headers = HEADERS if token == "in the header" else {}

    answer = rig.client.post("/api/crack/file", data=BODIES[body], headers=headers,
                             content_type="application/json",
                             environ_base={"REMOTE_ADDR": "198.51.100.9"})

    assert answer.status_code == 403
    assert bodies_read == []
    if token == "in the header":
        assert answer.get_json() == {"error": ONLY_HERE}
    assert rig.started == [] and rig.received() == ([], [])


def test_a_start_here_with_the_token_only_in_its_body_is_refused(rigs, bodies_read, tmp_path):
    rig = rigs()
    data = {"_csrf": "tok", **asked_for(capture(tmp_path), wordlist(tmp_path, PASSPHRASE))}

    answer = rig.client.post("/api/crack/file", json=data)

    assert answer.status_code == 403 and bodies_read == []
    assert rig.started == []
    assert rig.crack(data).status_code == 202


def socket_at(rig, address, host, **headers):
    """A signed-in socket of *rig*'s app whose handshake came from *address*, with *host* as its
    Host and *headers* besides."""
    client = rig.app.test_client()
    client.environ_base.update(REMOTE_ADDR=address, HTTP_HOST=host)
    with client.session_transaction(headers={"Host": host}) as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = rig.app.extensions["cc_web_credentials"].generation
        sess["csrf"] = "tok"
        sess["user"] = "admin"
    socket = rig.socketio.test_client(rig.app, flask_test_client=client, auth={"csrf": "tok"},
                                      headers={"Host": host, **headers})
    assert socket.is_connected()
    return socket


ELSEWHERE = {
    "from the network": ("198.51.100.9", "host.invalid", {}),
    "on loopback with another Host": ("127.0.0.1", "host.invalid", {}),
    "on loopback with a forwarded header": ("127.0.0.1", "localhost",
                                            {"X-Forwarded-For": "198.51.100.9"}),
}


def said(socket) -> list:
    return [(event["name"], event["args"][0]) for event in socket.get_received()]


def run_said(start: str, key: str) -> list:
    """What a native run of ``capture`` with ``words.txt`` says, begun with *start*."""
    return [
        ("crack_log", {"line": f"[consent affirmed] {start} · words.txt · engine=native"}),
        ("crack_log", {"line": "[native] 1 crackable PMKID/handshake(s) in this capture"}),
        ("crack_log", {"line": f"[native] KEY FOUND for Lab net: {PASSPHRASE}"}),
        ("crack_log", {"line": f"RECOVERED -> Lab net: {PASSPHRASE}"}),
        ("crack_done", {"cracked": True, "key": key, "ssid": "Lab net", "password": PASSPHRASE,
                        "password_hex": "", "detail": "key recovered (native)"}),
    ]


def saved_run_said(key: str, *, here: bool) -> list:
    """What a native run of the saved capture *key* says: its key only to a socket made at
    this computer, and to every socket that it began and how it ended."""
    told = run_said("Lab net", key)
    ended = ("crack_done", {"cracked": True, "key": key, "ssid": "Lab net"})
    return told[:-1] + [ended] if here else [told[0], ended]


def test_a_file_run_is_told_only_to_sockets_made_at_this_computer(rigs, tmp_path):
    store = saved_capture()
    rig = rigs(store=store)
    elsewhere = {name: socket_at(rig, address, host, **headers)
                 for name, (address, host, headers) in ELSEWHERE.items()}
    words = wordlist(tmp_path, PASSPHRASE)

    answer = rig.crack(asked_for(capture(tmp_path), words))

    assert answer.status_code == 202 and answer.get_json() == {"started": True}
    assert said(rig.socket) == run_said("own.pcap", "")
    for name, socket in elsewhere.items():
        assert said(socket) == [], name

    key = store.all()[0].key
    saved = {"consent": True, "capture_key": key, "wordlist": str(words)}
    assert rig.client.post("/api/crack/run", json=saved, headers=HEADERS).status_code == 202
    for name, socket in {"made here": rig.socket, **elsewhere}.items():
        assert said(socket) == saved_run_said(key, here=name == "made here"), name
        assert socket.is_connected(), name
    assert store.get(key).password == PASSPHRASE


def test_behind_a_trusted_proxy_no_socket_is_told_a_file_run(rigs, tmp_path):
    store = saved_capture()
    rig = rigs(store=store, trusted_proxies=["127.0.0.1"])
    words = wordlist(tmp_path, PASSPHRASE)

    rig.socketio.emit("crack_log", {"line": "a file run"}, to=crack_file_api.HERE)
    assert said(rig.socket) == []

    key = store.all()[0].key
    saved = {"consent": True, "capture_key": key, "wordlist": str(words)}
    assert rig.client.post("/api/crack/run", json=saved, headers=HEADERS).status_code == 202
    assert said(rig.socket) == saved_run_said(key, here=False)


def test_a_socket_that_connects_during_a_file_run_is_told_the_rest_only_if_made_here(
        rigs, monkeypatch, tmp_path):
    rig = rigs(threads=True)
    entered, release = threading.Event(), threading.Event()

    def crack_file(capture, wordlist, engine, on_line, *, should_stop=None, on_proc=None):
        on_line("before")
        entered.set()
        assert release.wait(30), "the test never let the crack go"
        on_line("after")
        return crack_pipeline.CrackResult(detail="let go")

    monkeypatch.setattr(crack_pipeline, "crack_file", crack_file)
    data = asked_for(capture(tmp_path), wordlist(tmp_path, PASSPHRASE))
    assert rig.crack(data).status_code == 202
    try:
        assert entered.wait(30)
        here = socket_at(rig, "127.0.0.1", "localhost")
        network = socket_at(rig, "198.51.100.9", "host.invalid")
    finally:
        release.set()
        rig.join()

    rest = [("crack_log", {"line": "after"}), ("crack_log", {"line": "[done] let go"}),
            ("crack_done", {"cracked": False, "key": "", "detail": "let go"})]
    assert said(here) == rest
    assert said(network) == []
    assert said(rig.socket)[1:] == [("crack_log", {"line": "before"}), *rest]


@pytest.mark.parametrize("data", [[], "consent", 7])
def test_a_body_that_is_no_object_is_refused_for_its_consent(rigs, data):
    rig = rigs()
    answer = rig.client.post("/api/crack/file", json=data, headers=HEADERS)
    assert answer.status_code == 403 and answer.get_json() == {"error": CONSENT}
    assert rig.started == []


def test_blanks_around_the_paths_and_an_engine_left_out_or_empty_are_taken(rigs, tmp_path):
    rig = rigs()
    path, words = capture(tmp_path), wordlist(tmp_path, PASSPHRASE)
    for data in ({"consent": True, "path": f"  {path} ", "wordlist": f" {words}  "},
                 {"consent": True, "path": str(path), "wordlist": str(words), "engine": ""},
                 {"consent": True, "path": str(path), "wordlist": str(words), "engine": "  "}):
        answer = rig.crack(data)
        assert answer.status_code == 202, (data, answer.get_json())
        lines, (done,) = rig.received()
        assert lines[0] == "[consent affirmed] own.pcap · words.txt · engine=native"
        assert done["cracked"] is True


def test_a_second_crack_is_told_one_is_running(rigs, held, tmp_path):
    entered, release = held
    rig = rigs(threads=True)
    path, words = capture(tmp_path), wordlist(tmp_path, PASSPHRASE)
    assert rig.crack(asked_for(path, words)).status_code == 202
    assert entered.wait(30)
    try:
        second = rig.crack(asked_for(path, words))
        assert second.status_code == 409
        assert second.get_json() == {"error": "a crack is already running"}
    finally:
        release.set()
        rig.join()


def test_the_list_a_run_read_is_let_go_when_it_ends(rigs, installed, tmp_path):
    rig = rigs()
    assert rig.crack(asked_for(capture(tmp_path), installed)).status_code == 202
    assert rig.client.delete("/api/wordlists/list.txt", headers=HEADERS).status_code == 200
    assert not installed.exists()


def test_stop_reaches_the_native_engine_of_a_file(rigs, monkeypatch, tmp_path):
    rig = rigs(threads=True)
    entered, release = threading.Event(), threading.Event()

    def crack_file(capture, wordlist, engine, on_line, *, should_stop=None, on_proc=None):
        entered.set()
        assert release.wait(30), "the test never let the crack go"
        return crack_pipeline.CrackResult(detail=f"asked to stop: {should_stop()}")

    monkeypatch.setattr(crack_pipeline, "crack_file", crack_file)
    data = asked_for(capture(tmp_path), wordlist(tmp_path, PASSPHRASE))
    assert rig.crack(data).status_code == 202
    assert entered.wait(30)
    try:
        assert rig.client.post("/api/crack/stop", json={}, headers=HEADERS).status_code == 200
    finally:
        release.set()
        rig.join()
    _lines, (done,) = rig.received()
    assert done["detail"] == "asked to stop: True"


def test_a_stop_before_a_run_does_not_stop_it(rigs, monkeypatch, tmp_path):
    rig = rigs()

    def crack_file(capture, wordlist, engine, on_line, *, should_stop=None, on_proc=None):
        handle = tool_process.CaptureHandle()
        on_proc(handle)
        return crack_pipeline.CrackResult(
            detail=f"stop {should_stop()}, cancelled {handle.is_cancelled()}")

    monkeypatch.setattr(crack_pipeline, "crack_file", crack_file)
    assert rig.client.post("/api/crack/stop", json={}, headers=HEADERS).status_code == 200
    data = asked_for(capture(tmp_path), wordlist(tmp_path, PASSPHRASE))
    assert rig.crack(data).status_code == 202
    _lines, (done,) = rig.received()
    assert done["detail"] == "stop False, cancelled False"


def test_a_key_is_said_with_its_network_or_its_address_and_as_bytes_when_not_text(
        rigs, monkeypatch, tmp_path):
    rig = rigs()
    found = iter([
        crack_pipeline.CrackResult(cracked=True, bssid="02:aa:bb:cc:dd:01", password="pa]s w0rd",
                                   detail="key recovered"),
        crack_pipeline.CrackResult(cracked=True, ssid="Lab net", password="",
                                   password_hex="c328706173737730", detail="key recovered"),
    ])
    monkeypatch.setattr(crack_pipeline, "crack_file", lambda *a, **k: next(found))
    path, words = capture(tmp_path), wordlist(tmp_path, PASSPHRASE)

    assert rig.crack(asked_for(path, words, "aircrack")).status_code == 202
    lines, (done,) = rig.received()
    assert lines[-1] == "RECOVERED -> 02:aa:bb:cc:dd:01: pa]s w0rd"
    assert done == {"cracked": True, "key": "", "ssid": "", "password": "pa]s w0rd",
                    "password_hex": "", "detail": "key recovered"}

    assert rig.crack(asked_for(path, words)).status_code == 202
    lines, (done,) = rig.received()
    assert lines[-1] == "RECOVERED -> Lab net: not text, bytes in hex: c328706173737730"
    assert done == {"cracked": True, "key": "", "ssid": "Lab net", "password": "",
                    "password_hex": "c328706173737730", "detail": "key recovered"}


def test_a_found_key_reaches_the_run_s_log_and_its_end_and_nothing_else(rigs, tmp_path, caplog):
    rig = rigs(store=saved_capture())
    path, words = capture(tmp_path), wordlist(tmp_path, PASSPHRASE)

    with caplog.at_level(logging.DEBUG):
        answer = rig.crack(asked_for(path, words))
    lines, (done,) = rig.received()

    assert done["password"] == PASSPHRASE
    assert any(PASSPHRASE in line for line in lines)
    assert PASSPHRASE not in answer.get_data(as_text=True)
    assert all(PASSPHRASE not in record.getMessage() for record in caplog.records)
    assert all(PASSPHRASE not in repr(details) for _action, details in rig.records.made)
    assert all(PASSPHRASE not in repr(vars(record)) for record in rig.store.all())
    assert PASSPHRASE not in rig.client.get("/api/captures").get_data(as_text=True)


def test_a_start_writes_one_record_with_the_names_and_no_path_or_key(rigs, tmp_path):
    rig = rigs()
    folder = tmp_path / "a folder of mine"
    folder.mkdir()
    path = capture(folder, file="private-capture.pcap")
    words = wordlist(folder, PASSPHRASE, file="private-words.txt")

    assert rig.crack(asked_for(path, words, " Native ")).status_code == 202
    _lines, (done,) = rig.received()

    assert done["password"] == PASSPHRASE
    assert rig.records.made == [("crack_file_run", {
        "ip": "127.0.0.1", "user": "admin", "capture": "private-capture.pcap",
        "wordlist": "private-words.txt", "engine": "native"})]
    assert str(folder) not in repr(rig.records.made)


def test_a_start_that_is_refused_writes_no_record(rigs, held, tmp_path):
    entered, release = held
    rig = rigs(threads=True)
    path, words = capture(tmp_path), wordlist(tmp_path, PASSPHRASE)
    refused = [asked_for(path, words, consent="true"), asked_for(path, words, engine="brute"),
               asked_for(path, tmp_path / "missing.txt"), asked_for("own.pcap", words)]
    for data in refused:
        assert rig.crack(data).status_code in (400, 403), data
    assert rig.records.made == []

    assert rig.crack(asked_for(path, words)).status_code == 202
    assert entered.wait(30)
    try:
        assert rig.crack(asked_for(path, words)).status_code == 409
    finally:
        release.set()
        rig.join()
    assert [action for action, _details in rig.records.made] == ["crack_file_run"]
