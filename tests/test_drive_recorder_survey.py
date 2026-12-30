"""The drive recorder on the survey database, beside the folder recorder it is to replace."""

import logging
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import copy
from dataclasses import dataclass, replace
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core.alerts.notices import NoticeBook
from src.core.drive import recorder
from src.core.drive.front import Front
from src.core.drive.recorder import DriveRecorder, latest_alerts, recover
from src.core.drive.store import SessionStore
from src.core.field import streams
from src.core.field.aircraft import Aircraft
from src.core.field.alert import Alert
from src.core.field.codec import Record, checked, number, text
from src.core.field.geo import Fix, TrackPoint
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.field.source import SourceRef
from src.core.field.streams import AIRCRAFT, ALERTS, MESH_NODES, OBSERVATIONS, TRACK, Stream, Table
from src.core.field.survey_rows import MAX_BODY
from src.core.field.surveydb import Survey, open_survey
from src.security import win_acl
from tests.test_drive_recorder import sighting

FULL = "Recording queue full. Some rows are missing."
INTERRUPTED = "Recording interrupted. Some rows may be missing."
NOT_SAVED = "Cannot save the recording."
INCOMPLETE = "Recording may be incomplete."
NO_EVIDENCE = "Some alert evidence could not be saved."
STARTED = 1766900000.25
LONGEST = MAX_BODY // 16
SOURCE = SourceRef("host_wifi", "adapter", via="", hops=None, air=False)
LATEST = streams._LATEST_ALERTS


@pytest.fixture(autouse=True)
def by_hand(monkeypatch):
    """No upkeep of its own, and no program started to protect a folder."""
    monkeypatch.setattr(recorder, "Thread", Mock())
    monkeypatch.setattr(win_acl, "_run_icacls", lambda path, grant_spec: True)


@pytest.fixture
def clock(monkeypatch):
    now = [STARTED]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(recorder, "time", SimpleNamespace(
        time=lambda: now[0], monotonic=lambda: now[0]))
    return now


@pytest.fixture
def survey(tmp_path):
    with closing(open_survey(tmp_path, app_version="")) as store:
        yield store


def begin(store, policy="representative", **values):
    return store.create(name="Walk", origin="live", sources=[SOURCE], row_policy=policy, **values)


def on_database(store, drive, position=None, prefs=None, health=None, **options):
    return DriveRecorder(object(), drive, position, prefs or {}, health, survey=store, **options)


def placed(at, index=0, rssi=-50, accuracy=None, **values):
    return replace(sighting(at, index, rssi), lat=1.0, lon=2.0, accuracy_m=accuracy, **values)


def an_alert(count=1, at=STARTED, id="event"):
    return Alert.from_json(dict(
        id=id, time_utc=at, category="test", label="", confidence="low", evidence=["seen"],
        transport="mesh", key="ab123456", name="", vendor="", count=count, first_seen=at,
        last_seen=at + count, sources=[], priority=1, state="new", incident="",
    ))


def a_plane(at, icao="ABC123", messages=1):
    return Aircraft.from_json(dict(
        icao=icao, callsign="", category="", first_seen=at, last_seen=at, messages=messages,
        position_valid=False, source="external",
    ))


def a_peer(at, node="ab123456", heard=1):
    return MeshPeer.from_json(dict(
        network="meshtastic", node_id=node, public_key="", name="", short_name="", role="",
        first_seen=at, last_seen=at, heard=heard, origin="air", via_mqtt=False,
    ))


def a_packet(at, seq=1):
    return MeshPacket(seq, at, "meshtastic", 915000000, 7, 125000, -60, 9, 8, "ab123456", "", {},
                      None)


class Position:
    """Has a fix, or has none, as the script says."""

    def __init__(self, clock):
        self.clock, self.found = clock, False

    def current(self):
        return self.nearest(self.clock[0])

    def nearest(self, at):
        return Fix(time_utc=at, lat=40.0, lon=-73.0, alt_m=None, speed_mps=None, track_deg=None,
                   hdop=1.0, accuracy_m=None, quality="3d", satellites=8, source="gpsd",
                   sure=True) if self.found else None


def plain(warnings):
    """The warnings, with the sentence only the database can write said as the folder says it."""
    return [replace(warning, text=INTERRUPTED)
            if warning.text.startswith("Recording interrupted. The last save was at ") else warning
            for warning in warnings]


class Twin:
    """One drive told to a folder recorder and to a database recorder under one clock."""

    def __init__(self, root, clock, policy, **prefs):
        self.clock, self.policy = clock, policy
        self.prefs = dict(row_policy=policy, **prefs)
        self.position = Position(clock)
        self.health = {"disk_free_bytes": 2**40}
        self.store = SessionStore(root / "folder")
        self.home = root / "database"
        self.home.mkdir()
        self.survey = open_survey(self.home, app_version="")
        session = replace(self.store.create("live", "Walk"), sources=(SOURCE,), row_policy=policy)
        drive = begin(self.survey, policy)
        assert session.id == drive.id
        self.id = drive.id
        self.record(session, drive)

    def record(self, session, drive):
        self.folder = DriveRecorder(self.store, session, self.position, self.prefs, self.health)
        self.database = on_database(self.survey, drive, self.position, self.prefs, self.health)
        self.same()

    def both(self, method, *args, **options):
        one, other = (getattr(live, method)(*args, **options)
                      for live in (self.folder, self.database))
        assert one == other
        return one

    def hear(self, *sightings):
        for obs in sightings:
            self.both("on_observation", obs)

    def tick(self, seconds=4):
        self.clock[0] += seconds
        self.both("_sample_position")
        self.both("checkpoint")
        self.same()

    def refuse_one_save(self):
        def refused(*args):
            raise OSError("full")

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(self.store, "write_snapshot", refused)
            patch.setattr(self.survey, "flush", refused)
            self.clock[0] += 4
            self.both("checkpoint")
        self.both("counters")
        for live in (self.folder, self.database):
            assert NOT_SAVED in [warning.text for warning in live.warnings()]

    def rows(self):
        """What the two homes hold, stream by stream and table by table."""
        for name in ("observations", "alerts", "mesh_packets", "track"):
            entry = streams.stream(name)
            kept = self.store.read(self.id, name, 0, 50_000)
            assert kept.dropped == 0
            assert self.survey.page(self.id, entry, 0, 50_000).rows == kept.rows, name
        for name, table in streams.snapshots().items():
            kept = [row for _, row in self.store.read_snapshot(self.id, name).rows]
            assert list(self.survey.rows(self.id, table)) == kept, name
        cards = latest_alerts(Front(self.store, None, ""), self.id)
        assert [Alert.from_json(row) for row in self.survey.rows(self.id, LATEST)] == cards

    def same(self, interrupted=False):
        self.rows()
        one, other = self.store.load(self.id), self.survey.session(self.id)
        for name in ("state", "origin", "row_policy", "counts", "stopped_at", "sources"):
            assert getattr(one, name) == getattr(other, name), name
        assert one.next_index() == other.next_index()
        if one.state != "running":
            assert one.parts == other.parts
        assert plain(one.warnings) == plain(other.warnings)
        if interrupted:
            assert one.warnings[-1].text == INTERRUPTED
            assert f"The last save was at {self.saved_at()} UTC." in other.warnings[-1].text
        else:
            assert one == self.folder.session and other == self.database.session
            self.both("counters")
            assert plain(self.folder.warnings()) == plain(self.database.warnings())
        assert self.survey.check(self.id) == ()

    def saved_at(self):
        return f"{time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(self.clock[0]))}"

    def stop(self, keep=True):
        self.clock[0] += 1
        self.folder.finish(keep)
        saved = self.database.finish(keep)
        self.same()
        return saved

    def interrupt(self):
        """Drop both recorders, and open the two homes again."""
        del self.folder, self.database
        self.survey.close()
        self.recover()

    def fallen(self, root):
        """What a computer that stops now leaves, opened from a copy."""
        other = copy(self)
        shutil.copytree(self.store.root, root / "folder")
        other.store, other.home = SessionStore(root / "folder"), root / "database"
        shutil.copytree(self.home, other.home, ignore=shutil.ignore_patterns("*.lock", "*-shm"))
        other.recover()
        return other

    def recover(self):
        recover(self.store, self.id, restore_parts=True)
        self.survey = open_survey(self.home, app_version="")
        assert self.survey.opened.interrupted == (self.id,)
        self.same(interrupted=True)

    def resume(self):
        self.record(self.store.load(self.id), self.survey.session(self.id))


@pytest.fixture
def twin(tmp_path, clock):
    made = []

    def make(policy="representative", **prefs):
        root = tmp_path / str(len(made))
        root.mkdir()
        made.append(Twin(root, clock, policy, **prefs))
        return made[-1]

    yield make
    for one in made:
        one.survey.close()


def choices(twin):
    """Choices that are made, bettered, replaced and withdrawn between saves."""
    at = twin.clock[0]
    twin.hear(sighting(at, 9), placed(at, 1, -70), placed(at, 2, -60), placed(at + 1, 2, -80))
    yield twin.tick()
    twin.hear(placed(at + 2, 1, -65), placed(at + 2, 2, -85), placed(at + 3, 3, -50, name=""),
              sighting(at + 3, 9))
    yield twin.tick()
    # A placed sample with a known radius ends the choice that had none.
    twin.hear(placed(at + 5, 2, -55, accuracy=5.0), placed(at + 6, 3, -90, name=""))
    yield twin.tick()
    twin.hear(placed(at + 9, 3, -70, name="Harbour", auth="[WPA2-PSK-CCMP][ESS]"),
              placed(at + 9, 1, -65))
    yield twin.tick()
    yield twin.tick()


def bluetooth(twin):
    """A label names a device that has no address, and a name does where there is no label."""
    at = twin.clock[0]
    first = placed(at, 0, -60, kind="ble", address=None, label="North", name="")
    named = replace(first, label=None, name="West")
    twin.hear(first, named, replace(first, kind="bt"), replace(first, address="AA:00:00:00:00:01"))
    yield twin.tick()
    twin.hear(replace(first, heard_at=at + 1, rssi=-70, name="Beacon"),
              replace(named, heard_at=at + 1, rssi=-40, label="West", name="Beacon"))
    yield twin.tick()


def rolling(twin):
    """A part that is full twice, once in the middle of a batch."""
    at = twin.clock[0]
    limit = twin.prefs["part_rows"]
    twin.hear(*(placed(at + i, i, -50 - i % 9) for i in range(limit - 1)), sighting(at, 90))
    yield twin.tick()
    twin.hear(*(placed(at + i, i, -40 - i % 9) for i in range(limit + 2)))
    yield twin.tick()
    twin.hear(placed(at + 60, 1, -30))
    yield twin.tick()


def settling(twin):
    """The full policy holds the strongest and the weakest back until the device falls silent."""
    at = twin.clock[0]
    twin.hear(placed(at, 40, -60), placed(at + 1, 40, -62), placed(at, 41, -60))
    yield twin.tick()
    twin.hear(placed(at + 2, 40, -58), placed(at + 3, 40, -63), placed(at + 3, 41, -59))
    yield twin.tick()
    # The strongest settles with its place, and the weakest keeps its own.
    twin.hear(placed(at + 5, 40, -50), placed(at + 6, 41, -57))
    yield twin.tick()
    yield twin.tick(60)
    yield twin.tick(130)
    twin.hear(placed(at + 210, 40, -64), placed(at + 211, 41, -61))
    yield twin.tick()


def ignoring(twin):
    at = twin.clock[0]
    twin.hear(sighting(at, 5, name="Private"), sighting(at, 6))
    yield twin.tick()


def position(twin):
    """A position that is found, lost for long enough to say so, and found again."""
    twin.position.found = True
    twin.hear(sighting(twin.clock[0], 11))
    yield twin.tick()
    twin.position.found = False
    twin.hear(sighting(twin.clock[0], 11))
    for _ in range(5):
        yield twin.tick(5)
    assert any("Position lost" in warning.text for warning in twin.database.warnings())
    twin.position.found = True
    yield twin.tick()
    twin.hear(sighting(twin.clock[0], 12))
    yield twin.tick()
    assert not any("Position lost" in warning.text for warning in twin.database.warnings())
    twin.position.found = False


def alerts(twin):
    at = twin.clock[0]
    first = an_alert(1, at, f"alert-{at}")
    assert not twin.both("update_alert", first)
    twin.both("on_alert", first)
    twin.both("on_alert", an_alert(1, at, f"other-{at}"))
    assert twin.both("update_alert", replace(first, count=2, last_seen=at + 2))
    assert twin.both("update_alert", replace(first, count=3, last_seen=at + 3))
    yield twin.tick()
    assert not twin.both("update_alert", replace(first, count=3, last_seen=at + 9))
    assert not twin.both("update_alert", replace(first, count=9, session_id="another"))
    assert twin.both("update_alert", replace(first, count=4, last_seen=at + 4))
    yield twin.tick()


def tables(twin):
    """Rows that are replaced, and, where the tables are small, keys that retire and return."""
    at = twin.clock[0]
    for index in range(4):
        twin.both("on_aircraft", a_plane(at + index, f"ABC00{index}"))
        twin.both("on_mesh_node", a_peer(at + index, f"0000000{index}"))
        twin.both("on_mesh_packet", a_packet(at, index + 1))
    yield twin.tick()
    twin.both("on_aircraft", a_plane(at + 5, "ABC002", 2))
    twin.both("on_mesh_node", a_peer(at + 5, "00000000", 2))
    yield twin.tick()
    # One new key retires another, which returns before the save.
    twin.both("on_aircraft", a_plane(at + 6, "ABC007"))
    twin.both("on_aircraft", a_plane(at + 7, "ABC001", 3))
    twin.both("on_aircraft", a_plane(at + 8, "ABC003", 3))
    twin.both("on_aircraft", a_plane(at + 9, "ABC002", 3))
    yield twin.tick()
    for index in (8, 9, 7, 8):
        twin.both("on_aircraft", a_plane(at + 12 + index, f"ABC00{index}"))
    yield twin.tick()


def losses(twin):
    twin.both("count_lost", 3)
    yield twin.tick()
    twin.both("count_lost", 0, unsettled=True)
    twin.both("count_alerts", delayed=1, dropped=2, suppressed=3)
    twin.hear(replace(sighting(twin.clock[0], 20), name="\ud800"), sighting(twin.clock[0], 21))
    yield twin.tick()


def refused(twin):
    """One save the disk refuses, with more heard before the next."""
    at = twin.clock[0]
    twin.hear(placed(at, 30, -60), sighting(at, 31))
    twin.both("on_aircraft", a_plane(at, "ABC00A"))
    twin.refuse_one_save()
    twin.hear(placed(at + 1, 30, -50), sighting(at + 1, 32))
    twin.both("on_aircraft", a_plane(at + 1, "ABC00A", 2))
    yield twin.tick()


def battery(twin):
    twin.hear(sighting(twin.clock[0], 35))
    twin.health["battery_percent"] = 4
    yield twin.tick()
    assert any("Low battery" in warning.text for warning in twin.database.warnings())
    twin.health["battery_percent"] = 50
    yield twin.tick()


SCRIPTS = (choices, bluetooth, rolling, settling, ignoring, position, alerts, tables, losses,
           refused, battery)


def everything(twin):
    for script in SCRIPTS:
        yield from script(twin)


POLICIES = pytest.mark.parametrize("policy", ["representative", "full"])


@POLICIES
@pytest.mark.parametrize("keep", [True, False])
@pytest.mark.parametrize("script", [*SCRIPTS, everything], ids=lambda script: script.__name__)
def test_the_two_homes_agree(twin, monkeypatch, script, policy, keep):
    monkeypatch.setattr(recorder, "_SNAPSHOT_LIMIT", 3)
    small = script in (rolling, everything)
    pair = twin(policy, ignore=["Private"], part_rows=9 if small else 50_000)
    for _ in script(pair):
        pass
    pair.hear(placed(pair.clock[0], 1, -45), sighting(pair.clock[0], 50))
    saved = pair.stop(keep)
    assert saved.state == ("stopped" if keep else "discarded")
    assert saved.parts and all(part.state == "complete" for part in saved.parts)


@POLICIES
def test_interrupted_at_any_tick_the_two_homes_agree(twin, tmp_path, monkeypatch, policy):
    monkeypatch.setattr(recorder, "_SNAPSHOT_LIMIT", 3)
    pair = twin(policy, ignore=["Private"], part_rows=9)
    for tick, _ in enumerate(everything(pair)):
        with closing(pair.fallen(tmp_path / f"fallen-{tick}").survey):
            pass
    assert tick > 30


@POLICIES
@pytest.mark.parametrize("ends", ["stopped", "interrupted"])
def test_a_resumed_drive_agrees_and_reads_no_stream(twin, monkeypatch, policy, ends):
    monkeypatch.setattr(recorder, "_SNAPSHOT_LIMIT", 3)
    pair = twin(policy, ignore=["Private"], part_rows=9)
    for _ in everything(pair):
        pass
    pair.stop() if ends == "stopped" else pair.interrupt()
    asked = []
    for name in ("page", "rows", "lines"):
        ask = getattr(Survey, name)
        monkeypatch.setattr(Survey, name, lambda store, id, source, *args, _ask=ask, **options: (
            asked.append(source), _ask(store, id, source, *args, **options))[1])
    with monkeypatch.context() as patch:
        patch.setattr(Twin, "same", lambda self: None)
        pair.resume()
    assert asked and not any(isinstance(source, Stream) for source in asked)
    pair.same()
    known = latest_alerts(Front(pair.store, None, ""), pair.id)[0]
    assert not pair.both("update_alert", known)
    assert pair.both("update_alert", replace(known, count=known.count + 1))
    for _ in everything(pair):
        pass
    pair.stop()


@pytest.fixture(params=["folder", "database"])
def home(request, tmp_path, survey):
    """A recorder on either home, and what that home holds of its sightings."""
    def make(policy):
        if request.param == "folder":
            store = SessionStore(tmp_path)
            live = DriveRecorder(store, store.create("live", "Walk"), None,
                                 {"row_policy": policy}, None)
            return live, lambda: (store.load(live.session.id),
                                  store.read(live.session.id, "observations", 0, 10).rows)
        live = on_database(survey, begin(survey, policy))
        return live, lambda: (survey.session(live.session.id),
                              survey.page(live.session.id, OBSERVATIONS).rows)
    return make


@POLICIES
@pytest.mark.parametrize("known", [False, True], ids=["unplaced", "placed"])
@pytest.mark.parametrize("spoiled", [
    {"name": "\ud800"}, {"rssi": float("nan")}, {"auth_raw": {"auth": b"x"}},
    {"name": "x" * MAX_BODY},
], ids=["text", "number", "bytes", "length"])
def test_one_sighting_that_cannot_be_written_costs_itself_alone(home, policy, known, spoiled):
    live, kept = home(policy)
    heard = [(placed if known else sighting)(100 + i, i) for i in range(5)]
    heard[1] = replace(heard[1], **spoiled)
    for obs in heard[:4]:
        live.on_observation(obs)
    live.checkpoint()
    assert live.counters()["dropped"] == 1
    assert [w.text for w in live.warnings()] == [FULL]
    live.on_observation(heard[4])
    saved = live.finish(True)
    assert (saved.state, saved.counts["rows"], saved.counts["dropped"]) == ("stopped", 4, 1)
    assert [w.text for w in saved.warnings] == [FULL]
    stored, rows = kept()
    assert stored == saved
    assert live.counters()["stored"] == sum(part.rows for part in saved.parts) == len(rows)
    assert [(row["heard_at"], row["seq"]) for row in rows] == [
        (100, 1), (102, 2), (103, 3), (104, 4)]


def test_a_sighting_that_cannot_be_written_changes_nothing_of_its_device(home):
    live, kept = home("representative")
    live.on_observation(placed(100, rssi=-60))
    live.on_observation(placed(101, rssi=-40, name="\ud800"))
    assert live.finish(True).counts["dropped"] == 1
    _, (row,) = kept()
    assert (row["rssi"], row["name"]) == (-60, "test")


@POLICIES
@pytest.mark.parametrize("known", [False, True], ids=["unplaced", "placed"])
def test_a_sighting_over_the_longest_line_costs_itself_alone(home, policy, known):
    live, kept = home(policy)
    make = placed if known else sighting

    def long(index, length):
        obs = make(100 + index, index).kept_as(session_id=live.session.id, seq=index + 1)
        spare = length - len(recorder._encode(obs.to_json()))
        return replace(obs, name=obs.name + "x" * spare)

    for obs in (make(100, 0), long(1, LONGEST), long(2, LONGEST + 1), make(103, 3)):
        live.on_observation(obs)
    saved = live.finish(True)
    _, rows = kept()
    assert [row["heard_at"] for row in rows] == [100, 101, 103]
    assert (saved.counts["rows"], saved.counts["dropped"]) == (len(rows), 1)
    assert [w.text for w in saved.warnings] == [FULL]


def test_long_words_of_three_sightings_fit_in_one_line(home, survey):
    live, kept = home("representative")
    long = "x" * (LONGEST - 1500)
    live.on_observation(placed(100, rssi=-40, rcois=long))
    live.on_observation(placed(101, rssi=-60, name=long))
    live.on_observation(placed(102, rssi=-55, name="", auth=long))
    saved = live.finish(True)
    _, rows = kept()
    strong, = (row for row in rows if row["heard_at"] == 100)
    assert strong["rcois"] == strong["name"] == strong["auth"] == long
    assert (saved.counts["rows"], saved.counts["dropped"]) == (len(rows), 0)
    if live.survey is not None:
        assert survey.check(saved.id) == ()


@POLICIES
@pytest.mark.parametrize("ends", ["stopped", "interrupted"])
def test_a_drive_says_how_many_long_sightings_it_left_out(tmp_path, policy, ends):
    huge = "x" * 360_000
    with closing(open_survey(tmp_path, app_version="")) as store:
        drive = begin(store, policy)
        live = on_database(store, drive)
        for obs in (placed(100, rssi=-40, rcois=huge), placed(101, rssi=-60, name=huge),
                    placed(102, rssi=-55, name="", auth=huge), sighting(103, 2)):
            live.on_observation(obs)
        if ends == "stopped":
            live.finish(True)
        else:
            live.checkpoint()
    with closing(open_survey(tmp_path, app_version="")) as store:
        stored = store.session(drive.id)
        rows = list(store.rows(drive.id, OBSERVATIONS))
        assert [row["heard_at"] for row in rows] == [103]
        assert (stored.counts["rows"], stored.counts["dropped"]) == (len(rows), 3)
        assert FULL in [w.text for w in stored.warnings]
        assert store.check(drive.id) == ()


def spoil(record, name="\ud800"):
    """The same aircraft or node, whose line cannot be written."""
    return replace(record, **{"callsign" if isinstance(record, Aircraft) else "name": name})


def test_a_table_row_that_cannot_be_written_costs_itself_alone(home, monkeypatch):
    live, kept = home("representative")
    raised, warn = [], live._warn

    def warned(code, text, *args, **options):
        before = live._warnings.get(text)
        warn(code, text, *args, **options)
        if live._warnings[text] is not before:
            raised.append(text)

    monkeypatch.setattr(live, "_warn", warned)
    live.on_observation(sighting(100))
    live.on_aircraft(a_plane(100, "ABC001"))
    live.on_aircraft(spoil(a_plane(100, "ABC002")))
    live.checkpoint()
    live.on_observation(sighting(101, 1))
    live.on_aircraft(a_plane(101, "ABC003"))
    saved = live.finish(True)
    assert raised == [FULL]
    assert [w.text for w in saved.warnings] == [FULL]
    counts = saved.counts
    assert (saved.state, counts["rows"], counts["aircraft"], counts["dropped"]) == (
        "stopped", 2, 2, 1)
    stored, rows = kept()
    assert stored == saved
    assert [row["heard_at"] for row in rows] == [100, 101]
    if live.survey is None:
        planes = [row for _, row in live.store.read_snapshot(saved.id, AIRCRAFT.name).rows]
    else:
        planes = list(live.survey.rows(saved.id, AIRCRAFT))
    assert [row["icao"] for row in planes] == ["ABC001", "ABC003"]


@pytest.mark.parametrize("make, table, count, key", [
    (a_plane, AIRCRAFT, "aircraft", "{:06X}"), (a_peer, MESH_NODES, "mesh", "{:08x}"),
], ids=["plane", "node"])
@pytest.mark.parametrize("limit", [1, recorder._SNAPSHOT_LIMIT], ids=["one", "the bound"])
def test_a_refused_table_row_is_lost_once(
        tmp_path, monkeypatch, make, table, count, key, limit):
    monkeypatch.setattr(recorder, "_SNAPSHOT_LIMIT", limit)
    sent = []
    with closing(open_survey(tmp_path, app_version="")) as store:
        drive = begin(store)
        live = on_database(store, drive)
        flush = store.flush
        monkeypatch.setattr(store, "flush", lambda batch: sent.append(
            len(batch.tables[table])) or flush(batch))
        live._put(table, spoil(make(100, key.format(limit))))
        live.checkpoint()
        assert store.session(drive.id).counts["dropped"] == 1
        for index in range(limit):
            live._put(table, make(101, key.format(index)))
        live.finish(True)
    with closing(open_survey(tmp_path, app_version="")) as store:
        counts = store.session(drive.id).counts
        assert (counts["dropped"], counts[count]) == (1, limit)
        assert len(list(store.rows(drive.id, table))) == limit
        assert store.check(drive.id) == ()
    assert sent == [0, limit]


@pytest.mark.parametrize("over", [0, 1])
def test_a_table_row_over_the_longest_line_takes_no_place(survey, over):
    live = on_database(survey, begin(survey))
    plane = a_plane(100)
    spare = MAX_BODY - len(recorder._encode(plane.to_json()))
    live.on_aircraft(spoil(plane, "x" * (spare + over)))
    counts = live.finish(True).counts
    held = len(list(survey.rows(live.session.id, AIRCRAFT)))
    assert (held, counts["aircraft"], counts["dropped"]) == (1 - over, 1 - over, over)


def test_a_plane_that_comes_again_good_is_held(home):
    live, _ = home("representative")
    live.on_aircraft(spoil(a_plane(100)))
    live.on_aircraft(a_plane(101))
    counts = live.finish(True).counts
    assert (counts["aircraft"], counts["dropped"]) == (1, 1)


def test_a_plane_refused_under_a_standing_warning_is_stored_by_the_next_tick(survey, clock):
    drive = begin(survey)
    live = on_database(survey, drive)
    live.count_lost(1)
    live.checkpoint()
    live.on_aircraft(spoil(a_plane(100)))
    turns = []

    def turn(seconds):
        turns.append(survey.session(drive.id).counts["dropped"])
        clock[0] += 1
        return len(turns) == 6

    stop = Mock()
    stop.wait.side_effect = turn
    stop.is_set.return_value = False
    recorder._upkeep(lambda: live, stop)
    assert turns == [1, 1, 1, 1, 2, 2]


@pytest.mark.parametrize("refused", [False, True])
def test_what_a_caller_changes_later_is_not_in_the_save(twin, refused):
    pair = twin()
    at = pair.clock[0]
    packet = replace(a_packet(at), decoded={"text": ["first"]})
    alert = replace(an_alert(1, at), receiver={"lat": 1.0, "lon": 2.0})
    peer = replace(a_peer(at), reported={"lat": 1.0, "lon": 2.0, "time": at})
    heard = replace(sighting(at), auth_raw={"auth": 1, "pairwise": 2, "group": 3})
    pair.both("on_mesh_packet", packet)
    pair.both("on_alert", alert)
    pair.both("on_mesh_node", peer)
    pair.hear(heard)
    if refused:
        pair.refuse_one_save()
    packet.decoded["text"].append("second")
    alert.receiver["lat"] = peer.reported["lat"] = 9.0
    heard.auth_raw["auth"] = 9
    pair.tick()
    for entry, name, value in ((streams.MESH_PACKETS, "decoded", {"text": ["first"]}),
                               (ALERTS, "receiver", {"lat": 1.0, "lon": 2.0}),
                               (MESH_NODES, "reported", {"lat": 1.0, "lon": 2.0, "time": at}),
                               (OBSERVATIONS, "auth_raw", {"auth": 1, "pairwise": 2, "group": 3})):
        row, = pair.survey.rows(pair.id, entry)
        assert row[name] == value


@pytest.mark.parametrize("saves", [1, 2])
def test_a_merged_sighting_keeps_the_words_it_was_heard_with(survey, saves):
    drive = begin(survey)
    live = on_database(survey, drive)
    live.on_observation(placed(100, rssi=-40, name="Old"))
    if saves == 2:
        live.checkpoint()
    live.on_observation(placed(101, rssi=-60, name="New", auth="[WPA2-PSK-CCMP][ESS]"))
    live.finish(True)
    words = [(row["name"], row["auth"]) for row in survey.rows(drive.id, OBSERVATIONS)]
    heard = [(row["name"], row["auth"])
             for row in survey.rows(drive.id, OBSERVATIONS, as_heard=True)]
    assert words == [("New", "[WPA2-PSK-CCMP][ESS]")] * 2
    assert heard == [("Old", ""), ("New", "[WPA2-PSK-CCMP][ESS]")]


def test_no_handler_waits_for_a_flush(survey, monkeypatch):
    live = on_database(survey, begin(survey))
    entered, answer = Event(), Event()
    flush = survey.flush

    def slow(batch):
        entered.set()
        assert answer.wait(30)
        return flush(batch)

    monkeypatch.setattr(survey, "flush", slow)
    live.on_observation(sighting(100))
    with ThreadPoolExecutor(2) as pool:
        saving = pool.submit(live.checkpoint)
        try:
            assert entered.wait(10)
            for call in (lambda: live.on_observation(sighting(101, 1)),
                         lambda: live.on_alert(an_alert()), live.counters,
                         lambda: live.count_lost(1), lambda: live.count_alerts(delayed=1)):
                pool.submit(call).result(10)
            assert live._writer.locked() and not saving.done()
        finally:
            answer.set()
        saving.result(10)
    counts = live.finish(True).counts
    assert [counts[name] for name in ("rows", "alerts", "dropped", "alert_delayed")] == [2, 1, 1, 1]


def upkeep(live):
    """One turn of the upkeep, by hand."""
    stop = Mock()
    stop.wait.side_effect = [False, True]
    stop.is_set.return_value = False
    recorder._upkeep(lambda: live, stop)


def test_a_refused_flush_is_sent_again_as_it_was(survey, monkeypatch, clock):
    drive = begin(survey)
    live = on_database(survey, drive)
    sent, fail = [], [True]
    flush = survey.flush

    def once(batch):
        sent.append(batch)
        if fail and fail.pop():
            raise OSError("full")
        return flush(batch)

    monkeypatch.setattr(survey, "flush", once)
    live.on_observation(placed(100, 1))
    live.on_observation(sighting(100, 2))
    before = survey.revision(drive.id)
    clock[0] += 4
    live.checkpoint()
    assert [w.text for w in live.warnings()] == [NOT_SAVED, INCOMPLETE]
    assert survey.revision(drive.id) == before
    live.on_observation(sighting(101, 3))
    clock[0] += 4
    live.checkpoint()
    first, again, new = sent
    assert again is first and again.taken_at == STARTED + 4
    assert new.token != first.token and new.taken_at == STARTED + 8
    assert [w.text for w in live.warnings()] == [INCOMPLETE]
    rows = survey.page(drive.id, OBSERVATIONS).rows
    assert [(row["heard_at"], row["seq"]) for row in rows] == [(100, 1), (101, 2)]
    assert live.finish(True).counts["rows"] == 3
    assert len(survey.page(drive.id, OBSERVATIONS).rows) == 3


def test_a_low_battery_save_that_is_refused_is_told_and_goes_again(survey, monkeypatch):
    drive = begin(survey)
    health = {"disk_free_bytes": 2**40}
    live = on_database(survey, drive, health=health)
    live.on_observation(sighting(100))
    failed = "Low battery. Save failed."
    with monkeypatch.context() as patch:
        patch.setattr(survey, "flush", Mock(side_effect=OSError("full")))
        live.checkpoint()
        # This batch was made before the battery ran low, so it does not say that it did.
        health["battery_percent"] = 4
        live.checkpoint()
        assert [w.text for w in live.warnings()] == [NOT_SAVED, INCOMPLETE, failed]
    live.checkpoint()
    texts = [INCOMPLETE, "Low battery. Recording saved."]
    assert [w.text for w in live.warnings()] == texts
    assert [w.text for w in survey.session(drive.id).warnings] == texts
    live.finish(True)


def test_the_time_of_the_last_save_stays_when_a_flush_is_refused(tmp_path, monkeypatch, clock):
    with closing(open_survey(tmp_path, app_version="")) as store:
        drive = begin(store)
        live = on_database(store, drive)
        clock[0] += 60
        live.on_observation(sighting(100))
        monkeypatch.setattr(store, "flush", Mock(side_effect=OSError("full")))
        live.checkpoint()
    with closing(open_survey(tmp_path, app_version="")) as store:
        warning, = store.session(drive.id).warnings
        when = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(STARTED))
        assert f"The last save was at {when} UTC." in warning.text


def test_a_change_is_stored_by_the_tick_after_four_seconds(survey, monkeypatch, clock):
    drive = begin(survey)
    live = on_database(survey, drive)
    live.on_observation(sighting(100))
    turns = []

    def turn(seconds):
        turns.append(len(survey.page(drive.id, OBSERVATIONS).rows))
        clock[0] += 1
        return len(turns) == 7

    stop = Mock()
    stop.wait.side_effect = turn
    stop.is_set.return_value = False
    recorder._upkeep(lambda: live, stop)
    assert turns == [0, 0, 0, 0, 1, 1, 1]


def test_a_fault_of_the_batch_is_told_once_and_the_upkeep_lives(survey, monkeypatch, clock, caplog):
    drive = begin(survey)
    live = on_database(survey, drive, held=True)
    live.on_observation(sighting(100))
    with monkeypatch.context() as patch:
        patch.setattr(survey, "flush", Mock(side_effect=TypeError("a row is a dict")))
        for _ in range(3):
            upkeep(live)
    faults = [entry for entry in caplog.records if entry.exc_info]
    assert len(faults) == 1 and faults[0].levelno == logging.ERROR
    assert NOT_SAVED in [w.text for w in live.warnings()]
    upkeep(live)
    assert len(survey.page(drive.id, OBSERVATIONS).rows) == 1


@pytest.mark.parametrize("held", [False, True])
def test_the_database_home_touches_no_folder(survey, monkeypatch, held):
    drive = begin(survey)
    live = on_database(survey, drive, held=held)
    live.on_observation(sighting(100))
    live.on_alert(an_alert())
    live.on_aircraft(a_plane(100))
    # The free space asked for is that of the folder the database is in.
    asked = []
    monkeypatch.setattr(recorder.shutil, "disk_usage",
                        lambda folder: asked.append(folder) or SimpleNamespace(free=2**40))
    assert live.evidence.append(an_alert()) is True
    survey.opened = replace(survey.opened, private=False)
    assert live.evidence.append(an_alert()) is False
    live.checkpoint()
    assert [w.text for w in live.warnings()] == [NO_EVIDENCE]
    saved = live.finish(True)
    assert [w.text for w in saved.warnings] == [NO_EVIDENCE]
    assert len(list(survey.lines(saved.id, streams.EVIDENCE))) == 1
    assert set(asked) == {survey.folder}
    again = on_database(survey, saved)
    again.finish(False)
    assert not (survey.folder / "sessions").exists()


def test_a_held_drive_is_stored_with_the_first_thing_heard(tmp_path, clock):
    with closing(open_survey(tmp_path, app_version="")) as store:
        heard, published, empty = begin(store), begin(store), begin(store)
        live = on_database(store, heard, held=True)
        live.checkpoint()
        assert store.revision(heard.id) == 0 and store.session(heard.id).state == "waiting"
        live.on_observation(sighting(100))
        live.checkpoint()
        assert store.session(heard.id).state == "running"
        assert live.refuse().state == "stopped"

        live = on_database(store, published, held=True)
        live.publish()
        assert store.session(published.id) == live.session
        assert live.session.state == "running"
        live.finish(True)

        live = on_database(store, empty, held=True)
        clock[0] += 5
        assert live.refuse() is None and live.refuse() is None
        assert DriveRecorder.active(live.store, empty.id) is None
        left = store.session(empty.id)
        assert (left.state, left.stopped_at) == ("discarded", clock[0])
    with closing(open_survey(tmp_path, app_version="")) as store:
        assert store.opened.interrupted == ()


def test_an_empty_refusal_the_disk_refuses_is_logged(survey, monkeypatch, caplog):
    live = on_database(survey, begin(survey), held=True)
    monkeypatch.setattr(survey, "flush", Mock(side_effect=OSError("full")))
    assert live.refuse() is None
    assert "Could not discard the empty drive." in caplog.text


def test_a_first_save_the_disk_refuses_goes_again_as_it_was(survey, monkeypatch):
    drive = begin(survey)
    live = on_database(survey, drive, held=True)
    live.on_observation(sighting(100))
    flush = Mock(side_effect=OSError("full"))
    with monkeypatch.context() as patch:
        patch.setattr(survey, "flush", flush)
        live.checkpoint()
        live.checkpoint()
        assert live.counters()["pending"] == 1
    first, again = [call.args[0] for call in flush.call_args_list]
    assert again is first and survey.session(drive.id).state == "waiting"
    assert live.refuse().state == "stopped"
    assert len(survey.page(drive.id, OBSERVATIONS).rows) == 1


@pytest.mark.parametrize("case", ["reads only", "policy", "subclass"])
def test_what_the_database_home_refuses(tmp_path, survey, case):
    class Counting(DriveRecorder):
        pass

    drive = begin(survey)
    before = survey.revision(drive.id)
    kind, store, prefs = DriveRecorder, survey, {}
    if case == "reads only":
        store = open_survey(tmp_path, app_version="")
        error, said = OSError, store.opened.read_only
        assert said
    elif case == "policy":
        prefs = {"row_policy": "full"}
        error, said = ValueError, "This drive keeps its row policy."
    else:
        kind = Counting
        error, said = ValueError, "This recorder keeps totals that only a drive folder holds."
    home = object()
    with pytest.raises(error) as refused:
        kind(home, drive, None, prefs, None, survey=store)
    assert str(refused.value) == said
    assert survey.revision(drive.id) == before
    assert DriveRecorder.active(home, drive.id) is None
    if store is not survey:
        store.close()


def test_a_row_the_store_could_not_keep_is_counted(survey):
    drive = begin(survey)
    at = [100.0]
    position = SimpleNamespace(nearest=lambda heard: None, current=lambda: SimpleNamespace(
        time_utc=at[0], lat=float("nan"), lon=2.0, alt_m=None, speed_mps=None, accuracy_m=None))
    live = on_database(survey, drive, position)
    for lost in (1, 2):
        at[0] += 1
        live._sample_position()
        live.checkpoint()
        live.checkpoint()
        stored = survey.session(drive.id)
        assert stored.counts["dropped"] == lost
        assert [w.text for w in stored.warnings] == [FULL]
    at[0] += 1
    live._sample_position()
    saved = live.finish(True)
    assert survey.session(drive.id) == saved
    assert (saved.state, saved.counts["dropped"]) == ("stopped", 3)
    assert live.counters()["dropped"] == 3
    assert survey.page(drive.id, TRACK).rows == []


@pytest.mark.parametrize("ends", ["stopped", "interrupted"])
def test_a_loss_is_in_the_save_that_lost_the_row(tmp_path, monkeypatch, ends):
    spoiled = SimpleNamespace(time_utc=100.0, lat=float("nan"), lon=2.0, alt_m=None,
                              speed_mps=None, accuracy_m=None)
    with closing(open_survey(tmp_path, app_version="")) as store:
        drive = begin(store)
        live = on_database(store, drive)
        live._track(spoiled)
        live.on_mesh_packet(replace(a_packet(100), decoded={"raw": b"x"}))
        live.on_aircraft(replace(a_plane(100), callsign="\ud800"))
        live.on_observation(sighting(100))
        # The disk takes one more save and then no other.
        flush, taken = store.flush, []

        def once(batch):
            taken.append(batch)
            if len(taken) > 1:
                raise OSError("full")
            return flush(batch)

        monkeypatch.setattr(store, "flush", once)
        if ends == "stopped":
            saved = live.finish(True)
            assert saved == store.session(drive.id) and saved.state == "stopped"
        else:
            live.checkpoint()
        assert live.counters()["dropped"] == 3
    with closing(open_survey(tmp_path, app_version="")) as store:
        stored = store.session(drive.id)
        assert (stored.counts["dropped"], stored.counts["rows"]) == (3, 1)
        assert FULL in [w.text for w in stored.warnings]
        assert store.check(drive.id) == ()


def lose_a_point(monkeypatch, store, live):
    """Hear a point whose line fails only when the store makes it. Gives the batches sent."""
    live._track(SimpleNamespace(time_utc=100.0, lat=1.0, lon=2.0, alt_m=None,
                                speed_mps=None, accuracy_m=None))
    flush, line, sent, inside = store.flush, TrackPoint.to_json, [], []

    def flushed(batch):
        sent.append(batch)
        inside.append(batch)
        try:
            return flush(batch)
        finally:
            inside.clear()

    def fails_in_the_store(point):
        if inside:
            raise MemoryError
        return line(point)

    monkeypatch.setattr(store, "flush", flushed)
    monkeypatch.setattr(TrackPoint, "to_json", fails_in_the_store)
    return sent


def test_a_loss_only_the_store_finds_at_a_stop_is_in_the_stored_drive(survey, monkeypatch):
    drive = begin(survey)
    live = on_database(survey, drive)
    live.on_observation(sighting(100))
    sent = lose_a_point(monkeypatch, survey, live)
    saved = live.finish(True)
    assert len(sent) == 1
    assert saved == survey.session(drive.id)
    assert (saved.state, saved.counts["dropped"]) == ("stopped", 1)
    assert [w.text for w in saved.warnings] == [FULL]
    assert live.counters()["dropped"] == 1


def test_a_loss_only_the_store_finds_outlives_an_interruption(tmp_path, monkeypatch):
    with closing(open_survey(tmp_path, app_version="")) as store:
        drive = begin(store)
        live = on_database(store, drive)
        sent = lose_a_point(monkeypatch, store, live)
        live.checkpoint()
        assert len(sent) == 1
    with closing(open_survey(tmp_path, app_version="")) as store:
        assert store.opened.interrupted == (drive.id,)
        stored = store.session(drive.id)
        assert stored.counts["dropped"] == 1
        assert FULL in [w.text for w in stored.warnings]


def test_a_loss_only_the_store_finds_is_counted_once(survey, monkeypatch):
    drive = begin(survey)
    live = on_database(survey, drive)
    lose_a_point(monkeypatch, survey, live)
    for index in range(3):
        live.checkpoint()
        stored = survey.session(drive.id)
        assert stored.counts["dropped"] == live.counters()["dropped"] == 1
        assert [w.text for w in stored.warnings] == [FULL]
        live.on_observation(sighting(101 + index, index))
    assert live.finish(True).counts["dropped"] == 1


@pytest.mark.parametrize("ends", ["stopped", "interrupted"])
@pytest.mark.parametrize("read", [True, False], ids=["acknowledged", "unread"])
def test_a_loss_after_a_warning_was_read_is_warned_of_again(tmp_path, clock, ends, read):
    with closing(open_survey(tmp_path, app_version="")) as store:
        drive = begin(store)
        live = on_database(store, drive)
        live.count_lost(1)
        live.checkpoint()
        first, = live.warnings()
        if read:
            row, = live.warning_snapshot()["warnings"]
            assert live.acknowledge_warning(row["occurrence"])
            live.checkpoint()
            assert store.session(drive.id).warnings[0].acknowledged
        clock[0] += 4
        live.on_mesh_packet(replace(a_packet(clock[0]), decoded={"value": "\ud800"}))
        live.on_mesh_packet(a_packet(clock[0], 2))
        if ends == "stopped":
            live.finish(True)
        else:
            live.checkpoint()
        fresh, = live.warnings()
        assert not fresh.acknowledged and (fresh == first) != read
    with closing(open_survey(tmp_path, app_version="")) as store:
        stored = store.session(drive.id)
        warning, = (one for one in stored.warnings if one.text == FULL)
        assert not warning.acknowledged and (warning == first) != read
        assert stored.counts["dropped"] == 2
        assert len(list(store.rows(drive.id, streams.MESH_PACKETS))) == 1


@pytest.mark.parametrize("written", [False, True], ids=["before the save", "after it"])
def test_a_save_with_losses_whose_answer_is_lost_counts_them_once(
        tmp_path, clock, monkeypatch, written):
    with closing(open_survey(tmp_path, app_version="")) as store:
        drive = begin(store)
        live = on_database(store, drive)
        live.on_mesh_packet(replace(a_packet(clock[0]), decoded={"value": "\ud800"}))
        live.on_observation(replace(sighting(clock[0]), name="x" * LONGEST))
        live.on_observation(sighting(clock[0], 1))
        flush, sent = store.flush, []

        def unsure(batch):
            sent.append(batch)
            if len(sent) == 1:
                if written:
                    flush(batch)
                raise OSError("interrupted")
            return flush(batch)

        monkeypatch.setattr(store, "flush", unsure)
        live.checkpoint()
        live.on_observation(sighting(clock[0] + 1, 2))
        live.on_mesh_packet(a_packet(clock[0] + 1, 2))
        live.finish(True)
        assert sent[0] is sent[1] and len(sent) == 3
        assert live.counters()["dropped"] == 2
    with closing(open_survey(tmp_path, app_version="")) as store:
        stored = store.session(drive.id)
        rows = list(store.rows(drive.id, OBSERVATIONS))
        assert (stored.counts["dropped"], stored.counts["rows"], len(rows)) == (2, 2, 2)
        assert len(list(store.rows(drive.id, streams.MESH_PACKETS))) == 1
        assert [w.text for w in stored.warnings].count(FULL) == 1
        assert store.check(drive.id) == ()


def test_the_notice_passes_the_sentence_the_store_wrote(tmp_path):
    with closing(open_survey(tmp_path, app_version="")) as store:
        drive = begin(store)
        on_database(store, drive)
    with closing(open_survey(tmp_path, app_version="")) as store:
        found = store.session(drive.id)
        warning, = found.warnings
        assert warning.text.startswith("Recording interrupted. The last save was at ")
        book = NoticeBook()
        live = on_database(store, found, notices=book)
        rows, _ = book.rows()
        assert [row.message for row in rows] == [warning.text]
        live.finish(True)


def test_only_changed_table_rows_are_sent(survey, monkeypatch):
    live = on_database(survey, begin(survey))
    sent = []
    flush = survey.flush

    def counted(batch):
        sent.append([len(batch.tables[AIRCRAFT]), len(batch.tables[MESH_NODES])])
        return flush(batch)

    monkeypatch.setattr(survey, "flush", counted)
    for index in range(5):
        live.on_aircraft(a_plane(100, f"ABC00{index}"))
    live.on_mesh_node(a_peer(100))
    live.checkpoint()
    live.on_aircraft(a_plane(101, "ABC001", 2))
    live.on_aircraft(a_plane(102, "ABC001", 3))
    live.checkpoint()
    live.checkpoint()
    assert sent == [[5, 1], [1, 0], [0, 0]]
    assert len(list(survey.rows(live.session.id, AIRCRAFT))) == 5


def test_only_changed_choices_are_sent_each_under_the_number_of_its_role(survey, monkeypatch, clock):
    live = on_database(survey, begin(survey, "full"), prefs={"part_rows": 3})
    sent = []
    flush = survey.flush
    monkeypatch.setattr(survey, "flush", lambda batch: sent.extend(batch.parts) or flush(batch))

    def saved(*signals, index=1):
        for signal in signals:
            live.on_observation(placed(STARTED + len(sent), index, signal))
        live.checkpoint()
        return sent[-1]

    first = saved(-60, -58, -62)
    key = first.kept[0].key
    assert [(choice.slot, choice.record.rssi) for choice in first.kept] == [(0, -58), (1, -62)]
    # The strongest is kept for good, and the weakest still waits where it did.
    second = saved(-50)
    assert ([obs.rssi for obs in second.rows], second.kept, second.gone) == ([-50], [], [(key, 0)])
    last = saved(-70, index=2)
    assert (last.closes, last.kept, last.gone) == ("complete", [], [])
    live.finish(True)


def test_a_table_over_its_bound_leaves_the_rest_in_the_database(survey, monkeypatch):
    drive = begin(survey)
    live = on_database(survey, drive)
    for index in range(5):
        live.on_aircraft(a_plane(100 + index, f"ABC00{index}"))
    saved = live.finish(True)
    monkeypatch.setattr(recorder, "_SNAPSHOT_LIMIT", 3)
    live = on_database(survey, saved)
    live.on_aircraft(a_plane(200, "ABC009"))
    live.finish(True)
    # The oldest of the three that were read made room. The two that were not read stay.
    assert [row["icao"] for row in survey.rows(drive.id, AIRCRAFT)] == [
        "ABC001", "ABC002", "ABC003", "ABC004", "ABC009"]


def test_a_table_row_the_reader_refuses_is_counted_at_a_resume(survey):
    drive = begin(survey)
    live = on_database(survey, drive)
    live.on_aircraft(replace(a_plane(100), messages=-1))
    live.on_aircraft(a_plane(100, "ABC001"))
    saved = live.finish(True)
    again = on_database(survey, saved)
    assert [w.text for w in again.warnings()] == [
        "1 saved row could not be read. The rest are in use."]
    again.finish(True)
    assert len(list(survey.rows(drive.id, AIRCRAFT))) == 2


@dataclass(frozen=True)
class Reading(Record):
    name: str = checked(text)
    value: float = checked(number)
    last_seen: float = checked(number)


def test_a_stream_declared_later_is_saved(survey, monkeypatch):
    extra = Stream("extra", TrackPoint, at=lambda row: row["time_utc"], place=lambda row: row,
                   layers=("extra",), layer=lambda row: "extra", label=lambda row: "New")
    gauges = Table("gauges", Reading, key=lambda row: row["name"])
    entries = streams.declared()
    latest, = (one for one in entries if isinstance(one, Table) and one.of is ALERTS)
    others = replace(latest, name="other_alerts", layers=("other_alerts",),
                     layer=lambda row: "other_alerts")
    monkeypatch.setattr(streams, "declared", lambda: (*entries, extra, gauges, others))
    streams.check()
    drive = begin(survey)
    live = on_database(survey, drive)
    point = TrackPoint(10, 1, 2, None, None, None)
    with live._lock:
        live._pending["extra"].append(point)
    live._put(gauges, Reading("volts", 5, 1))
    live.on_alert(an_alert())
    live.checkpoint()
    assert len(list(survey.rows(drive.id, others))) == 1
    live._put(gauges, Reading("volts", 6, 2))
    saved = live.finish(True)
    assert survey.page(drive.id, extra).rows == [point.to_json()]
    assert list(survey.rows(drive.id, gauges)) == [Reading("volts", 6, 2).to_json()]
    assert survey.check(drive.id) == ()
    again = on_database(survey, saved)
    again._put(gauges, Reading("amps", 1, 3))
    again.finish(True)
    assert [row["name"] for row in survey.rows(drive.id, gauges)] == ["volts", "amps"]


def test_an_alert_given_after_a_resume_needs_a_higher_count(survey):
    drive = begin(survey)
    live = on_database(survey, drive)
    live.on_alert(an_alert(2))
    again = on_database(survey, live.finish(True))
    again.on_alert(an_alert(2))
    again.on_alert(an_alert(3))
    assert again.finish(True).counts["alerts"] == 1
    assert [row["count"] for row in survey.page(drive.id, ALERTS).rows] == [2, 3]
