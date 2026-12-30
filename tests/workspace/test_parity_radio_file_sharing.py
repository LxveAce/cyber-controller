"""Saved summaries through Sharing, the upload worker and offline provider replies."""

import gzip
import json
import sys
import time
from base64 import b64decode
from contextlib import contextmanager, redirect_stderr
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field.source import FileKind
from src.core.uploads import keys, wardrift
from src.core.uploads.ledger import Ledger
from src.core.uploads.queue import ServiceProvider, UploadQueue
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/reports/sharing"
LIST = "sharing.radioFiles"
REVIEW = "sharing.radioReview"
QUEUE = "sharing.radioQueue"


def compressed(doc):
    return gzip.compress(json.dumps(doc).encode(), mtime=0)


def save(store, now):
    recording = store.create("import", "Radio")
    aircraft = [{"hex": f"{n:06x}", "seen": 5} for n in range(5001)]
    aircraft[1]["seen"] = 4 * 86400
    aircraft[2] = {"hex": "000002"}
    aircraft[3].update(lat=40, lon=-70, seen_pos=6)
    archive = compressed({"now": now, "messages": 0, "aircraft": aircraft})
    nodes = [dict(node_id=f"{n:08x}", network="meshtastic", first_seen=now - 20,
                  last_seen=now, closest=dict(lat=10, lon=30), rssi=-40) for n in range(1, 102)]
    for node in nodes[:4]:
        node["reported"] = dict(lat=42, lon=-71)
    nodes.insert(2, dict(nodes[0], node_id="invalid"))
    files = []
    for name, kind, data in [
        ("trip.aircraft.json.gz", FileKind.AIRCRAFT_GZ, archive),
        ("trip.mesh.json.gz", FileKind.MESH_GZ, compressed({"nodes": nodes})),
        ("local.track.csv", FileKind.TRACK, b"private track"),
        ("local.frames.avr", FileKind.AVR, b"private frames"),
        ("local.aircraft.csv", FileKind.AIRCRAFT_CSV, b"private csv"),
        ("other.mesh.json.gz", FileKind.UNKNOWN, b"unknown"),
    ]:
        original = store.add_original(recording.id, name, data)
        files.append(replace(original, kind=kind))
    saved = replace(recording, state="stopped", stopped_at=time.time(), files=tuple(files))
    store.save(saved)
    return saved, archive


class Replies:
    def __init__(self):
        self.now = int(time.time()) - 60
        self.planes = []
        self.nodes = []
        self.wars = []
        self.files = []
        self.mismatch = False

    def transport(self, method, url, headers, body, timeout):
        if method == "GET":
            assert url == "https://wdgwars.pl/api/v2/upload-job/42"
            return 200, '{"ok":true,"job_id":42,"status":"done"}'
        assert method == "POST"
        if url.endswith("/signals"):
            batch = json.loads(gzip.decompress(body))
            self.planes.append(batch)
            self.now += 15
            return 200, json.dumps({"item_count": len(batch["aircraft"])})
        if url.endswith("/mesh"):
            batch = json.loads(body)
            self.nodes.append(batch["nodes"])
            if len(self.nodes) == 2:
                return 503, "{}"
            return 200, json.dumps({"ok": True, "receipt_id": "private receipt",
                                    "batch_id": "other" if self.mismatch else batch["batch_id"]})
        if url.endswith("/api/upload"):
            self.wars.extend(json.loads(b64decode(json.loads(body)["data"]))["meshcore_nodes"])
            return 200, json.dumps(dict(meshcore_imported=1, meshcore_merged=1,
                                        meshcore_already_seen=1, meshcore_rejected=1))
        assert url.endswith("/upload-csv")
        self.files.append(body)
        if len(self.files) == 1:
            return 200, '{"ok":true}'
        return 202, '{"ok":true,"job_id":42}'


@contextmanager
def desktop(root):
    replies = Replies()
    synthetic = {"uploads": {}}
    providers = {
        "wardrift": wardrift.WardriftProvider(lambda: synthetic, transport=replies.transport,
                                             patch=lambda change: synthetic["uploads"].update(change["uploads"])),
        "wdgwars": ServiceProvider("wdgwars", transport=replies.transport),
    }
    with (
        patch("socket.socket.connect", side_effect=AssertionError) as network,
        patch("socket.getaddrinfo", side_effect=AssertionError) as dns,
        patch("serial.Serial.open", side_effect=AssertionError) as port,
        patch("subprocess.Popen", side_effect=AssertionError) as process,
        patch("src.core.wardrive_upload._pause"),
        patch.object(keys, "key", return_value="offline-example"),
        patch.object(wardrift, "time", SimpleNamespace(time=lambda: replies.now)),
        redirect_stderr(StringIO()),
        factory() as app,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        store = SessionStore(root / "drive")
        saved, archive = save(store, replies.now)
        book = Ledger(root / "ledger.json")
        queue = UploadQueue(book, {}, None, providers)
        app.extensions["cc_field"]._services.update(drive_store=store, uploads=queue)
        app.extensions["cc_field"]._services["survey"] = Front(store, None, "")
        client, headers = sign_in(app)
        yield SimpleNamespace(client=client, headers=headers, queue=queue, store=store, saved=saved,
                              archive=archive, replies=replies, book=book, app=app)
        assert queue.wait_idle(5)
    for boundary in network, dns, port, process:
        boundary.assert_not_called()


@pytest.fixture
def desk(tmp_path):
    with desktop(tmp_path) as d:
        _, boot, _ = bootstrap(d.client, PAGE)
        assert not boot["capabilities"].get("fixture")
        registry = d.client.get(COMMANDS).json

        def post(action, data, decision=None, **changes):
            event = dict(id=action, request=data, documentId=boot["documentId"],
                         revision=boot["revision"], registryRevision=registry["revision"])
            headers = dict(d.headers)
            if decision:
                headers.update({"X-Workspace-Decision": decision, "X-Workspace-Confirm": "true"})
            return d.client.post(INVOKE, json=event | changes, headers=headers)

        d.post = post
        listing = post(LIST, {})
        assert listing.status_code == 200, listing.json
        summaries = listing.json["result"]["summaries"]
        assert len(summaries) == 2
        d.ids = {item["family"]: key for key, item in summaries.items()}
        yield d


def review(desk, family, destination):
    reply = desk.post(REVIEW, dict(summary=desk.ids[family], destination=destination))
    assert reply.status_code == 200, reply.json
    assert not any(text in reply.text for text in ("offline-example", "private", "trip.", "000001"))
    return reply.json["result"]


def challenge(desk, plan):
    data = {key: plan[key] for key in ("summary", "destination", "proof")}
    reply = desk.post(QUEUE, data)
    assert reply.status_code == 428, reply.json
    assert plan["sha256"] in reply.json["consequences"]
    if plan["receipt"] == "unconfirmed":
        assert "Sending again can make a second copy." in reply.json["consequences"]
    return data, reply.json["decision"]


def submit(desk, plan):
    data, decision = challenge(desk, plan)
    reply = desk.post(QUEUE, data, decision)
    assert reply.status_code == 200, reply.json
    assert reply.json["result"]["kind"] == "radioQueued"
    assert desk.queue.wait_idle(5)


def test_compressed_summary_only_and_destination_bound_consent(desk):
    plan = review(desk, "Aircraft", "wdgwars")
    assert plan["sha256"] == desk.saved.files[0].sha256
    assert plan["eligible"] == 5001 and "messages" in plan["fields"]
    data, decision = challenge(desk, plan)
    assert desk.post(QUEUE, dict(data, destination="wardrift"), decision).status_code == 409
    assert desk.post(QUEUE, data, decision).status_code == 403
    assert desk.post(REVIEW, dict(summary=plan["summary"], destination="wigle")).status_code == 400
    assert desk.post(REVIEW, dict(summary="unknown", destination="wdgwars")).status_code == 400
    assert not desk.book.entries()
    submit(desk, plan)
    body, = desk.replies.files
    assert desk.archive in body and b"application/gzip" in body and b"trip." not in body
    pending = review(desk, "Aircraft", "wdgwars")
    assert pending["receipt"] == "unconfirmed" and not pending["reason"]
    assert desk.post(QUEUE, data).status_code == 409
    assert len(desk.replies.files) == 1
    submit(desk, pending)
    assert len(desk.replies.files) == 2
    assert review(desk, "Aircraft", "wdgwars")["receipt"] == "done"


def test_ages_refresh_at_each_batch(desk):
    plan = review(desk, "Aircraft", "wardrift")
    assert (plan["old"], plan["undated"], plan["missing"]) == (1, 1, 5000)
    assert "messages" not in plan["fields"]
    submit(desk, plan)
    first, last = desk.replies.planes
    assert [len(batch["aircraft"]) for batch in (first, last)] == [5000, 1]
    assert first["aircraft"][0]["seen"] == 5 and "seen" not in first["aircraft"][2]
    assert last["now"] == first["now"] + 15
    assert last["aircraft"] == [{"hex": "001388", "seen": 20}]
    assert review(desk, "Aircraft", "wardrift")["confirmed"] == 5001


def test_node_positions_and_separate_counts(desk):
    plan = review(desk, "Mesh", "wdgwars")
    assert (plan["eligible"], plan["excluded"], plan["unplaced"]) == (4, 98, 97)
    assert "closest" not in plan["fields"]
    submit(desk, plan)
    assert len(desk.replies.wars) == 4
    for node in desk.replies.wars:
        assert (node["lat"], node["lon"]) == (42, -71)
        assert "closest" not in node and node["node_id"] != "invalid"
    result = review(desk, "Mesh", "wdgwars")
    assert result["counts"] == dict(new=2, seen=1, refused=1)


def test_missing_positions_and_confirmed_prefix_survive_retry(desk):
    plan = review(desk, "Mesh", "wardrift")
    assert (plan["eligible"], plan["excluded"], plan["missing"]) == (101, 1, 97)
    assert "rssi" not in plan["fields"]
    submit(desk, plan)
    again = review(desk, "Mesh", "wardrift")
    assert (again["receipt"], again["confirmed"], again["remaining"]) == ("retry", 100, 1)
    first, failed = desk.replies.nodes
    assert len(first) == 100 and len(failed) == 1
    assert all("closest" not in row and "rssi" not in row for row in first)
    assert all("lat" not in row and "lon" not in row for row in first[4:])
    assert failed[0]["node_id"] == "00000065"
    submit(desk, again)
    assert desk.replies.nodes == [first, failed, failed]
    final = review(desk, "Mesh", "wardrift")
    assert (final["confirmed"], final["remaining"]) == (101, 0)
    assert final["reason"]


def test_wrong_receipt_cannot_advance(desk):
    desk.replies.mismatch = True
    submit(desk, review(desk, "Mesh", "wardrift"))
    refused = review(desk, "Mesh", "wardrift")
    assert (refused["receipt"], refused["confirmed"], refused["remaining"]) == ("rejected", 0, 101)
    assert len(desk.replies.nodes) == 1


def test_manual_receipt_matches_only_the_same_destination_and_bytes(desk):
    item = desk.saved.files[1]
    desk.book.set(item.name, "wardrift", "done", "", "", sent=101, sha256="a" * 64)
    assert review(desk, "Mesh", "wardrift")["confirmed"] == 0
    version, _ = desk.book.match(item.name, "wardrift", item.sha256)
    desk.book.set(version, "wardrift", "retry", "", "", sent=100, sha256=item.sha256)
    assert review(desk, "Mesh", "wdgwars")["receipt"] == "new"
    plan = review(desk, "Mesh", "wardrift")
    assert (plan["confirmed"], plan["remaining"]) == (100, 1)
    submit(desk, plan)
    assert [len(batch) for batch in desk.replies.nodes] == [1]
    assert desk.book.get(version)["wardrift"]["sent"] == 101
    assert desk.book.get(item.name)["wardrift"]["sha256"] == "a" * 64


@pytest.mark.parametrize("point", ["confirmation", "registration", "wake"])
def test_stop_invalidates_sharing_until_a_fresh_review(desk, monkeypatch, point):
    plan = review(desk, "Mesh", "wardrift")
    data, decision = challenge(desk, plan)
    queue = desk.queue
    with monkeypatch.context() as changes:
        if point == "confirmation":
            queue.cancel_all()
        else:
            name = "_queue_one" if point == "registration" else "_wake"
            original = getattr(queue, name)

            def interrupt(*args, **kwargs):
                queue.cancel_all()
                return original(*args, **kwargs)

            changes.setattr(queue, name, interrupt)
        assert desk.post(QUEUE, data, decision).status_code == 409
    assert queue.wait_idle(5) and not desk.replies.nodes and not queue._jobs
    assert desk.post(QUEUE, data).status_code == 409
    submit(desk, review(desk, "Mesh", "wardrift"))
    assert desk.replies.nodes


def advance(desk):
    file = desk.saved.files[1]
    desk.book.set(f"{desk.saved.id}/{file.name}", "wardrift", "retry", "", "",
                  sent=100, sha256=file.sha256)


def test_changed_receipt_file_or_document_refuses_before_sending(desk):
    data, decision = challenge(desk, review(desk, "Mesh", "wardrift"))
    advance(desk)
    assert desk.post(QUEUE, data, decision).status_code == 409
    assert desk.post(LIST, {}, revision=0).status_code == 409
    data, decision = challenge(desk, review(desk, "Aircraft", "wdgwars"))
    path = desk.store._saved_file(desk.saved, "originals", desk.saved.files[0].name)
    path.write_bytes(desk.archive + b"changed")
    assert desk.post(QUEUE, data, decision).status_code == 409
    assert not desk.replies.nodes and not desk.replies.files


def add_export(desk):
    session = desk.store.create("live", "Another recording")
    name = f"quartermaster_{session.id[:15]}-11.aircraft.json.gz"
    desk.store.write_export(session.id, name, desk.archive)
    desk.store.save(replace(session, state="stopped", stopped_at=time.time()))
    return session, name


def test_drive_exports_and_extra_private_fields(desk):
    session, name = add_export(desk)
    listing = desk.post(LIST, {}).json["result"]["summaries"]
    key, = [key for key, value in listing.items() if value["recording"] == session.id]
    data = dict(summary=key, destination="wdgwars")
    assert desk.post(REVIEW, data).status_code == 200
    for content in (desk.archive + desk.archive, compressed(dict(now=1, aircraft=[dict(hex="000001", track_log=[1])]))):
        desk.store.write_export(session.id, name, content)
        assert desk.post(REVIEW, data).status_code == 409
    assert not desk.book.entries()


def browser(desk, message):
    if message.get("progress"):
        assert desk.queue.wait_idle(5)
        return dict(air=[len(batch["aircraft"]) for batch in desk.replies.planes],
                    mesh=list(map(len, desk.replies.nodes)), placed=len(desk.replies.wars),
                    archives=len(desk.replies.files))
    if message.get("advance"):
        advance(desk)
        return {}
    if message.get("another"):
        session, _ = add_export(desk)
        return {"recording": session.id}
    assert message["path"] in (PAGE, COMMANDS, INVOKE) or message["path"].startswith("/work/assets/")
    with desk.client.open(**message) as response:
        return dict(status=response.status_code, contentType=response.content_type, body=response.get_data(as_text=True))


if __name__ == "__main__":
    with TemporaryDirectory() as folder, desktop(Path(folder)) as session:
        for line in sys.stdin:
            print(json.dumps(browser(session, json.loads(line))), flush=True)
