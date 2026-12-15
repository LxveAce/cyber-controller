"""Use the installer verdict for both the route and the log. An error or interruption after startup
leaves the write uncertain. Only refusal or failure to start rules it out. A fake runner starts
no program and contacts no device or network.
"""
from __future__ import annotations

import threading

import pytest

from src.core import tool_process
from src.core.backends import adb_backend
from src.ui.web import server_lifecycle
from tests.test_web_send_gate import HDR, _creds, rig, settings  # noqa: F401

INSTALLER = "C:/tools/rayhunter-installer.exe"
BODY = {"admin_password": "a-password-of-a-test", "admin_ip": "192.168.1.1"}
UNKNOWN = " What is on the board now is not known."
ERROR = "[error] The rayhunter-installer.exe tool ended with an error (exit 2)." + UNKNOWN
CUT = ("[error] The app ended the rayhunter-installer.exe tool because it "
       f"{tool_process.END_WORDS[tool_process.TIMED_OUT]}." + UNKNOWN)
NOT_STARTED = f"[error] Nothing was written. The program {INSTALLER} could not be started."
UNDER_WAY = ("[error] An install of RayHunter is already under way. Try again when it has "
             "ended.")


@pytest.fixture
def orbic(rig, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server_lifecycle, "FLASH_WAIT_SECONDS", 0)
    monkeypatch.setattr(adb_backend, "find_installer", lambda: INSTALLER)
    monkeypatch.setattr(adb_backend, "orbic_subnet_conflict", lambda admin_ip: {
        "conflict": False})
    rig.start()
    return rig


def installer(monkeypatch, code, speaks=False):
    def run(argv, on_line, **how):
        if speaks:
            on_line("[install] uploading rayhunter-daemon")
        return code

    monkeypatch.setattr(tool_process, "run", run)


#: Each ending of the installer: its code, whether it printed a line first, and the answer's
#: ok, rc and wrote, with the last line of the log, None where there is no error line.
ENDINGS = {
    "it ended well": (0, True, (True, 0, True), None),
    "an error before any words": (2, False, (False, 2, None), ERROR),
    "an error after words": (2, True, (False, 2, None), ERROR),
    "cut by time": (tool_process.TIMED_OUT, True,
                    (False, int(tool_process.TIMED_OUT), None), CUT),
    "it could not be started": (tool_process.NOT_STARTED, False,
                                (False, int(tool_process.NOT_STARTED), False), NOT_STARTED),
}


@pytest.mark.parametrize("ending", ENDINGS)
def test_the_answer_says_what_the_log_says_was_written(orbic, monkeypatch, ending):
    code, speaks, answer, last = ENDINGS[ending]
    installer(monkeypatch, code, speaks)

    body = orbic.post("/api/rayhunter/install", BODY).get_json()

    assert (body["ok"], body["rc"], body["wrote"]) == answer
    errors = [line for line in body["log"] if line.startswith("[error] ")]
    assert errors == ([] if last is None else [last])


def not_fetched(on_line):
    raise RuntimeError("no network in a test")


#: The two ways an installer cannot be had: its fetch fails, or it gives none.
NO_INSTALLER = {
    "its fetch fails": (not_fetched, "[error] could not get the rayhunter installer: no "
                                     "network in a test"),
    "its fetch gives none": (lambda on_line: None, "[error] rayhunter installer not available "
                             "- enable provisioning or install it manually"),
}


@pytest.mark.parametrize("way", NO_INSTALLER)
def test_an_install_with_no_installer_wrote_nothing(orbic, monkeypatch, way):
    fetch, last = NO_INSTALLER[way]
    monkeypatch.setattr(adb_backend, "find_installer", lambda: None)
    monkeypatch.setattr(adb_backend, "provision_installer", fetch)

    body = orbic.post("/api/rayhunter/install", BODY).get_json()

    assert (body["ok"], body["rc"], body["wrote"]) == (False, 1, False)
    assert body["log"][-1] == last


def test_a_second_install_while_one_runs_is_refused_and_wrote_nothing(orbic, monkeypatch):
    entered, finish, started = threading.Event(), threading.Event(), []

    def run(argv, on_line, **how):
        started.append(argv)
        entered.set()
        assert finish.wait(timeout=60), "the test never let the installer end"
        return 0

    monkeypatch.setattr(tool_process, "run", run)
    answers = []

    def first():
        client = orbic.app.test_client()
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = orbic.app.extensions["cc_web_credentials"].generation
            session["csrf"] = "tok"
        answers.append(client.post("/api/rayhunter/install", json=BODY, headers=HDR).get_json())

    running = threading.Thread(target=first, daemon=True)
    running.start()
    try:
        assert entered.wait(timeout=60)
        second = orbic.post("/api/rayhunter/install", BODY).get_json()
    finally:
        finish.set()
        running.join(timeout=60)

    assert (second["ok"], second["rc"], second["wrote"], second["log"]) == (
        False, 1, False, [UNDER_WAY])
    assert len(started) == 1
    assert [(answer["ok"], answer["rc"], answer["wrote"]) for answer in answers] == [
        (True, 0, True)]
