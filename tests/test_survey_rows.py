"""How a row becomes a line and the columns beside it, before any database is asked."""
from __future__ import annotations

import json
import random
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from src.core.field import streams, survey_rows, surveydb
from src.core.field.codec import Record, checked, optional, text
from src.core.field.geo import TrackPoint
from src.core.field.observation import Observation
from src.core.field.security import SecurityLabel
from src.core.field.source import SourceRef
from src.core.field.streams import (
    AIRCRAFT,
    EVIDENCE,
    MESH_NODES,
    OBSERVATIONS,
    TRACK,
    Stream,
    Table,
)
from src.core.field.survey_rows import (
    MAX_BODY,
    Batch,
    Choice,
    PartWrite,
    cell_of,
    columns_of,
    kept_of,
)
from src.core.geo import layers
from src.core.map_tiles import lonlat_to_tile_frac


def sighting(**values):
    made = Observation.wifi(
        address="AA:BB:CC:00:00:01", name="Café", security=SecurityLabel.of("[WPA2]"), channel=6,
        frequency_mhz=2437, band="2.4", rssi=-50, heard_at=100.5, received_at=100.6,
        source=SourceRef("host_wifi", "wlan0"), lat=51.5, lon=-0.12)
    return replace(made, **{"seq": 7, "session_id": "20260101-000000", **values})


def folder_line(row, **options):
    return json.dumps(row, **{"ensure_ascii": False, "allow_nan": False,
                              "separators": (",", ":"), **options})


# Places.


def test_a_cell_interleaves_longitude_and_latitude():
    assert cell_of(-90, -180) == 0
    assert cell_of(0, 0) == 3458764513820540928
    assert cell_of(0, 180) == 3843071682022823253
    assert cell_of(90, 180) == 2**62 - 1

    def slowly(lat, lon):
        north = min(int((lat + 90) / 180 * 2**31), 2**31 - 1)
        east = min(int((lon + 180) / 360 * 2**31), 2**31 - 1)
        return sum((east >> i & 1) << 2 * i | (north >> i & 1) << 2 * i + 1 for i in range(31))

    some = random.Random(4)
    for _ in range(500):
        lat, lon = some.uniform(-90, 90), some.uniform(-180, 180)
        assert cell_of(lat, lon) == slowly(lat, lon)
        assert cell_of(min(90, lat + some.random()), lon) >= cell_of(lat, lon)
        assert cell_of(lat, min(180, lon + some.random())) >= cell_of(lat, lon)


AWKWARD = [None, 0, 0.0, -0.0, 1, 90, -90, 90.0000001, 180, -180, 181, True, False, "1", "", [], {},
           10**400, 1e308, 253402300799.9, 253402300800, -1]


def test_a_place_is_set_where_the_map_would_draw_it():
    placed = 0
    for lat in AWKWARD:
        for lon in AWKWARD:
            for time in AWKWARD:
                row = dict(time_utc=time, lat=lat, lon=lon)
                want, has = layers._position(row, time), columns_of(TRACK, row)
                if want is None:
                    assert has[3:] == (None,) * 4, row
                    continue
                placed += 1
                assert (has.lat, has.lon, has.at) == (want["lat"], want["lon"], want["time"])
                assert has.my == lonlat_to_tile_frac(want["lat"], want["lon"], 0)[1]
                assert has.cell == cell_of(want["lat"], want["lon"])
    assert placed > 100
    for place in (None, [], "x", 3):
        entry = replace(TRACK, place=lambda row, place=place: place)
        assert columns_of(entry, {}) == survey_rows.Columns()


def test_a_place_is_not_kept_beside_a_time_that_is_wrong():
    row = dict(time_utc="late", lat=1, lon=2)
    assert columns_of(TRACK, row) == survey_rows.Columns()
    assert columns_of(TRACK, dict(row, time_utc=None)).cell == cell_of(1, 2)


# Lines.


@pytest.mark.parametrize("name", ["plain", 'a "seq":1, b', "Größe\n\t\\", "\0", "{}"])
def test_a_line_is_the_folders_with_its_own_number(name):
    row = sighting(name=name)
    kept = kept_of(OBSERVATIONS, row)
    assert kept.line(41) == folder_line(dict(row.to_json(), seq=41))
    assert survey_rows.choice_line(kept) == folder_line(row.to_json())


@pytest.mark.parametrize("row", [{}, {"seq": 3}, {"seq": 3, "b": 1}, {"a": 1, "seq": 3}, {"a": 1},
                                 {"a": {"seq": 3}}, {"a": 1, "seq": 3, "b": {"seq": 3}}])
def test_a_number_takes_its_place_in_any_row(row):
    entry = replace(OBSERVATIONS, record=None)
    assert kept_of(entry, row).line(9) == folder_line(dict(row, seq=9))


def test_evidence_is_written_in_ascii():
    row = {"id": "x", "label": "Café \U0001f600 \ud800"}
    kept = kept_of(EVIDENCE, row)
    assert kept.line(1) == folder_line(row, ensure_ascii=True)
    assert kept.line(1).isascii()


@dataclass(frozen=True)
class Words(Record):
    name: str = checked(optional(text))

    def to_json(self):
        if isinstance(self.name, Exception):
            raise self.name
        return super().to_json()


def nested(depth):
    value = []
    for _ in range(depth):
        value = [value]
    return value


CANNOT = {
    "raises": Words(KeyError("x")), "nan": Words(float("nan")), "infinity": Words(float("inf")),
    "bytes": Words(b"x"), "surrogate": Words("\ud800"), "deep": Words(nested(100_000)),
    "huge number": Words(10**5000), "long": Words("x" * MAX_BODY),
}


@pytest.mark.parametrize("name", CANNOT)
def test_a_row_that_cannot_be_a_line_is_none(name):
    for entry in (Stream("words", Words), Stream("words", Words, numbered="n", selects=True),
                  Table("words", Words, key=lambda row: "k")):
        assert kept_of(entry, CANNOT[name]) is None
        assert kept_of(entry, Words("ok")) is not None
    assert kept_of(Stream("words", Words), Words("ok"), CANNOT[name]) is None


def test_a_line_may_be_as_long_as_the_limit_and_no_longer():
    entry = Stream("words", Words)
    room = MAX_BODY - len(folder_line({"name": ""}))
    assert len(kept_of(entry, Words("x" * room)).line(1)) == MAX_BODY
    assert kept_of(entry, Words("x" * (room + 1))) is None
    # Two bytes for one character, as UTF-8 has it.
    assert kept_of(entry, Words("é" * (room // 2 + 1))) is None

    numbered = replace(entry, numbered="n")
    room = MAX_BODY - len(folder_line({"name": "", "n": 1}))
    whole = kept_of(numbered, Words("x" * room))
    assert len(whole.line(1)) == MAX_BODY
    assert (whole.fits(9), whole.fits(10)) == (True, False)
    assert kept_of(numbered, Words("x" * (room + 1))) is None

    # A choice that waits is numbered when its part closes, and whatever number it gets must fit.
    room = MAX_BODY - len(folder_line({"name": "", "n": 2**63 - 1}))
    assert kept_of(numbered, Words("x" * room)).can_wait()
    assert not kept_of(numbered, Words("x" * (room + 1))).can_wait()
    assert not kept_of(numbered, {"name": "x" * room, "n": 10**30}).can_wait()


# Columns.


def test_the_columns_are_what_the_declaration_says():
    has = columns_of(OBSERVATIONS, sighting().to_json())
    assert (has.at, has.key, has.layer, has.lat, has.lon) == (
        100.5, "wifi:AA:BB:CC:00:00:01", "wifi", 51.5, -0.12)


def test_a_declaration_that_raises_or_says_nonsense_gives_an_empty_column():
    def fails(row):
        raise KeyError("x")

    for wrong in (fails, lambda row: 7, lambda row: [], lambda row: "\ud800", lambda row: ""):
        entry = Stream("words", None, key=wrong, at=lambda row: 5, place=lambda row: row,
                       layers=("a",), layer=wrong)
        has = columns_of(entry, {"lat": 1, "lon": 2})
        assert (has.at, has.key, has.layer, has.lat) == (5, None, None, 1)
    for name in ("at", "place"):
        assert getattr(columns_of(Stream("words", None, **{name: fails}), {}), name, None) is None


READS_THE_NUMBER = {
    "item": lambda row: str(row["n"]),
    "get": lambda row: str(row.get("n")),
    "copy": lambda row: str(dict(row)),
    "spread": lambda row: str({**row}),
    "items": lambda row: str(sorted(row.items())),
    "text": str,
    "json": json.dumps,
    "method of a dict": lambda row: str(row.copy()),
}


@pytest.mark.parametrize("name", READS_THE_NUMBER)
def test_columns_made_from_the_number_are_made_from_the_one_a_row_is_given(monkeypatch, name):
    reads = READS_THE_NUMBER[name]
    entry = Stream("words", None, numbered="n", key=reads)
    of = Table("last", None, key=reads, of=entry)
    plain = Table("others", None, key=lambda row: row["a"], of=entry)
    monkeypatch.setattr(streams, "declared", lambda: (entry, of, plain))
    kept = kept_of(entry, {"a": "b", "n": 5})
    for number in (5, 3, 12):
        row = {"a": "b", "n": number}
        given = survey_rows.under(entry, kept, number)
        assert given.columns == columns_of(entry, row)
        assert given.columns.key == reads(row)
        assert given.latest == ((of, columns_of(of, row, number)),
                                (plain, columns_of(plain, row, number)))
    # Until it has a number of its own, the one it arrived with stands.
    assert kept.columns == survey_rows.under(entry, kept, 5).columns


def test_no_declared_stream_makes_its_columns_twice():
    for name in ("Café", "a\0b"):
        kept = kept_of(OBSERVATIONS, sighting(name=name))
        assert survey_rows.under(OBSERVATIONS, kept, 9) is kept


def test_a_spoiled_choice_is_kept_even_where_its_line_grew():
    assert survey_rows.sealed(OBSERVATIONS, b"\xff" * MAX_BODY, None).fits(1)


def test_the_four_kinds_of_a_tables_key_cannot_be_taken_for_each_other():
    table = Table("words", None, key=lambda row: row["key"])
    of = replace(table, of=EVIDENCE)
    keys = {"a": '"a"', "null": '"null"', "7": '"7"', ("a", "b"): '["a","b"]',
            '["a","b"]': '"[\\"a\\",\\"b\\"]"', None: "null", "": "null", 7: "null",
            ("a",): "null", ("a", 1): "null", ("a", "\ud800"): "null", "é": '"é"'}
    for key, want in keys.items():
        assert columns_of(table, {"key": key}).key == want
        assert columns_of(of, {"key": key}, 7).key == ("7" if want == "null" else want)


def bluetooth(**values):
    return dict(sighting().to_json(), **{"kind": "ble", "address": None, "name": "Tag", **values})


def test_a_sighting_is_keyed_by_the_fields_that_name_its_device_alone():
    wifi = sighting().to_json()
    device = "wifi:AA:BB:CC:00:00:01"
    for row in (wifi, bluetooth(address="aa:bb:cc:00:00:02"), bluetooth(label="Desk"),
                bluetooth(), bluetooth(address=""), bluetooth(kind="bt"),
                bluetooth(kind="bt", address="AA:BB:CC:00:00:03", label="Desk")):
        read = Observation.from_json(row)
        assert columns_of(OBSERVATIONS, row).key == f"{read.kind}:{read.key}", row
    # The reader refuses these, and they still say which device was heard.
    for change in (dict(name="a\0b"), dict(channel=300), dict(rssi=5)):
        row = {**wifi, **change}
        with pytest.raises(ValueError):
            Observation.from_json(row)
        assert columns_of(OBSERVATIONS, row).key == device, row
    for row in ({**wifi, "kind": "lora"}, {**wifi, "kind": None}, {**wifi, "address": "AA:BB"},
                {**wifi, "address": 7}, {**wifi, "address": ""}, {**wifi, "address": None},
                bluetooth(name=" "), bluetooth(name="a\0b"), bluetooth(label=" "), {}):
        assert columns_of(OBSERVATIONS, row).key is None, row


def test_a_row_the_reader_refuses_keeps_the_columns_that_can_be_told():
    has = kept_of(OBSERVATIONS, sighting(name="a\0b")).columns
    assert has.key == "wifi:AA:BB:CC:00:00:01"
    assert (has.at, has.layer, has.lat, has.cell) == (100.5, "wifi", 51.5, cell_of(51.5, -0.12))


# As it was heard.


def test_only_what_the_merge_changed_is_kept_beside_the_line():
    merged = sighting(name="new", auth="[WPA3]")
    assert json.loads(kept_of(OBSERVATIONS, merged, sighting(name="", auth="[WPA3]")).heard) == {
        "name": ""}
    assert kept_of(OBSERVATIONS, merged, merged).heard is None
    assert kept_of(OBSERVATIONS, merged, replace(merged, seq=99)).heard is None
    assert kept_of(OBSERVATIONS, merged).heard is None
    assert kept_of(OBSERVATIONS, sighting(rssi=-50), sighting(rssi=-50.0)).heard == '{"rssi":-50.0}'


@pytest.mark.parametrize(("given", "rank"), [
    (5, 5), (-5, -5), (None, 0), (True, 0), (5.0, 0), ("5", 0), (2**63 - 1, 2**63 - 1),
    (2**63, 2**63 - 1), (2**70, 2**63 - 1), (-2**70, -2**63)])
def test_a_rank_is_the_number_a_choice_arrived_with(given, rank):
    assert survey_rows.rank_of(given) == rank


# What is the caller's fault.


def track(time=1.0):
    return TrackPoint(time, 1.0, 2.0, None, None, None)


class Fancy(dict):
    pass


FAULTS = {
    "another record": (TypeError, dict(rows={TRACK: [track(), sighting()]})),
    "a dict for a record": (TypeError, dict(rows={TRACK: [track().to_json()]})),
    "a record for a dict": (TypeError, dict(rows={EVIDENCE: [track()]})),
    "not quite a dict": (TypeError, dict(rows={EVIDENCE: [Fancy()]})),
    "another record in a part": (TypeError, dict(parts=[PartWrite(1, rows=[track()])])),
    "another record as a choice": (TypeError, dict(parts=[PartWrite(1, kept=[
        Choice("k", 0, track())])])),
    "no record as a choice": (TypeError, dict(parts=[PartWrite(1, kept=[Choice("k", 0, None)])])),
    "another record as heard": (TypeError, dict(parts=[PartWrite(1, kept=[
        Choice("k", 0, sighting(), track())])])),
    "another record in a table": (TypeError, dict(tables={AIRCRAFT: [track()]})),
    "a stream nobody declared": (ValueError, dict(rows={Stream("track", TrackPoint): [track()]})),
    "a table as a stream": (ValueError, dict(rows={AIRCRAFT: []})),
    "a stream as a table": (ValueError, dict(tables={TRACK: []})),
    "a table nobody declared": (ValueError, dict(dropped={Table("x", None, key=str): []})),
    "rows of a table of a stream": (ValueError, dict(tables={streams._LATEST_ALERTS: []})),
    "keys of a table of a stream": (ValueError, dict(dropped={streams._LATEST_ALERTS: ["a"]})),
    "a key that is none": (ValueError, dict(dropped={AIRCRAFT: [7]})),
    "a slot": (ValueError, dict(parts=[PartWrite(1, kept=[Choice("k", 2, sighting())])])),
    "a slot gone": (ValueError, dict(parts=[PartWrite(1, gone=[("k", -1)])])),
    "a choice without a key": (ValueError, dict(parts=[PartWrite(1, kept=[
        Choice("", 0, sighting())])])),
    "a key gone that is none": (ValueError, dict(parts=[PartWrite(1, gone=[("", 0)])])),
    "a word for closing": (ValueError, dict(parts=[PartWrite(1, closes="active")])),
    "a part's kind": (ValueError, dict(parts=[PartWrite(1, kind="paper")])),
    "a part's number": (ValueError, dict(parts=[PartWrite(0)])),
    "a part's time": (ValueError, dict(parts=[PartWrite(1, created_at=-1)])),
    "the batch's time": (ValueError, dict(taken_at=float("nan"))),
    "a token that is a number": (ValueError, dict(token=5)),
    "a token that is not UTF-8": (ValueError, dict(token="\ud800")),
}


@pytest.mark.parametrize("name", FAULTS)
def test_the_callers_fault_is_raised_and_quotes_no_row(name):
    error, values = FAULTS[name]
    with pytest.raises(error) as raised:
        survey_rows.ready(Batch("20260101-000000", **{"token": None, **values}))
    assert "AA:BB" not in str(raised.value) and "Café" not in str(raised.value)


def test_a_dropped_key_that_no_row_can_have_drops_none():
    ready = survey_rows.ready(Batch("s", None, dropped={MESH_NODES: [
        "\ud800", ("a", "\ud800"), ("a", "b"), None, "x"]}))
    assert ready.dropped == [(MESH_NODES, ['["a","b"]', "null", '"x"'])]


# The source.


def test_no_statement_can_replace_a_kept_row_and_rows_know_no_database():
    made = {module: Path(module.__file__).read_text("utf-8") for module in (survey_rows, surveydb)}
    for source in made.values():
        for words in ("OR REPLACE", "REPLACE INTO", "OR IGNORE"):
            assert words not in " ".join(source.upper().replace('"', " ").split())
    assert "sqlite3" not in made[survey_rows]
