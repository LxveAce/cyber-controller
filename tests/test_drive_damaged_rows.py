import json
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import pytest

from src.core.drive import exports, store
from src.core.drive.front import Front
from src.core.field.drive import DriveWarning
from tests.test_boards_workspace import ONE, ROOT, TWO, selection
from tests.test_boards_workspace import field as field
from tests.test_drive_files import survey as survey

THREE = "02:00:00:00:00:03"
SUFFIX = " could not be read. The rest are in use."
SINGLE = "1 saved row" + SUFFIX
DOUBLE = "2 saved rows" + SUFFIX
FORMATS = ("wigle", "summary", "csv", "kml", "geojson", "json", "gpx")


@pytest.fixture
def drive(field):
    field.ports[:] = ["COM7"]
    started = field.client.post(ROOT, json=selection("COM7"))
    assert started.status_code == 200
    field.id = started.json["id"]
    field.path = ROOT + "/" + field.id
    field.store = field.services["drive_store"]
    field.folder = field.store.session_dir(field.id)
    field.observations = field.folder / "observations.jsonl"
    for address in (ONE, TWO, THREE):
        field.emit("COM7", address)
    assert field.state()["boards"][0]["firsts"] == 3
    keep(field)
    return field


def keep(drive):
    response = drive.client.post(drive.path + "/stop", json={"keep": True})
    assert response.status_code == 200
    return drive.client.get(drive.path).json


def resume(drive):
    response = drive.client.post(drive.path + "/resume?boards=1", json={})
    assert response.status_code == 200, response.json
    return response.json


def warnings(data):
    return [w["text"] for w in data["warnings"] if w["text"].endswith(SUFFIX)]


def damage(path, address=TWO):
    raw = path.read_bytes()
    assert raw.count(address.encode()) == 1
    path.write_bytes(raw.replace(address.encode(), b"not an address"))


def test_a_board_drive_resumes_past_a_line_its_reader_refuses(drive):
    damage(drive.observations)
    before = drive.observations.read_bytes()
    resumed = resume(drive)
    assert warnings(resumed) == [SINGLE]
    warning, = [w for w in resumed["warnings"] if w["text"] == SINGLE]
    assert warning["code"] == "storage" and warning["lasting"] is True
    state = drive.state()
    assert state["warnings"].count(warning) == 1
    assert state["boards"][0]["firsts"] == 3
    drive.emit("COM7", TWO)
    assert drive.state()["boards"][0]["firsts"] == 4
    drive.emit("COM7", ONE)
    assert drive.state()["boards"][0]["firsts"] == 4
    assert warnings(keep(drive)) == [SINGLE]
    assert drive.observations.read_bytes().startswith(before)


@pytest.mark.parametrize(("stream", "sentence"), [
    ("observations", DOUBLE), ("alerts", DOUBLE), ("mesh_packets", SINGLE), ("track", SINGLE),
])
def test_each_stream_counts_what_the_resume_could_not_read(drive, stream, sentence):
    path = drive.folder / f"{stream}.jsonl"
    with path.open("ab") as stream_file:
        stream_file.write(b'not json\n{"id":5}\n')
    before = path.read_bytes()
    assert warnings(resume(drive)) == [sentence]
    assert warnings(keep(drive)) == [sentence]
    assert path.read_bytes().startswith(before)


def test_resume_keeps_the_existing_warning_before_the_unread_row_count(drive):
    session = drive.store.load(drive.id)
    warning = DriveWarning("storage", "Recording may be incomplete.", session.started_at,
                           acknowledged=False, lasting=True)
    drive.store.save(replace(session, warnings=(warning,)))
    damage(drive.observations)

    expected = [warning.text, SINGLE]
    resumed = resume(drive)
    assert [w["text"] for w in resumed["warnings"]] == expected
    assert [w["text"] for w in drive.state()["warnings"]] == expected
    stopped = drive.client.post(drive.path + "/stop", json={"keep": True})
    assert stopped.status_code == 200
    assert [w["text"] for w in stopped.json["warnings"]] == expected


def test_a_later_resume_says_the_latest_number(drive):
    original = drive.observations.read_bytes()
    damage(drive.observations)
    assert warnings(resume(drive)) == [SINGLE]
    assert warnings(keep(drive)) == [SINGLE]
    damage(drive.observations, ONE)
    assert warnings(resume(drive)) == [DOUBLE]
    assert warnings(drive.state()) == [DOUBLE]
    assert warnings(keep(drive)) == [DOUBLE]
    drive.observations.write_bytes(original)
    assert warnings(resume(drive)) == []
    assert warnings(drive.state()) == []
    assert warnings(keep(drive)) == []


@pytest.fixture
def fixed_clock(monkeypatch):
    monkeypatch.setattr(store, "time", SimpleNamespace(time=lambda: 1700000000))


def test_an_export_leaves_out_a_damaged_line_and_says_one(drive, survey):
    def check(fmt, count, addresses):
        _, payload, _, damaged = exports.export(Front(drive.store, None, ""), drive.id, fmt)
        assert damaged == count
        response = drive.client.get(drive.path + "/export?format=" + fmt)
        assert response.status_code == 200
        assert response.headers["X-Drive-Damaged-Rows"] == str(count)
        assert response.data == payload
        assert b"not an address" not in payload and b"north" not in payload
        for address in (ONE, TWO, THREE):
            assert (address.encode() in payload) == (address in addresses)

    original = drive.observations.read_bytes()
    damage(drive.observations)
    for fmt in FORMATS[:-1]:
        check(fmt, 1, (ONE, THREE))
    check("gpx", 0, ())

    drive.observations.write_bytes(original)
    track = drive.folder / "track.jsonl"
    point = track.read_bytes()
    track.write_bytes(json.dumps(dict(json.loads(point), lat="north")).encode() + b"\n")
    for fmt in FORMATS[:-1]:
        check(fmt, int(fmt in ("kml", "geojson", "json")), (ONE, TWO, THREE))
    assert drive.client.get(drive.path + "/export?format=gpx").status_code == 409

    track.write_bytes(point)
    first, _, third = original.splitlines(keepends=True)
    drive.observations.write_bytes(first + b"not json\n" + third)
    for fmt in FORMATS[:-1]:
        check(fmt, 1, (ONE, THREE))

    folder = survey[0].session_dir(survey[1])
    front = Front(survey[0], None, "")
    assert exports.export(front, survey[1], "wigle", 2)[3] is None
    rows = folder / "observations.jsonl"
    first, rest = rows.read_bytes().split(b"\n", 1)
    rows.write_bytes(json.dumps(dict(json.loads(first), address="not an address")).encode()
                     + b"\n" + rest)
    assert exports.export(front, survey[1], "wigle", 2)[3] is None


@pytest.mark.parametrize(("case", "fmt"), [
    (case, fmt) for case in ("json", "negative", "empty") for fmt in FORMATS
] + [("date", fmt) for fmt in ("wigle", "summary", "gpx")])
def test_empty_and_unreadable_survey_downloads(drive, case, fmt):
    for path, key in ((drive.observations, "heard_at"), (drive.folder / "track.jsonl", "time_utc")):
        row = json.loads(path.read_bytes().splitlines()[0])
        if case == "empty":
            data = b""
        elif case == "json":
            data = b"not json\n"
        else:
            row[key] = -1 if case == "negative" else 170000000000
            data = json.dumps(row).encode() + b"\n"
        path.write_bytes(data)
    response = drive.client.get(drive.path + "/export?format=" + fmt)
    if case == "empty":
        assert response.status_code == 200
        assert response.headers["X-Drive-Damaged-Rows"] == "0"
    else:
        assert response.status_code == 409
        assert response.json == {"error": "None of the saved rows could be read."}


@pytest.mark.parametrize("query", ["wigle&part=1", "aircraft"])
def test_only_part_exports_omit_the_unread_row_header(field, survey, query):
    folder, session_id = survey
    session = folder.load(session_id)
    folder.save(replace(session, state="stopped"))
    if query == "aircraft":
        folder.write_snapshot(session_id, "aircraft", [dict(
            icao="ABC123", callsign="Test", category="", first_seen=10, last_seen=10,
            messages=1, position_valid=False, source="import",
        )])

    response = field.client.get(f"{ROOT}/{session_id}/export?format={query}")
    assert response.status_code == 200
    assert response.headers.get("X-Drive-Damaged-Rows") == ("0" if query == "aircraft" else None)


@pytest.mark.parametrize("when", [32535215999, 32535216000, 170000000000])
@pytest.mark.parametrize("stream", ["observations", "track"])
def test_export_date_limit(field, survey, stream, when):
    db, id = survey
    path = db.session_dir(id) / f"{stream}.jsonl"
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    if stream == "observations":
        rows[0].update(heard_at=when, address=THREE, name="sample")
    else:
        rows[0].update(time_utc=when, lat=17.75)
    path.write_bytes(b"".join(json.dumps(row).encode() + b"\n" for row in rows))
    db.save(replace(db.load(id), state="stopped", started_at=170000000000))
    assert id in [session.id for session in db.list()]
    url = f"{ROOT}/{id}/export?format="
    for fmt in FORMATS:
        response = field.client.get(url + fmt)
        assert response.status_code == 200, (fmt, response.json)
        formatted = fmt in ("wigle", "summary") if stream == "observations" else fmt == "gpx"
        omitted = formatted and when >= 32535216000
        assert response.headers["X-Drive-Damaged-Rows"] == str(int(omitted)), fmt
        if stream == "observations" and fmt != "gpx":
            assert (THREE in response.text.upper()) == (not omitted)
            assert "02:00:00:00:00:AA" in response.text.upper()
        if stream == "track" and fmt in ("gpx", "kml", "geojson", "json"):
            assert ("17.75" in response.text) == (not omitted)
            if fmt == "gpx":
                assert response.text.count("<trkpt ") == 2 - int(omitted)
    if stream == "observations" and when == 170000000000:
        part = field.client.get(url + "wigle&part=1")
        assert part.status_code == 200 and part.headers["X-Drive-Damaged-Rows"] == "1"
        assert THREE not in part.text and "02:00:00:00:00:AA" in part.text.upper()


def test_half_a_surrogate_pair_keeps_its_row(drive):
    row = json.loads(drive.observations.read_bytes().splitlines()[0])
    row.update(kind="ble", name="\ud800", address=None, label=None)
    before = json.dumps(row).encode() + b"\n"
    drive.observations.write_bytes(before)
    assert not warnings(resume(drive))
    keep(drive)
    assert drive.observations.read_bytes().startswith(before)
    for fmt in FORMATS:
        response = drive.client.get(drive.path + "/export?format=" + fmt)
        assert response.status_code == 200, fmt
        assert response.headers["X-Drive-Damaged-Rows"] == "0"
        if fmt == "summary":
            assert len(response.text.splitlines()) == 2 and ",BLE," in response.text
        if fmt == "json":
            assert [obs["name"] for obs in response.json["observations"]] == ["\ud800"]


@pytest.mark.usefixtures("fixed_clock")
def test_a_clean_folder_exports_the_bytes_it_did(survey):
    digests = {
        "wigle": "22d964413981b9a89684f6573a95877f19869f666bebb0d2af42a2c9788b3592",
        "summary": "44d81104d84b0ed413f03c2da999b0f2c6db9066a68846c95b98ba0d59a3b64c",
        "csv": "87c9e241d5cfe21d0afff3a67288321dd36c8a1d76ce25823be18bca2644b7ba",
        "kml": "3fb762edd362f2e5a0ba77210ab307d39897e42cd6185e1f609f13b2f798c1fa",
        "geojson": "04afd674c1c7b2465c16024eb39ca1a7ea475fc150bf270477882b69a3986b4d",
        "json": "12b0cad6c265c5fd002f663fe61fb3dbce2adb5c14ef06e50bb17d9fef586fda",
        "gpx": "617643ad0cbea6d2d452c9888b94d54af27dcfbf8bce23aeb2b4a730d18be1b7",
    }
    for fmt, expected in digests.items():
        _, payload, _, damaged = exports.export(Front(survey[0], None, ""), survey[1], fmt)
        assert sha256(payload).hexdigest() == expected
        assert damaged == 0
