"""One address looked for across saved drives, through the signed-in Library."""
import json
import sys
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch

import pytest

from src.config import settings
from src.core.storage import paths
from src.ui.web import gate_api
from src.ui.web.workspace.handlers import device_past
from tests.test_drive_history import HOME, ble
from tests.workspace.bench import Bench
from tests.workspace.test_drivefiles import opened as library

READ, LINK, FIND = "devicePast.read", "devicePast.link", "devicePast.find"
MADE_UP = "02:00:00:00:00:07"


@contextmanager
def opened(root):
    file = paths.file
    (root / "drives").mkdir()
    with (patch.object(paths, "file", lambda name: root / "settings.json"
                       if name == "settings" else file(name)),
          library(root / "drives") as desk):
        for key in (desk.key, desk.other):
            desk.store.delete(key, confirm=True)
        desk.bench = Bench(desk.client, "library")
        yield desk


@pytest.fixture
def desk(tmp_path):
    with opened(tmp_path) as state:
        yield state


def add(desk, name, started, rows, state="stopped"):
    made = desk.store.create("live", name)
    desk.store.append(made.id, "observations", rows)
    desk.store.save(replace(made, started_at=started, state=state,
                            stopped_at=started + 50 if state == "stopped" else None))
    desk.bench = Bench(desk.client, "library")
    return made.id


def switch_on(desk):
    answer = desk.bench.send(desk.bench.send(READ).result["change"])
    assert answer.state == "done", answer
    return answer.review


def search(desk, address=HOME, kind="ble", **more):
    answer = desk.bench.send(FIND, kind=kind, address=address, **more)
    assert answer.state == "done", answer
    return answer.result


def no_drive(*args, **kwargs):
    pytest.fail("A drive was opened")


def test_off_opens_no_drive_and_the_switch_says_what_it_does(desk):
    add(desk, "Walk", 100, [ble(HOME, 101)])
    first = desk.bench.send(READ).result
    assert first["now"] == "Off. Each drive is read alone."
    with (patch.object(desk.store, "lines_with", no_drive), patch.object(desk.store, "read", no_drive),
          patch.object(device_past, "history", no_drive)):
        answer = desk.bench.send(FIND, kind="ble", address=HOME)
        assert (answer.code, answer.reason) == (
            "conflict", "Linking devices across drives is off.")
    words = switch_on(desk)
    assert ("Link devices across drives. A search then reads saved drives for one address, newest "
            "first, until it has passed 1,000,000 rows, and shows when and where it was heard. "
            "Nothing new is stored and nothing leaves this computer.") in words
    now = desk.bench.send(READ).result
    assert now["now"] == "On." and settings.load_settings()["drive"]["link_devices"] is True
    off = desk.bench.send(now["change"])
    assert "Stop linking. Nothing is deleted." in off.review
    assert desk.bench.send(FIND, kind="ble", address=HOME).code == "conflict"
    assert desk.bench.send(LINK, choice="off").code == "conflict"


def test_every_finished_drive_is_searched_newest_first(desk):
    old = add(desk, "River walk", 100, [ble(HOME, 101, lat=51.5, lon=-0.25), ble(HOME, 102)])
    new = add(desk, "Night drive", 300, [ble(HOME, 301, name="password=hidden-text", rssi=None)])
    live = add(desk, "Now", 400, [ble(HOME, 401)], state="running")
    bad = add(desk, "Bad", 200, [ble(HOME, 201)])
    with (desk.store.session_dir(old) / "observations.jsonl").open("ab") as file:
        file.write(b'{"address":"' + HOME.encode())
    (desk.store.session_dir(bad) / "session.json").write_text("{")
    desk.bench = Bench(desk.client, "library")
    switch_on(desk)
    found = search(desk, "a4-c1-38-0b-22-7f")
    assert [(row["drive"], row["heard"], row["position"], row["signal"]) for row in found["heard"]] == [
        (f"Night drive ({new})", "1970-01-01T00:05:01+00:00", "No position", None),
        (f"River walk ({old})", "1970-01-01T00:01:42+00:00", "No position", -60),
        (f"River walk ({old})", "1970-01-01T00:01:41+00:00", "51.50000, -0.25000", -60)]
    assert "hidden-text" not in str(found)
    assert found["notes"] == [
        f"Read 2 drives, Night drive ({new}) back to River walk ({old}).",
        f"Not read: {bad}: damaged; Now ({live}): recording.",
        "1 line that names this address could not be read."]
    assert found["older"] is None
    assert search(desk, kind="bt")["heard"] == []


@pytest.mark.parametrize("address, more, said", [
    (HOME, {}, False), (MADE_UP, {}, True), (HOME, {"address_type": "random"}, True)])
def test_an_address_a_device_makes_up_is_named(desk, address, more, said):
    add(desk, "Walk", 100, [ble(address, 101, **more)])
    switch_on(desk)
    assert (device_past.MADE_UP in search(desk, address)["notes"]) is said


def test_older_drives_are_one_press_away(desk, monkeypatch):
    names = [add(desk, f"Drive {start}", start, [ble(HOME, start + n) for n in range(10)])
             for start in (300, 200, 100)]
    switch_on(desk)
    whole = device_past.history
    monkeypatch.setattr(device_past, "history", lambda *args, **how: whole(*args, rows=15, **how))
    first = search(desk)
    assert len(first["heard"]) == 20
    assert first["notes"][-1] == "Older drives were not reached. Search older drives to go on."
    assert names[2] not in str(first["notes"])
    rest = desk.bench.send(first["older"]).result
    assert [row["drive"] for row in rest["heard"]] == [f"Drive 100 ({names[2]})"] * 10
    assert rest["notes"] == [f"Read 1 drive, Drive 100 ({names[2]})."] and rest["older"] is None


def test_drives_with_one_start_do_not_come_round_again(desk, monkeypatch):
    for name in "AB":
        add(desk, name, 100, [ble(HOME, 101)])
    switch_on(desk)
    whole = device_past.history
    monkeypatch.setattr(device_past, "history", lambda *args, **how: whole(*args, rows=1, **how))
    first = search(desk)
    rest = desk.bench.send(first["older"]).result
    assert len({first["heard"][0]["drive"], rest["heard"][0]["drive"]}) == 2
    assert rest["older"] is None


def test_a_drive_removed_before_the_next_press_ends_the_search_in_words(desk, monkeypatch):
    names = [add(desk, f"Drive {start}", start, [ble(HOME, start + 1)]) for start in (200, 100)]
    switch_on(desk)
    whole = device_past.history
    monkeypatch.setattr(device_past, "history", lambda *args, **how: whole(*args, rows=1, **how))
    first = search(desk)
    desk.store.delete(names[1], confirm=True)
    answer = desk.bench.send(first["older"])
    assert (answer.code, answer.reason) == ("stale", "The saved drives changed. Search again.")


@pytest.mark.parametrize("gone", [(1,), (1, 2)])
def test_a_drive_removed_during_the_search_does_not_hide_the_older_ones(desk, monkeypatch, gone):
    names = [add(desk, f"Drive {start}", start, [ble(HOME, start + 1)])
             for start in (300, 200, 100)]
    switch_on(desk)
    whole = device_past.history

    def meanwhile(*args, **how):
        past = whole(*args, rows=1, **how)
        for at in gone:
            desk.store.delete(names[at], confirm=True)
        monkeypatch.setattr(device_past, "history", whole)
        return past

    monkeypatch.setattr(device_past, "history", meanwhile)
    first = search(desk)
    assert len(first["heard"]) == 1
    if len(gone) == 2:
        assert first["older"] is None
        assert first["notes"][-1] == "The saved drives changed. Search again."
        return
    assert first["notes"][-1] == "Older drives were not reached. Search older drives to go on."
    rest = desk.bench.send(first["older"]).result
    assert [row["drive"] for row in rest["heard"]] == [f"Drive 100 ({names[2]})"]


@pytest.mark.parametrize("rows, shown, said", [(500, 500, False), (501, 500, True)])
def test_the_newest_500_are_shown_and_a_cut_is_named(desk, rows, shown, said):
    add(desk, "Long", 100, [ble(HOME, 9000)] + [ble(HOME, 101 + n) for n in range(rows - 1)])
    switch_on(desk)
    found = search(desk)
    assert len(found["heard"]) == shown
    assert ("Only the newest 500 are shown." in found["notes"]) is said
    assert found["heard"][0]["heard"] == "1970-01-01T02:30:00+00:00"
    assert found["heard"][-1]["heard"] == (
        "1970-01-01T00:01:42+00:00" if said else "1970-01-01T00:01:41+00:00")


def test_a_second_search_waits_for_nobody(desk, monkeypatch):
    add(desk, "Walk", 100, [ble(HOME, 101)])
    switch_on(desk)
    inside, go_on = Event(), Event()
    read = desk.store.lines_with

    def slow(*args):
        inside.set()
        go_on.wait(30)
        return read(*args)

    monkeypatch.setattr(desk.store, "lines_with", slow)
    second = Bench(desk.client, "library")
    first = Thread(target=search, args=(desk,))
    first.start()
    try:
        assert inside.wait(10)
        answer = second.send(FIND, kind="ble", address=HOME)
        assert (answer.code, answer.reason) == ("conflict", "A search is running.")
    finally:
        go_on.set()
        first.join()
    assert len(search(desk)["heard"]) == 1


@pytest.mark.parametrize("typed", ["", "tag", "A4:C1:38", HOME + ":00"])
def test_what_is_no_address_opens_no_drive(desk, typed):
    switch_on(desk)
    with patch.object(device_past, "history", no_drive):
        answer = desk.bench.send(FIND, kind="ble", address=typed)
    assert (answer.code, answer.field) == ("invalid", "address")


def test_a_viewer_sees_the_switch_and_nothing_else(desk, monkeypatch):
    switch_on(desk)
    monkeypatch.setattr(gate_api, "allows_operator", lambda vault: False)
    seen = desk.bench.send(READ).result
    assert seen["now"] == "On." and seen["change"] is None
    for command, fields in ((FIND, dict(kind="ble", address=HOME)), (LINK, dict(choice="off"))):
        assert desk.bench.send(command, **fields).status == 403


def test_a_reset_switches_it_off(desk):
    switch_on(desk)
    assert "drive.link_devices" in settings.reset_settings()[1]
    assert desk.bench.send(READ).result["now"].startswith("Off.")


if __name__ == "__main__":
    from tests.workspace.panel_shell import respond

    with TemporaryDirectory() as folder, opened(Path(folder)) as desk:
        for start in (300, 200, 100):
            add(desk, f"Drive {start}", start,
                [ble(MADE_UP, start + n, rssi=-40 - n) for n in range(10)])
        whole, opens = device_past.history, []
        read = desk.store.lines_with
        desk.store.lines_with = lambda id, *rest: opens.append(id) or read(id, *rest)
        device_past.history = lambda *args, **how: whole(*args, rows=15, **how)
        for line in sys.stdin:
            request = json.loads(line)
            print(json.dumps(len(opens) if "tell" in request else respond(desk.client, request)),
                  flush=True)
