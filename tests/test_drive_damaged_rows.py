import pytest

from tests.test_boards_workspace import ONE, ROOT, TWO, selection
from tests.test_boards_workspace import field as field

THREE = "02:00:00:00:00:03"
SUFFIX = " could not be read. The rest are in use."
SINGLE = "1 saved row" + SUFFIX
DOUBLE = "2 saved rows" + SUFFIX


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
