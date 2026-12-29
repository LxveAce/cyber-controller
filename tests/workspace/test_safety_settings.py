"""The Safety panel through the signed-in dispatcher and the older Settings page."""

import json
import logging
import os
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.config import settings
from src.core import diagnostics, redaction, safety
from src.core.storage import paths
from src.security import access_gate, secure_store
from src.security.audit_trail import AuditTrail
from tests.test_macro_catalog import FakeVault, macro
from tests.test_web_target_actions import safety_settings  # noqa: F401
from tests.workspace.bench import INVOKE, Bench
from tests.workspace.test_machine_settings import older_save, raw
from tests.workspace.test_wire_appearance import workspace
from tests.workspace.test_wire_terminal import DOORS, Desk

READ, CHANGE = "safety.read", "safety.set"
PREFIX = ("Write or change stored data or device state.\n"
          "Change administrative settings or access.\n\n")
SILENT = ("These no longer ask: commands typed in the console, the terminal or the older pages, "
          "lines that restart, reset, update or join a board, sends from this window, macros, "
          "actions on a target, labeled Nmap scans, a flash from the older Flash page, and LoRa "
          "messages after the first. A broadcast needs no consent tick. An automatic rule also "
          "sends a dangerous command it was not armed for. A name that comes from the air is still "
          "checked. Board network scans still ask. This window still asks before it connects or "
          "disconnects a port, erases, shares, or changes files, settings or access.")
ARMED = "Automatic rules armed while warnings were off stay armed."
BLOCKED = ("Set up the access gate first, on the older Settings page under Access Gate. "
           "Without it nothing can be encrypted.")
CHOICES = {
    "confirm": ("safety", "confirm_dangerous", "Ask before dangerous commands", "Stop asking",
                "A command labeled lab-only or illegal to transmit asks before it is sent, "
                "unless warnings are suppressed below.", SILENT),
    "suppress": ("safety", "suppress_all_warnings", "Suppress warnings", "Stop suppressing",
                 "Use at your own risk. Once the first-use notice is accepted: " + SILENT,
                 "Use at your own risk. “Confirm dangerous commands” decides."),
    "arrival": ("safety", "connect_on_arrival", "Connect on arrival", "Stop connecting on arrival",
                "A board is connected as soon as it is plugged in. Opening the port restarts some "
                "boards. Boards already present stay as they are.",
                "A board waits until you connect it."),
    "identify": ("safety", "identify_on_connect", "Identify on connect", "Stop identifying",
                 "Connecting sends commands to the board. At a Dead Man's Switch prompt they can "
                 "count as failed password attempts, so unlock such a board first.",
                 "Connecting sends no commands to find out what the board runs."),
    "macros": ("security", "secure_container", "Encrypt new macros", "Save new macros as plain files",
               "New macros are encrypted and open only while the access gate is unlocked. If you "
               "lose every way to open the gate, the recovery code included, they are gone for "
               "good. Macros saved before stay plain files. On the older Macros page “Save as new” "
               "makes an encrypted copy, and the plain one stays until you delete it. Logs, captures "
               "and exports are not encrypted. Bluetooth history kept on disk stops at the next start.",
               "New macros are plain files that anyone who can read this account's files can read. "
               "Encrypted ones stay encrypted and stay in the list while the access gate is "
               "unlocked. Nothing is decrypted or deleted."),
}
PASSWORD, KEY, NAME, STEP, FAULT = ("pass-Q71x", "key-V92p", "name-S42r", "step-Y45w", "fail-M08z")


@contextmanager
def desktop(root):
    gate = dict(state="unconfigured", locked=False, vault="absent", vault_kept_open=False,
                duress_threshold=0, password=PASSWORD)
    vault = FakeVault()
    with (patch.dict(os.environ, CC_DATA_DIR=str(root)),
          patch.object(access_gate, "get_current_vault", return_value=vault) as opened,
          patch.object(access_gate, "gate_state", return_value=gate),
          workspace(root) as (app, client, _)):
        yield Bench(client, "preferences"), app.extensions["cc_field"], gate, opened


@pytest.fixture
def desk(tmp_path):
    with desktop(tmp_path) as rig:
        yield rig


def read(bench):
    answer = bench.send(READ)
    assert answer.state == "done" and answer.again == 2, answer
    assert set(answer.result) == {"asking", "file", *CHOICES}
    return answer.result


@pytest.mark.parametrize("which", CHOICES)
@pytest.mark.parametrize("wanted,other", [("on", "off"), ("off", "on")])
def test_review_and_change_one_choice(desk, which, wanted, other):
    bench, _, _, opened = desk
    section, key, turn_on, turn_off, on, off = CHOICES[which]
    initial = {"_disclaimer_ack": True, "other": {"keep": 123}, section: {key: wanted == "off"}}
    settings.patch_settings(initial)
    row = read(bench)[which]
    assert row["now"] == other.capitalize() + "." and row[other] is None
    label, meaning = (turn_on, on) if wanted == "on" else (turn_off, off)
    assert row["means"] == (off if wanted == "on" else on)
    offer = row[wanted]
    change = f"{which}:{wanted}"
    assert offer["fixed"] == {"choice": change} and offer["label"] == label
    words = PREFIX + label + "?\n" + meaning
    if change in ("confirm:on", "suppress:off"):
        words += "\n" + ARMED
    before = paths.file("settings").read_bytes()
    assert bench.send(offer, confirm=False).review == words
    assert paths.file("settings").read_bytes() == before
    saved = bench.send(offer)
    assert saved.review == words and saved.result == "Saved."
    assert raw() == {**initial, section: {key: wanted == "on"}}
    assert raw()[section][key] is (wanted == "on")
    assert read(bench)[which]["means"] == meaning
    conflict = bench.send(offer)
    assert (conflict.code, conflict.reason) == ("conflict", "This is already set. Nothing was changed.")
    assert not opened.return_value._data and not secure_store.container_dir().exists()


def test_review_explains_other_switches_and_gate_consequences(desk):
    bench, _, gate, _ = desk
    settings.patch_settings({"safety": {"confirm_dangerous": False, "suppress_all_warnings": True}})
    gate.update(vault_kept_open=True, duress_threshold=5)
    for which, wanted, extra in (
        ("confirm", "on", "Nothing asks yet. Warnings are still suppressed.\n" + ARMED),
        ("suppress", "off", "Nothing asks yet. “Confirm dangerous commands” is still off.\n" + ARMED),
        ("macros", "on", "The gate was removed, so the app opens encrypted macros by itself and "
                         "only this account's file permissions protect them.\n"
                         "After 5 wrong secrets in a row the wipe you set destroys encrypted macros."),
    ):
        _, _, turn_on, turn_off, on, off = CHOICES[which]
        offer = read(bench)[which][wanted]
        words = turn_on + "?\n" + on if wanted == "on" else turn_off + "?\n" + off
        assert bench.send(offer, confirm=False).review == PREFIX + words + "\n" + extra


def test_the_warning_switches_say_only_use_at_your_own_risk(desk):
    bench, _, _, _ = desk
    for confirm, suppress in ((True, False), (False, False), (False, True), (True, True)):
        settings.patch_settings({"safety": {"confirm_dangerous": confirm,
                                            "suppress_all_warnings": suppress}})
        view = read(bench)
        suppression = [view["suppress"]["means"], bench.send(
            view["suppress"]["off" if suppress else "on"], confirm=False).review]
        asking = [view["confirm"]["means"], bench.send(
            view["confirm"]["off" if confirm else "on"], confirm=False).review]
        for words in suppression:
            assert words.count("Use at your own risk.") == 1 and "lab-only" not in words
        assert "own risk" not in "".join(asking)
        assert "lab-only" not in asking[1 if confirm else 0]
        everything = (json.dumps(view) + "".join(suppression + asking)).lower()
        assert "lab you control" not in everything
        assert "remain responsible" not in everything


@pytest.fixture
def boards(monkeypatch, tmp_path, safety_settings):  # noqa: F811
    for name, value in (("CC_GATE_CONFIG", str(tmp_path / "gate.json")),
                        ("CC_WEB_USER", "admin"), ("CC_WEB_PASS", "test-pass-123")):
        monkeypatch.setenv(name, value)
    apps = []
    rig = Desk(monkeypatch, apps)
    rig.warnings = safety_settings
    yield rig
    rig.hub.close()
    for app in apps:
        app.extensions["cc_begin_close"]()
    for app in apps:
        app.extensions["cc_finish_close"]()


#: Lines typed to one board: a labelled one, then one of each kind of change.
TYPED = ("attack -t deauth", "reboot", "settings -r", "update -s", "join -a 0 -p sample")


@pytest.mark.parametrize("confirm,suppress", [(True, False), (False, False), (True, True)])
def test_the_words_are_true(boards, confirm, suppress):
    """Each kind SILENT names for this window, a typed line and the older Flash page. Macros,
    target actions, scans, LoRa, broadcasts, rules and names from the air are in
    tests/test_web_send_gate.py::test_which_warnings_the_safety_switches_control."""
    asks = confirm and not suppress
    com7 = boards.board("COM7")
    boards.start()
    boards.warnings(confirm=confirm, suppress=suppress, acknowledged=True)

    def answer(command_id, **request):
        challenge = boards.ask(command_id, **request)()
        assert challenge.status_code == 428, (command_id, challenge.json)
        return "unasked" not in challenge.json

    for line in TYPED:
        typed = {"port": "COM7", "command": line}
        reply = boards.client.post("/api/command", json=typed, headers=boards.headers)
        assert (reply.status_code == 403 and reply.json["needs_confirm"]) is asks, line
        for door in DOORS:
            (ids,) = door.values
            reading = boards.read(ids, "COM7", line)
            assert reading["asks"] is asks
            assert answer(reading["send"]["id"], **typed) is asks, (ids, line)
    assert com7.wire == ([] if asks else [line + "\n" for line in TYPED])

    boards.open_page("/work/operate/broadcast")
    for verb in ("find_aps", "deauth_all"):
        item = boards.intent(verb, ["COM7"])
        assert answer(item["send"]["id"], verb=verb, signature=item["signature"],
                      ports='["COM7"]', consent=False) is asks
    assert answer("broadcast.line", command="scanall", ports='["COM7"]', consent=False) is asks

    boards.open_page("/work/devices/inventory")
    assert answer("inventory.disconnectPort", port="COM7")
    boards.open_page("/work/settings/preferences")
    assert answer("preferences.reset")
    assert answer(CHANGE, choice="arrival:on")

    boards.app.config["WORKSPACE_ENABLED"] = False
    page = boards.client.get("/flash").get_data(as_text=True)
    button = page.split('<button id="btn-flash"', 1)[1].split(">", 1)[0]
    assert ("data-asks" in button) is asks


def test_suppression_waits_for_the_notice_and_encryption_waits_for_the_gate(desk):
    bench, _, _, opened = desk
    opened.return_value = None
    settings.patch_settings({"safety": {"suppress_all_warnings": True}})
    view = read(bench)
    assert view["asking"] == "Ask first." and view["file"] is None
    assert view["macros"]["on"]["blocked"] == BLOCKED
    answer = bench.send(view["macros"]["on"])
    assert (answer.code, answer.reason) == ("unavailable", BLOCKED)
    settings.patch_settings({"_disclaimer_ack": True})
    assert read(bench)["asking"] == "Do not ask."
    for bad in ("macros:ON", "foo:off", "identify:on:off", True, None):
        assert bench.send(CHANGE, choice=bad).state == "refused"
    assert "security" not in raw()


@pytest.mark.parametrize("case", ["viewer", "forwarded", "csrf"])
def test_only_an_operator_with_csrf_can_change(desk, case):
    bench, _, gate, _ = desk
    data = event(bench, "arrival:on")
    headers = {"X-CSRF-Token": bench.csrf}
    if case == "viewer":
        gate["locked"] = True
        view = read(bench)
        for name in CHOICES:
            assert view[name]["now"] and view[name]["on"] is view[name]["off"] is None
    elif case == "forwarded":
        headers["X-Forwarded-For"] = "192.0.2.2"
    else:
        headers.clear()
    assert bench.client.post(INVOKE, json=data, headers=headers).status_code == 403
    assert not paths.file("settings").exists()


def event(bench, choice):
    return dict(id=CHANGE, request={"choice": choice}, documentId=bench.document,
                revision=bench.boot["revision"], registryRevision=bench.snapshot()["revision"])


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("changed", [*CHOICES, "wipe", "kept"])
def test_a_newer_choice_or_gate_warning_invalidates_the_review(desk, late, changed, monkeypatch):
    bench, field, gate, _ = desk
    choice = "arrival:on" if changed == "macros" else "macros:on"
    data = event(bench, choice)
    headers = {"X-CSRF-Token": bench.csrf}
    review = bench.client.post(INVOKE, json=data, headers=headers)
    assert review.status_code == 428

    def intervene():
        if changed in CHOICES:
            section, key = CHOICES[changed][:2]
            older_save(bench, {section: {key: changed != "confirm"}})
        else:
            gate.update(duress_threshold=5 if changed == "wipe" else 0,
                        vault_kept_open=changed == "kept")

    if late:
        def started(action, **details):
            if action == "workspace_started":
                intervene()
        monkeypatch.setattr(field, "audit", started)
    else:
        intervene()
    answer = bench.client.post(INVOKE, json=data, headers=headers | {
        "X-Workspace-Decision": review.json["decision"], "X-Workspace-Confirm": "true"})
    assert answer.json["refused"]
    if late:
        assert answer.json["code"] == "stale"
        assert answer.json["error"] == "The safety settings changed elsewhere. Nothing was changed here."
    if changed in CHOICES:
        section, key = CHOICES[changed][:2]
        assert raw() == {section: {key: changed != "confirm"}}
        assert read(bench)[changed]["now"] == ("Off." if changed == "confirm" else "On.")
    else:
        assert not paths.file("settings").exists()


@pytest.mark.parametrize("whole", [False, True])
def test_an_unreadable_choice_shows_both_repairs_and_its_safe_effect(desk, whole):
    bench, _, _, _ = desk
    bad = {section: "bad" if whole else {} for section in ("safety", "security")}
    if not whole:
        for section, key, *_ in CHOICES.values():
            bad[section][key] = 1
    settings.patch_settings(bad)
    view = read(bench)
    assert view["asking"] == "Ask first."
    for which, (_, _, _, _, on, off) in CHOICES.items():
        row = view[which]
        effective = "on" if which in ("confirm", "macros") else "off"
        assert row["now"] == f"Unknown. Treated as {effective} until you choose."
        assert row["means"] == (on if effective == "on" else off)
        assert row["on"] and row["off"]
    assert bench.send(view["macros"]["on"]).result == "Saved."
    assert raw() == {**bad, "security": {"secure_container": True}}


def test_refused_file_holds_only_this_runs_choices(desk):
    bench, _, _, _ = desk
    settings.patch_settings({"updates": {"enabled": False}})
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        view = read(bench)
        assert view["file"] == settings.recovery_outcome()["message"]
        assert all(view[name]["now"].startswith("Unknown.") for name in CHOICES)
        answer = bench.send(view["arrival"]["off"])
        assert answer.result == "Only until the app closes. The settings file cannot be written."
        assert read(bench)["arrival"]["now"] == "Off."
    assert raw() == {"updates": {"enabled": False}}


@pytest.mark.parametrize("choice", [{"confirm_dangerous": False}, {"suppress_all_warnings": True}])
def test_a_refusal_after_a_good_read_restores_safety_defaults(desk, choice):
    bench, _, _, _ = desk
    settings.patch_settings({"_disclaimer_ack": True, "serial": {"default_baud": 9600},
                             "safety": {**choice, "identify_on_connect": True, "connect_on_arrival": True}})
    before = paths.file("settings").read_bytes()
    assert read(bench)["asking"] == "Do not ask."
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")) as opening:
        active = settings.load_settings()
        opening.assert_called_once()
        assert safety.confirmation_required(safety.LAB_ONLY, active)
        assert active["serial"]["default_baud"] == 9600 and active["_disclaimer_ack"] is True
        view = read(bench)
        assert view["asking"] == "Ask first."
        for name in ("confirm", "suppress", "arrival", "identify"):
            row = view[name]
            _, key, _, _, on, off = CHOICES[name]
            expected = name == "confirm"
            assert active["safety"][key] is expected
            effect = "on" if expected else "off"
            assert row["now"] == f"Unknown. Treated as {effect} until you choose."
            assert row["means"] == (on if expected else off)
            assert row["on"] and row["off"]
    assert paths.file("settings").read_bytes() == before
    assert read(bench)["asking"] == "Do not ask."


def test_a_refusal_after_a_good_read_honors_only_explicit_run_only_choices(desk):
    bench, _, _, _ = desk
    settings.patch_settings({"_disclaimer_ack": True, "safety": {"suppress_all_warnings": True,
                                                                "identify_on_connect": True}})
    before = paths.file("settings").read_bytes()
    assert read(bench)["asking"] == "Do not ask."
    with patch.object(settings, "open", create=True, side_effect=PermissionError("busy")):
        assert bench.send(read(bench)["confirm"]["on"]).result.startswith("Only until")
        view = read(bench)
        assert view["asking"] == "Ask first." and view["confirm"]["now"] == "On."
        assert view["suppress"]["now"] == "Unknown. Treated as off until you choose."
        assert bench.send(view["confirm"]["off"]).result.startswith("Only until")
        view = read(bench)
        assert view["asking"] == "Do not ask." and view["confirm"]["now"] == "Off."
        assert settings.load_settings()["safety"]["identify_on_connect"] is False
    assert paths.file("settings").read_bytes() == before
    assert settings.load_settings()["safety"]["identify_on_connect"] is True


def seed_private_macro(opened):
    opened.return_value.set(secure_store._KEY_ENTRY, KEY)
    return secure_store.save("macros", NAME, macro(NAME, (STEP,)))


def clean(text, control):
    assert control in text
    for marker in (PASSWORD, KEY, NAME, STEP, FAULT):
        assert marker not in text and marker[-4:] not in text


@pytest.mark.parametrize("wanted", ["on", "off"])
@pytest.mark.parametrize("ending", ["saved", "stale", "before", "after"])
def test_private_surfaces(desk, monkeypatch, caplog, wanted, ending):
    bench, field, _, opened = desk
    settings.patch_settings({"security": {"secure_container": wanted == "off"}})
    path = seed_private_macro(opened)
    before = path.read_bytes()
    caplog.clear()
    replies = []
    request = bench.client.open
    replace = settings.os.replace
    trail = AuditTrail()
    handler = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", handler)

    def track(*args, **kwargs):
        reply = request(*args, **kwargs)
        replies.append(reply)
        return reply

    def audit(action, **details):
        trail.record(action, details)
        if ending == "stale" and action == "workspace_started":
            settings.patch_settings({"safety": {"identify_on_connect": True}})

    def fail(*args):
        if ending == "after":
            replace(*args)
        raise OSError(FAULT)

    monkeypatch.setattr(bench.client, "open", track)
    monkeypatch.setattr(field, "audit", audit)
    if ending in ("before", "after"):
        monkeypatch.setattr(settings.os, "replace", fail)
    logger = logging.getLogger()
    logger.addHandler(handler)
    try:
        logger.warning("safety checkpoint")
        row = read(bench)["macros"]
        assert row["now"].endswith("1 encrypted macro is stored here.")
        answer = bench.send(row[wanted])
        assert answer.state == {"saved": "done", "before": "refused", "after": "unknown",
                                "stale": "refused"}[ending]
        if ending == "before":
            assert answer.code == "unavailable"
            assert answer.reason == "The settings file could not be written. The earlier choice holds."
        if ending == "stale":
            assert answer.code == "stale"
        if ending != "saved":
            clean(answer.reason, {"before": "earlier choice holds", "after": "State unknown.",
                                  "stale": "changed elsewhere"}[ending])
        clean(answer.review, row[wanted]["label"])
        clean(str(bench.unseen()), CHANGE)
    finally:
        logger.removeHandler(handler)
    changed = ending in ("saved", "after")
    assert raw()["security"]["secure_container"] is ((wanted == "on") == changed)
    assert path.read_bytes() == before and opened.return_value.get(secure_store._KEY_ENTRY) == KEY
    clean(str(trail.entries), "workspace_started")
    clean(caplog.text, "safety checkpoint")
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    clean(report.text, "safety checkpoint")
    assert any(r.status_code == 428 for r in replies)
    for reply in replies:
        clean(str(reply.headers), "Content-Type")
        clean(reply.get_data(as_text=True), "{")
    for marker in (PASSWORD, KEY, NAME, STEP, FAULT):
        with pytest.raises(AssertionError):
            clean("control " + marker, "control")


if __name__ == "__main__":
    from tests.workspace.panel_shell import respond

    def refuse(changes):
        raise OSError(FAULT)

    with TemporaryDirectory() as home, desktop(Path(home)) as (bench, _, gate, opened):
        vault = opened.return_value
        failure = False
        for line in sys.stdin:
            request = json.loads(line)
            tell = request.get("tell")
            answer = True
            if tell == "no gate":
                opened.return_value = None
            elif tell == "viewer":
                gate["locked"] = True
            elif tell == "damage":
                settings.patch_settings({"safety": {"confirm_dangerous": 1}, "security": None})
            elif tell == "macro":
                opened.return_value = vault
                settings.patch_settings({"security": {"secure_container": False}})
                seed_private_macro(opened)
            elif tell in ("fail", "save"):
                failure = tell == "fail"
            elif tell == "elsewhere":
                previous = settings.load_settings()["safety"]["connect_on_arrival"]
                settings.patch_settings({"safety": {"connect_on_arrival": not previous}})
            elif failure:
                with patch.object(settings, "patch_settings", refuse):
                    answer = respond(bench.client, request)
            else:
                answer = respond(bench.client, request)
            print(json.dumps(answer), flush=True)
