"""One device looked for in every saved drive."""
from dataclasses import replace
from pathlib import Path

import pytest

from src.core.drive import history as H
from src.core.drive.store import SessionStore
from src.core.field.observation import Observation
from src.core.field.source import SourceRef
from src.core.field.streams import OBSERVATIONS

HOME, OTHER = "A4:C1:38:0B:22:7F", "A4:C1:38:0B:22:80"
SOURCE = SourceRef("board", "COM7", via="boards")


def ble(address, at, **more):
    row = Observation.ble(address=address, address_type="public", name="tag", rssi=-60,
                          heard_at=at, received_at=at, source=SOURCE).to_json()
    return row | more


class Drives:
    def __init__(self, root):
        self.store = SessionStore(root)

    def add(self, name, started, rows, state="stopped"):
        made = self.store.create("live", name)
        self.store.append(made.id, "observations", rows)
        self.store.save(replace(made, started_at=started, state=state,
                                stopped_at=started + 50 if state == "stopped" else None))
        return made.id

    def ask(self, key="ble:" + HOME, **how):
        return H.history(self.store, OBSERVATIONS, key, **how)


@pytest.fixture
def drives(tmp_path):
    return Drives(tmp_path)


def test_newest_first_with_the_place_of_each_row_and_what_was_not_read(drives):
    old = drives.add("Old", 100, [ble(HOME, 101), ble(OTHER, 102), ble(HOME, 103)])
    new = drives.add("New", 300, [ble(OTHER, 301), ble(HOME, 302)], state="incomplete")
    live = drives.add("Live", 400, [ble(HOME, 401)], state="running")
    bad = drives.add("Bad", 200, [ble(HOME, 201)])
    (drives.store.session_dir(bad) / "session.json").write_text("{")
    past = drives.ask()
    assert [(one.session, one.ord, one.at) for one in past.seen] == [
        (new, 1, 302), (old, 2, 103), (old, 0, 101)]
    assert past.seen[0].row["name"] == "tag"
    assert past.drives == (new, old) and past.damaged_rows == 0
    assert dict(past.unread) == {bad: "damaged", live: "recording"}
    assert [one.at for one in drives.ask(before=302).seen] == [103, 101]


def test_a_drive_is_read_whole_or_not_opened(drives):
    ids = [drives.add(f"Drive {start}", start, [ble(HOME, start + n) for n in range(10)])
           for start in (300, 200, 100)]
    past = drives.ask(rows=15)
    assert past.drives == tuple(ids[:2]) and past.unread == ((ids[2], "not reached"),)
    assert {one.session for one in past.seen} == set(ids[:2]) and len(past.seen) == 20
    rest = drives.ask(rows=15, older=ids[2])
    assert rest.drives == (ids[2],) and rest.unread == () and len(rest.seen) == 10
    assert drives.ask(rows=1).drives == (ids[0],)
    few = drives.ask(limit=4)
    assert [one.at for one in few.seen] == [309, 308, 307, 306]
    assert few.drives == (ids[0],) and len(few.unread) == 2


def test_a_drive_that_reaches_the_bound_exactly_is_the_last(drives):
    ids = [drives.add(f"Drive {start}", start, [ble(HOME, start + n) for n in range(10)])
           for start in (300, 200, 100)]
    assert drives.ask(rows=10).drives == tuple(ids[:1])
    assert drives.ask(rows=11).drives == drives.ask(rows=20).drives == tuple(ids[:2])


def test_the_newest_are_kept_whatever_order_the_file_has_them_in(drives):
    drives.add("Late clock", 100, [ble(HOME, at) for at in (149, 101, 130, 102, 103)])
    assert [one.at for one in drives.ask(limit=2).seen] == [149, 130]
    assert [one.at for one in drives.ask().seen] == [149, 130, 103, 102, 101]


def test_a_drive_that_ran_on_past_a_newer_one_is_read_before_the_newest_are_named(drives):
    newer = drives.add("Newer", 110, [ble(HOME, 111)])
    between = drives.add("Between", 105, [ble(OTHER, 106)])
    drives.store.save(replace(drives.store.load(between), stopped_at=107))
    longer = drives.add("Longer", 100, [ble(HOME, 145)])
    earlier = drives.add("Earlier", 10, [ble(HOME, 11)])
    past = drives.ask(limit=1)
    assert [one.at for one in past.seen] == [145]
    assert past.drives == (newer, between, longer)
    assert past.unread == ((earlier, "not reached"),)


def test_drives_that_began_at_the_same_moment_are_each_read_once(drives):
    for name in "ABCD":
        drives.add(name, 100, [ble(HOME, 101)])
    order = drives.ask().drives
    assert len(order) == 4
    older, read = None, []
    while True:
        past = drives.ask(rows=1, older=older)
        read += past.drives
        if not past.unread:
            break
        older = past.unread[0][0]
    assert tuple(read) == order
    with pytest.raises(H.DriveGone):
        drives.ask(older="20200101-000000")


def test_only_the_kind_and_the_address_asked_for_count(drives):
    drives.add("Both", 100, [
        ble(HOME, 101), ble(HOME, 102, kind="bt"), ble(HOME.lower(), 103),
        ble(OTHER, 104, name=HOME), ble(HOME, 105, kind="wifi"),
        ble("A4:c1:38:0B:22:7f", 106)])
    assert [one.at for one in drives.ask().seen] == [106, 103, 101]
    assert [one.at for one in drives.ask("bt:" + HOME).seen] == [102]
    assert drives.ask("ble:" + OTHER).damaged_rows == 0


def test_lines_that_name_the_address_and_cannot_be_read_are_counted(drives):
    drive = drives.add("Damaged", 100, [ble(HOME, 101), ble(HOME, 102, rssi="loud")])
    with (drives.store.session_dir(drive) / "observations.jsonl").open("ab") as file:
        file.write(b"{damaged, of another device\n" + b'{"address":"' + HOME.encode() + b'", torn')
    past = drives.ask()
    assert [one.at for one in past.seen] == [101] and past.damaged_rows == 2


@pytest.mark.parametrize("kind", [None, "", "radio", 7, ["ble"]])
def test_a_line_without_a_known_kind_counts_as_not_read(drives, kind):
    row = ble(HOME, 102, kind=kind)
    if kind is None:
        del row["kind"]
    drives.add("Damaged", 100, [ble(HOME, 101), row, ble(HOME, 103, kind="wifi", rssi="loud")])
    past = drives.ask()
    assert [one.at for one in past.seen] == [101] and past.damaged_rows == 1


def test_a_drive_that_went_away_is_named_and_the_rest_is_read(drives, monkeypatch):
    gone = drives.add("Gone", 200, [ble(HOME, 201)])
    kept = drives.add("Kept", 100, [ble(HOME, 101)])
    read = drives.store.lines_with

    def lines_with(id, *rest):
        if id == gone:
            raise FileNotFoundError(id)
        return read(id, *rest)

    monkeypatch.setattr(drives.store, "lines_with", lines_with)
    past = drives.ask()
    assert past.drives == (kept,) and past.unread == ((gone, "not opened now"),)


def test_only_the_device_history_panel_reads_across_drives():
    root = Path(H.__file__).parents[3]
    users = {path.relative_to(root).as_posix() for path in (root / "src").rglob("*.py")
             if "drive.history" in (text := path.read_text(encoding="utf-8"))
             or "drive import history" in text}
    assert users == {"src/ui/web/workspace/handlers/device_past.py"}
    handler = (root / "src/ui/web/workspace/handlers/device_past.py").read_text(encoding="utf-8")
    assert "ble_history" not in handler
