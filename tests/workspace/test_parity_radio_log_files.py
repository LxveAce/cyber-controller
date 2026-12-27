import gzip
import json
import secrets
import sys
from base64 import b64encode
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.core.aircraft import files as air
from src.core.drive.store import SessionStore
from src.core.lora import files as mesh
from tests.test_aircraft_files import START, STEM
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/capture/library"
PREVIEW = "library.previewRadio"
SAVE = "library.saveRadio"


def aircraft(index):
    point = [index, 41, -70, 1000, 100, 30, START]
    far = [index * 10, 42, -71, 600, 90, 10, START + 5]
    plane = ["abc123", "=A", "0123", "A1", START, START + 5, -5, -22, 600, point, far]
    return f".{STEM}-{index}.aircraft.json.part", json.dumps(
        dict(now=START + 6, aircraft=[plane, plane, []])).encode()


def journal(index):
    peer = dict(network="meshtastic", node_id="abcdef12", name="=A", heard=index,
                first_seen=START, last_seen=START + 5, rssi=-53, snr=0)
    history = dict(listened=["MeshCore Public", "Meshtastic"],
                   periods=[dict(network="meshcore", start=START, end=START + index, heard=0)])
    doc = dict(now=START + 6, **history, nodes=[peer, peer])
    return f".trip-{index}.mesh.json.part", json.dumps(doc)[:-2].encode() + b', {"network":'


def staged(*items):
    copies = [[name, b64encode(content).decode()] for name, content in items]
    return dict(copies=json.dumps(copies), selection=1)


@contextmanager
def workspace(root):
    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("socket.socket.connect", side_effect=AssertionError) as network,
        patch("socket.getaddrinfo", side_effect=AssertionError) as dns,
        patch("serial.Serial.open", side_effect=AssertionError) as port,
        patch("subprocess.Popen", side_effect=AssertionError) as process,
        factory() as app,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        store = SessionStore(root / "drive")
        app.extensions["cc_field"]._services["drive_store"] = store
        client, headers = sign_in(app)
        yield client, headers, store
    for boundary in network, dns, port, process:
        boundary.assert_not_called()


@pytest.fixture
def opened(tmp_path):
    with workspace(tmp_path) as (client, headers, store):
        def reopen():
            _, boot, _ = bootstrap(client, PAGE)
            assert boot["context"] == "grid" and "fixture" not in boot["capabilities"]
            return dict(documentId=boot["documentId"], revision=boot["revision"],
                        registryRevision=client.get(COMMANDS).json["revision"])

        document = reopen()

        def invoke(action, data, decision=None, **changes):
            hdr = headers.copy()
            if action == PREVIEW:
                data = {"recording": "", **data}
            if decision:
                hdr.update({"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"})
            event = dict(id=action, request=data, **document)
            return client.post(INVOKE, json=event | changes, headers=hdr)

        invoke.reopen = lambda: document.update(reopen())
        yield invoke, store


def preview(invoke, data):
    reply = invoke(PREVIEW, data)
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def save(invoke, data, plan):
    body = dict(data, proof=plan["proof"])
    review = invoke(SAVE, body)
    assert review.status_code == 428, review.json
    reply = invoke(SAVE, body, review.json["decision"])
    assert reply.status_code == 200, reply.json
    assert reply.json["result"]["hashes"] == plan["hashes"]
    return reply.json["result"]["session"]


def reopen(invoke, store, data, plan):
    key = save(invoke, data, plan)
    invoke.reopen()
    reopened = preview(invoke, dict(copies="", recording=key, selection=2))
    assert reopened["existing"] == key and reopened["hashes"] == plan["hashes"]
    assert preview(invoke, data)["existing"] == key
    assert invoke(SAVE, dict(data, proof=plan["proof"])).status_code == 409
    session, = store.list()
    assert session.id == key and session.state == "stopped"
    pair = {item.name: store.read_file(key, "originals", item.name) for item in session.files}
    assert len(pair) == 2
    result = preview(invoke, staged(*pair.items()))
    assert result["missing"] == [] and result["existing"] == key
    assert result["hashes"] == plan["hashes"]
    for name, raw in pair.items():
        ext = "csv" if name.endswith(".csv") else "json.gz"
        assert sha256(raw).hexdigest() == plan["hashes"][ext]
    return key, pair


@pytest.mark.parametrize("index", [1, 2])
def test_aircraft_extrema_and_separate_snapshot(opened, tmp_path, index):
    invoke, store = opened
    name, raw = aircraft(index)
    path = tmp_path / name
    path.write_bytes(raw)
    data = staged((name, path.read_bytes()))
    plan = preview(invoke, data)
    assert not store.list()
    assert plan["rejected"] == plan["duplicates"] == plan["count"] == 1
    assert plan["closest"] == index and plan["furthest"] == index * 10
    key, pair = reopen(invoke, store, data, plan)
    assert path.read_bytes() == raw
    assert len(store.read(key, "aircraft", 0, 10).rows) == 1
    base = name[1:].removesuffix("json.part")
    text = pair[base + "csv"].decode()
    assert "'=A" in text
    plane, = air.read_aircraft_csv(text)
    assert (plane.rssi_strongest, plane.rssi_weakest) == (-5, -22)
    assert plane.closest.distance_km == index and plane.furthest.distance_km == index * 10
    snapshot, = air.read_aircraft_gz(pair[base + "json.gz"])
    assert snapshot.closest.lat == 41 and snapshot.furthest is snapshot.rssi_weakest is None


@pytest.mark.parametrize("index", [1, 2])
def test_mesh_incomplete_pair_reopens_once(opened, tmp_path, index):
    invoke, store = opened
    name, raw = journal(index)
    base = name[1:].removesuffix("json.part")
    csv = (",".join(mesh.MESH_HEADER) + "\n").encode()
    originals = {name: raw, base + "csv": csv}
    for filename, content in originals.items():
        (tmp_path / filename).write_bytes(content)
    data = staged(*((file, (tmp_path / file).read_bytes()) for file in originals))
    plan = preview(invoke, data)
    assert plan["missing"] == ["json.gz"] and plan["torn"] and plan["duplicates"] == 1
    assert plan["observed"] == ["meshtastic"] and plan["periods"][0]["heard"] == 0
    key, pair = reopen(invoke, store, data, plan)
    assert all((tmp_path / file).read_bytes() == content for file, content in originals.items())
    node, = store.read(key, "mesh_nodes", 0, 10).rows
    assert node["heard"] == index
    text = pair[base + "csv"].decode()
    assert "'=A" in text and "meshcore" not in text
    peer, = mesh.read_mesh_csv(text)
    packed = pair[base + "json.gz"]
    other, = mesh.read_mesh_gz(packed)
    assert peer.node_id == other.node_id and other.heard == index
    doc = json.loads(gzip.decompress(packed))
    assert doc["listened"] == ["MeshCore Public", "Meshtastic"]
    assert doc["periods"] == [dict(network="meshcore", start=START, end=START + index, heard=0)]


def test_quiet_period_without_nodes_and_unknown_history(opened):
    invoke, store = opened
    period = dict(network="meshcore", start=START, end=START + 9, heard=0)
    raw = json.dumps(dict(now=START + 9, periods=[period], nodes=[])).encode()
    data = staged(("silent.mesh.json.part", raw))
    plan = preview(invoke, data)
    assert plan["count"] == 0 and plan["observed"] == []
    _, pair = reopen(invoke, store, data, plan)
    assert json.loads(gzip.decompress(pair["silent.mesh.json.gz"]))["periods"] == [period]
    peer = dict(network="meshtastic", node_id="abcdef12", first_seen=START, last_seen=START, heard=1)
    other = staged(("new.mesh.json.part", json.dumps(dict(now=START, nodes=[peer])).encode()))
    plan = preview(invoke, other)
    assert plan["periods"] == plan["listened"] == []
    saved = save(invoke, other, plan)
    doc = json.loads(gzip.decompress(store.read_file(saved, "originals", "new.mesh.json.gz")))
    assert "listened" not in doc and "periods" not in doc


@pytest.mark.parametrize("suffix", ["csv", "json.gz"])
def test_single_companion_retains_original_bytes(opened, suffix):
    invoke, store = opened
    _, raw = aircraft(1)
    record = json.loads(raw)["aircraft"][0]
    files = air.write_drive_files([air._plane(record)], STEM)
    original = files[STEM + ".aircraft." + suffix]
    name = "flight.aircraft." + suffix
    data = staged((name, original))
    plan = preview(invoke, data)
    assert plan["missing"] == (["csv"] if suffix == "json.gz" else ["json.gz"])
    _, pair = reopen(invoke, store, data, plan)
    assert pair[name] == original
    assert len(air.read_aircraft_csv(pair["flight.aircraft.csv"].decode())) == 1
    assert len(air.read_aircraft_gz(pair["flight.aircraft.json.gz"])) == 1


def test_changed_selection_and_stale_revision_refused(opened):
    invoke, store = opened
    data = staged(journal(1))
    assert invoke(PREVIEW, data, revision=-1).status_code == 409
    plan = preview(invoke, data)
    body = dict(data, proof=plan["proof"])
    review = invoke(SAVE, body)
    changed = dict(staged(journal(2)), proof=plan["proof"])
    assert invoke(SAVE, changed, review.json["decision"]).status_code == 409
    assert invoke(SAVE, body, review.json["decision"]).status_code == 403
    assert invoke(SAVE, body, revision=-1).status_code == 409
    assert not store.list()


def test_changed_saved_file_never_passes_as_verified(opened):
    invoke, store = opened
    data = staged(journal(1))
    key = save(invoke, data, preview(invoke, data))
    invoke.reopen()
    path = store.session_dir(key) / "originals" / "trip-1.mesh.csv"
    raw = path.read_bytes()
    path.write_bytes(b"X" + raw[1:])
    assert invoke(PREVIEW, dict(copies="", recording=key, selection=2)).status_code == 409
    assert invoke(PREVIEW, data).status_code == 409
    assert path.read_bytes() == b"X" + raw[1:] and len(store.list()) == 1


def test_conflicts_invalid_input_and_limits(opened):
    invoke, store = opened
    for items in [
        [journal(1), journal(1)], [journal(1), aircraft(2)],
        [("../bad.mesh.json.part", b"{}")], [("bad.mesh.json.gz", b"invalid")],
        [("empty.mesh.json.part", b'{"now":1,"nodes":[{}]}')],
        [("large.mesh.json.gz", gzip.compress(b" " * 1048577))],
        [("bad.mesh.json.part", b'{"name":"other","now":1,"nodes":[]}')],
        [("bad.mesh.json.part", b'{"now":1,"periods":[{"network":"meshcore","start":3,"end":1,"heard":0}],"nodes":[]}')],
    ]:
        assert invoke(PREVIEW, staged(*items)).status_code == 409
    assert not store.list()


def serve(root):
    with workspace(root) as (client, _, store):
        for line in sys.stdin:
            message = json.loads(line)
            if "input" in message:
                make = aircraft if message["input"] == "aircraft" else journal
                name, data = make(message["index"])
                reply = dict(name=name, data=b64encode(data).decode())
            elif "change" in message:
                reply = dict(id=store.create("live", "Another recording").id)
            elif "saved" in message:
                session = store.load(message["saved"])
                reply = {f.kind.value: b64encode(store.read_file(session.id, "originals", f.name)).decode()
                         for f in session.files}
            else:
                path = message["path"]
                assert path in (PAGE, COMMANDS, INVOKE, "/api/work/query",
                                "/api/work/describe?page=library") or path.startswith("/work/assets/")
                response = client.open(path, method=message["method"], headers=message["headers"],
                                       data=message.get("data"))
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=response.get_data(as_text=True))
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        serve(Path(directory))
