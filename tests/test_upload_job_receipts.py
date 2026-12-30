import gzip
import socket
from unittest.mock import Mock

import pytest

from src.core import wardrive_upload as W
from src.core.uploads import keys
from src.core.uploads.ledger import Ledger
from src.core.uploads.queue import ServiceProvider, UploadQueue, upload_file
from src.core.uploads.wardrift import WardriftProvider
from tests.test_uploads_core import WDG_KEY, WIGLE_KEY, Service, digest, mesh_file, node, survey
from tests.test_wardrive_upload import Replies

JOB = (202, {"ok": True, "job_id": 42})
DONE = (200, {"ok": True, "status": "done"})
BUSY = (200, {"ok": True, "status": "processing"})


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    tokens = {"wdgwars": WDG_KEY, "wigle": WIGLE_KEY, "wardrift": "example-key"}
    monkeypatch.setattr(keys, "key", tokens.get)
    monkeypatch.setattr(socket.socket, "connect", Replies.offline)
    monkeypatch.setattr(W, "_pause", lambda delay: None)


def open_queue(tmp_path, transport, service="wdgwars"):
    provider = (WardriftProvider(lambda: {}, transport=transport) if service == "wardrift"
                else ServiceProvider(service, transport=transport))
    return UploadQueue(Ledger(tmp_path / "ledger.json"), {}, None, {service: provider})


def receipt(tmp_path, path, service="wdgwars"):
    row = Ledger(tmp_path / "ledger.json").get(path.name)[service]
    return row["state"], row["ref"], row["tries"]


@pytest.mark.parametrize("stop_during_post", [False, True])
def test_closing_at_the_first_wait_leaves_a_job_and_a_second_copy_warning(
    tmp_path, monkeypatch, stop_during_post,
):
    path = survey(tmp_path)
    remote = Service(JOB)

    def request(*args):
        if stop_during_post:
            queue.cancel_all()
        return remote(*args)

    def close(delay):
        raise SystemExit

    monkeypatch.setattr(W, "_pause", close)
    queue = open_queue(tmp_path, request)
    assert queue._queue([upload_file(path)], ["wdgwars"])["queued"] == 1
    with pytest.raises(SystemExit):
        queue._drain()

    assert receipt(tmp_path, path) == ("unconfirmed", "42", 1)
    reopened = open_queue(tmp_path, remote)
    assert reopened.outcomes(digest())["wdgwars"]["detail"] == W.JOB.format(job=42)
    review = reopened.enqueue([path], ["wdgwars"], user="test", confirmed=False)
    assert review["again"] == 1 and "second copy" in review["reasons"][1]
    assert reopened.enqueue([path], ["wdgwars"], user="test", confirmed=True)["queued"] == 0
    assert [call[0] for call in remote.asked] == ["POST"]


@pytest.mark.parametrize("end, state, ref, reads", [
    ("done", "done", "42", 1),
    ("failed", "rejected", "", 1),
    ("processing", "unconfirmed", "42", 7),
    ("stop", "unconfirmed", "42", 2),
])
def test_the_job_and_its_answer_count_as_one_attempt(tmp_path, end, state, ref, reads):
    path = survey(tmp_path, "drive.aircraft.json.gz", gzip.compress(b"{}"))
    remote = Service(JOB, BUSY if end == "stop" else (200, {"ok": True, "status": end}))
    during_reads = []

    def request(method, *args):
        reply = remote(method, *args)
        if method == "GET":
            during_reads.append(receipt(tmp_path, path))
            if end == "stop" and len(during_reads) == 2:
                queue.cancel_all()
                raise W.UploadStopped
        return reply

    queue = open_queue(tmp_path, request)
    queue._queue([upload_file(path)], ["wdgwars"])
    queue._drain()
    assert during_reads == [("unconfirmed", "42", 1)] * reads
    assert receipt(tmp_path, path) == (state, ref, 1)
    assert [call[0] for call in remote.asked] == ["POST"] + ["GET"] * reads


@pytest.mark.parametrize("failed_save", ["unconfirmed", "done"])
def test_either_save_can_keep_the_attempt_if_the_other_fails(tmp_path, monkeypatch, failed_save):
    path = survey(tmp_path)
    remote = Service(JOB, DONE)
    queue = open_queue(tmp_path, remote)
    save = queue._ledger._save
    writes = []

    def refuse(rows):
        state = rows[path.name]["wdgwars"]["state"]
        writes.append(state)
        if state == failed_save:
            raise OSError("busy")
        save(rows)

    monkeypatch.setattr(queue._ledger, "_save", refuse)
    queue._queue([upload_file(path)], ["wdgwars"])
    queue._drain()
    queue._drain()
    assert writes.count(failed_save) == 2 and queue.state()["failures"] == 1
    assert [call[0] for call in remote.asked] == ["POST", "GET"]
    kept = "done" if failed_save == "unconfirmed" else "unconfirmed"
    assert receipt(tmp_path, path) == (kept, "42", 1)


@pytest.mark.parametrize("failure", ["unexpected", "missing", "stopped", "unclear", "retry"])
def test_a_failed_read_cannot_put_the_file_back_in_the_queue(tmp_path, monkeypatch, failure):
    path = survey(tmp_path)
    remote = Service(JOB, DONE)
    queue = open_queue(tmp_path, remote)

    def read(*args):
        if failure == "unexpected":
            raise RuntimeError
        if failure == "missing":
            raise FileNotFoundError
        if failure == "stopped":
            queue.cancel_all()
            queue._queue([upload_file(path)], ["wdgwars"], again=True)
            raise W.UploadStopped
        return {} if failure == "unclear" else W.outcome(W.RETRY, "Try later")

    monkeypatch.setattr(W, "wdgwars_job_outcome", read)
    queue._queue([upload_file(path)], ["wdgwars"])
    queue._drain()
    queue._drain()
    assert receipt(tmp_path, path) == ("unconfirmed", "42", 1)
    assert not queue._jobs
    assert [call[0] for call in remote.asked] == ["POST", "GET"]


@pytest.mark.parametrize("service, answer", [
    ("wigle", {"success": True}),
    ("wardrift", {"item_count": 1}),
    ("wdgwars", {"meshcore_imported": 1}),
])
def test_an_upload_without_a_job_counts_its_only_answer(tmp_path, service, answer):
    path = mesh_file(tmp_path, [node("0123abcd")]) if service == "wdgwars" else survey(tmp_path)
    remote = Service((200, answer))
    queue = open_queue(tmp_path, remote, service)
    queue._queue([upload_file(path)], [service])
    queue._ledger.set = Mock(wraps=queue._ledger.set)
    queue._drain()
    assert receipt(tmp_path, path, service) == ("done", "", 1)
    assert [call[0] for call in remote.asked] == ["POST"]
    queue._ledger.set.assert_called_once()
    assert queue._ledger.set.call_args.kwargs["tried"] is True
