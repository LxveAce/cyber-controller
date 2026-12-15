"""The route requires explicit consent before starting any work."""
from __future__ import annotations

import threading
import time

import pytest

pytest.importorskip("flask")

from src.core import native_crack as nc
from src.core.capture_store import CaptureStore
from src.core.cross_comm import EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.models.capture import CaptureRecord
from src.security.web_auth import new_csrf_token
from src.ui.web.app import create_app


@pytest.fixture(autouse=True)
def _creds(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")


def _app(store):
    return create_app(DeviceManager(), FlashEngine(), EventBus(), TargetPool(), capture_store=store)


def _http(app):
    c = app.test_client()
    token = new_csrf_token()
    with c.session_transaction() as sess:
        sess["authenticated"] = True
        sess["cred_gen"] = c.application.extensions["cc_web_credentials"].generation
        sess["csrf"] = token
    return c, token


def _pmkid_line(pw: str, essid: str = "netbyte") -> str:
    ap = bytes.fromhex("fc690c158264")
    sta = bytes.fromhex("f4747f87f9f4")
    pmkid = nc.compute_pmkid(nc.pmk(pw, essid), ap, sta)
    return f"WPA*01*{pmkid.hex()}*{ap.hex()}*{sta.hex()}*{essid.encode().hex()}***"


def _store_with_pmkid(pw: str):
    store = CaptureStore()
    store.add(CaptureRecord(bssid="fc:69:0c:15:82:64", ssid="netbyte", capture_type="pmkid",
                            device_source="COM4", hc22000_line=_pmkid_line(pw)))
    return store


def test_run_refused_without_consent(tmp_path):
    store = _store_with_pmkid("password1")
    c, token = _http(_app(store)[0])
    key = store.all()[0].key
    wl = tmp_path / "w.txt"; wl.write_text("password1\n", encoding="utf-8")
    for body in ({"capture_key": key, "wordlist": str(wl)},
                 {"consent": False, "capture_key": key, "wordlist": str(wl)},
                 {"consent": "true", "capture_key": key, "wordlist": str(wl)}):
        r = c.post("/api/crack/run", json=body, headers={"X-CSRF-Token": token})
        assert r.status_code == 403, body
        assert "consent" in r.get_json()["error"].lower()


def test_run_requires_csrf(tmp_path, monkeypatch):
    from src.core import crack_pipeline

    store = _store_with_pmkid("password1")
    app, socketio = _app(store)
    c, _t = _http(app)
    wordlist = tmp_path / "words.txt"
    wordlist.write_text("guess\n", encoding="utf-8")
    started = []
    monkeypatch.setattr(crack_pipeline, "run_native", lambda *args, **kwargs:
                        crack_pipeline.CrackResult(detail="stand-in"))
    monkeypatch.setattr(socketio, "start_background_task",
                        lambda target: (started.append(True), target()))

    r = c.post("/api/crack/run", json={"consent": True,
                                       "capture_key": store.all()[0].key,
                                       "wordlist": str(wordlist)})
    assert r.status_code == 403, f"POST /api/crack/run answered {r.status_code} without a token"
    assert started == [], "POST /api/crack/run started without a token"


def test_run_token_guard_removal_is_seen(tmp_path, monkeypatch):
    made = create_app

    def without_token(*args, **kwargs):
        app, socketio = made(*args, **kwargs)
        rule = next(rule for rule in app.url_map.iter_rules()
                    if rule.rule == "/api/crack/run" and "POST" in rule.methods)
        layer = app.view_functions[rule.endpoint]
        while getattr(layer, "__wrapped__", None) is not None:
            under = layer.__wrapped__
            if "requires_csrf" in under.__code__.co_qualname:
                for cell in layer.__closure__ or ():
                    if cell.cell_contents is under:
                        cell.cell_contents = under.__wrapped__
                        return app, socketio
            layer = under
        raise AssertionError("POST /api/crack/run has no token layer to remove")

    monkeypatch.setitem(globals(), "create_app", without_token)
    with pytest.raises(AssertionError, match="POST /api/crack/run answered 202 without a token"):
        test_run_requires_csrf(tmp_path, monkeypatch)


def test_run_rejects_unknown_capture_and_bad_wordlist(tmp_path):
    store = _store_with_pmkid("password1")
    c, token = _http(_app(store)[0])
    key = store.all()[0].key
    r1 = c.post("/api/crack/run", json={"consent": True, "capture_key": "nope", "wordlist": "x"},
                headers={"X-CSRF-Token": token})
    assert r1.status_code == 400
    r2 = c.post("/api/crack/run", json={"consent": True, "capture_key": key, "wordlist": str(tmp_path / "missing.txt")},
                headers={"X-CSRF-Token": token})
    assert r2.status_code == 400


def test_run_rejects_uncrackable_capture(tmp_path):
    store = CaptureStore()
    store.add(CaptureRecord(bssid="11:22:33:44:55:66", ssid="OnDevice", capture_type="eapol",
                            pcap_path="/sd/not-local.pcap"))
    c, token = _http(_app(store)[0])
    key = store.all()[0].key
    wl = tmp_path / "w.txt"; wl.write_text("x\n", encoding="utf-8")
    r = c.post("/api/crack/run", json={"consent": True, "capture_key": key, "wordlist": str(wl)},
               headers={"X-CSRF-Token": token})
    assert r.status_code == 400
    assert r.get_json()["error"] == ("This capture has nothing this app can crack from. If the "
                                     "board saved a file for it, that file is on the board.")


def test_stop_endpoint():
    c, token = _http(_app(CaptureStore())[0])
    r = c.post("/api/crack/stop", json={}, headers={"X-CSRF-Token": token})
    assert r.status_code == 200
    assert r.get_json()["stopping"] is True


@pytest.mark.parametrize("action", ["stop", "close"])
def test_stop_cancels_the_owned_tool_handle(tmp_path, monkeypatch, action):
    from src.core import crack_pipeline, tool_process

    store = _store_with_pmkid("password1")
    app, _socketio = _app(store)
    c, token = _http(app)
    key = store.all()[0].key
    wl = tmp_path / "words.txt"
    wl.write_text("example\n", encoding="utf-8")
    registered, release, done = threading.Event(), threading.Event(), threading.Event()
    handles = []

    def run_hashcat(_hash_file, _wordlist, _on_line, tools=None, on_proc=None):
        handle = tool_process.CaptureHandle()
        handles.append(handle)
        on_proc(handle)
        registered.set()
        release.wait(30)
        late = tool_process.CaptureHandle()
        handles.append(late)
        on_proc(late)
        done.set()
        return crack_pipeline.CrackResult(detail="stopped")

    monkeypatch.setattr(crack_pipeline, "detect_tools", lambda: {})
    monkeypatch.setattr(crack_pipeline, "run_hashcat", run_hashcat)
    response = c.post("/api/crack/run", json={"consent": True, "capture_key": key,
                                               "wordlist": str(wl), "engine": "hashcat"},
                      headers={"X-CSRF-Token": token})
    assert response.status_code == 202
    try:
        assert registered.wait(30)
        if action == "stop":
            assert c.post("/api/crack/stop", json={},
                          headers={"X-CSRF-Token": token}).status_code == 200
        else:
            app.extensions["cc_begin_close"]()
        assert handles[0].is_cancelled()
    finally:
        release.set()
        assert done.wait(30)
    assert handles[1].is_cancelled()


def test_run_cracks_real_pmkid_end_to_end(tmp_path):
    pw = "password1"
    store = _store_with_pmkid(pw)
    app, socketio = _app(store)
    c, token = _http(app)
    key = store.all()[0].key
    wl = tmp_path / "w.txt"; wl.write_text("nope1234\n" + pw + "\n", encoding="utf-8")

    sio = socketio.test_client(app, flask_test_client=c, auth={"csrf": token})
    assert sio.is_connected()

    r = c.post("/api/crack/run", json={"consent": True, "capture_key": key, "wordlist": str(wl)},
               headers={"X-CSRF-Token": token})
    assert r.status_code == 202 and r.get_json()["started"] is True

    done = None
    deadline = time.time() + 15
    while time.time() < deadline and done is None:
        for ev in sio.get_received():
            if ev["name"] == "crack_done":
                done = ev["args"][0]
        if done is None:
            time.sleep(0.2)
    assert done is not None, "no crack_done event"
    assert done["cracked"] is True
    # Every browser gets this message. The key belongs only in the local list.
    assert "password" not in done and "password_hex" not in done
    assert c.get("/api/captures").get_json()["captures"][0]["password"] == pw
    assert store.get(key).crack_status == "cracked"
    assert store.get(key).password == pw
    sio.disconnect()


def test_a_key_that_is_not_text_reaches_the_store_and_the_page_as_bytes(tmp_path, monkeypatch):
    from src.core import crack_pipeline

    store = _store_with_pmkid("password1")
    app, socketio = _app(store)
    c, token = _http(app)
    key = store.all()[0].key
    wl = tmp_path / "w.txt"
    wl.write_text("x\n", encoding="utf-8")
    found = crack_pipeline.CrackResult(
        cracked=True, ssid="LabNet", password="", password_hex="c328706173737730",
        detail="key recovered")
    monkeypatch.setattr(crack_pipeline, "run_native", lambda *args, **kwargs: found)

    sio = socketio.test_client(app, flask_test_client=c, auth={"csrf": token})
    r = c.post("/api/crack/run", json={"consent": True, "capture_key": key, "wordlist": str(wl)},
               headers={"X-CSRF-Token": token})
    assert r.status_code == 202

    done, lines = None, []
    deadline = time.time() + 15
    while time.time() < deadline and done is None:
        for ev in sio.get_received():
            if ev["name"] == "crack_done":
                done = ev["args"][0]
            elif ev["name"] == "crack_log":
                lines.append(ev["args"][0]["line"])
        if done is None:
            time.sleep(0.2)
    assert done is not None, "no crack_done event"
    assert done == {"cracked": True, "key": key, "ssid": "LabNet"}
    record = store.get(key)
    assert (record.crack_status, record.password, record.password_hex) == (
        "cracked", "", "c328706173737730")
    assert any(line.endswith("not text, bytes in hex: c328706173737730") for line in lines)
    sio.disconnect()


def test_a_crack_keeps_its_key_with_the_network_it_read_from_the_capture(tmp_path,
                                                                         monkeypatch):
    from src.core import crack_pipeline

    store = _store_with_pmkid("password1")
    app, socketio = _app(store)
    # The crack runs in the request, so that nothing waits for its thread.
    monkeypatch.setattr(socketio, "start_background_task",
                        lambda target, *args, **kwargs: target(*args, **kwargs))
    c, token = _http(app)
    key = store.all()[0].key
    wl = tmp_path / "w.txt"
    wl.write_text("x\n", encoding="utf-8")
    found = crack_pipeline.CrackResult(cracked=True, ssid="LabNet", password="made-up-one",
                                       detail="key recovered")
    monkeypatch.setattr(crack_pipeline, "run_native", lambda *args, **kwargs: found)

    r = c.post("/api/crack/run", json={"consent": True, "capture_key": key, "wordlist": str(wl)},
               headers={"X-CSRF-Token": token})
    assert r.status_code == 202 and store.get(key).password == "made-up-one"

    store.mark_cracked(key, "made-up-two")

    assert store.other_keys(key) == [{"ssid": "LabNet", "password": "made-up-one",
                                      "password_hex": ""}]


def test_the_capture_list_gives_a_key_with_the_network_it_was_recovered_for(tmp_path,
                                                                            monkeypatch):
    from src.core import crack_pipeline

    store = _store_with_pmkid("password1")
    # A saved row whose crack did not end in a key, with a network name left in it.
    store.add(CaptureRecord(bssid="11:22:33:44:55:66", ssid="Other", capture_type="pmkid",
                            device_source="COM4", hc22000_line=_pmkid_line("x", "Other"),
                            crack_status="failed", password="not-a-key", cracked_ssid="Elsewhere"))
    app, socketio = _app(store)
    monkeypatch.setattr(socketio, "start_background_task",
                        lambda target, *args, **kwargs: target(*args, **kwargs))
    c, token = _http(app)
    key = next(record.key for record in store.all() if record.ssid == "netbyte")
    wl = tmp_path / "w.txt"
    wl.write_text("x\n", encoding="utf-8")
    found = crack_pipeline.CrackResult(cracked=True, ssid="LabNet", password="made-up-one",
                                       detail="key recovered")
    monkeypatch.setattr(crack_pipeline, "run_native", lambda *args, **kwargs: found)
    r = c.post("/api/crack/run", json={"consent": True, "capture_key": key, "wordlist": str(wl)},
               headers={"X-CSRF-Token": token})
    assert r.status_code == 202

    rows = {row["ssid"]: row for row in c.get("/api/captures").get_json()["captures"]}

    assert (rows["netbyte"]["password"], rows["netbyte"].get("cracked_ssid")) == (
        "made-up-one", "LabNet")
    assert (rows["Other"]["password"], rows["Other"]["cracked_ssid"]) == ("", "")
