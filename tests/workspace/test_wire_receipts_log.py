"""Exercise the Sharing document against a temporary upload ledger."""

import hashlib
import json
import sys
import tempfile
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src.core.uploads.ledger import (
    AUTH,
    DONE,
    DUPLICATE,
    NOTHING,
    PENDING,
    REJECTED,
    RETRY,
    UNCONFIRMED,
    Ledger,
)
from src.core.uploads.queue import UploadQueue
from src.ui.web.uploads_api import SERVICES
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/reports/sharing"
COMMAND = "sharing.receipts"
NAME = "sample.csv"


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def record(ledger, name, destination, state, content, sent=None):
    checksum = digest(content) if content else None
    key, _ = ledger.match(name, destination, checksum)
    ledger.set(key, destination, state, "private detail", "private reference",
               sha256=checksum, sent=sent)


def populate(ledger):
    record(ledger, NAME, "wigle", DONE, "first")
    record(ledger, NAME, "wigle", PENDING, "second")
    record(ledger, NAME, "wigle", UNCONFIRMED, "third")
    record(ledger, "renamed.csv", "wigle", PENDING, "first")
    record(ledger, "private/session.csv", "wigle", RETRY, "partial", 7)
    record(ledger, NAME, "wardrift", DONE, "second")
    record(ledger, "other.csv", "wardrift", DUPLICATE, "other")
    record(ledger, NAME, "wdgwars", REJECTED, None)
    record(ledger, "third.csv", "wdgwars", AUTH, "third")
    record(ledger, "empty.csv", "wdgwars", NOTHING, "empty")


@contextmanager
def desktop(folder, seed=populate):
    with ExitStack() as stack:
        guards = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.socket.bind", "socket.getaddrinfo", "subprocess.Popen",
            "serial.Serial.open", "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text", "src.core.device_manager.DeviceManager.send_bytes",
            "src.core.uploads.queue.UploadQueue._wake", "src.core.uploads.queue.UploadQueue._send",
            "src.core.uploads.queue.ServiceProvider._token", "src.core.uploads.wardrift.WardriftProvider._key",
        )]
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config.update(WORKSPACE_ENABLED=True)
        path = folder / "ledger.json"
        seed(Ledger(path))
        ledger = Ledger(path)
        queue = UploadQueue(ledger, {}, None, {name: object() for name in SERVICES})
        queue._blocked["wdgwars"] = ""
        queue._current = {"service": "wigle", "file": NAME, "done": 2, "total": 8}
        queue._failures = 1
        original = ledger.entries()
        state = queue.state()
        guards.append(stack.enter_context(patch.object(queue, "_settings", side_effect=AssertionError)))
        app.extensions["cc_field"]._services["uploads"] = queue
        client, headers = sign_in(app)
        reads = stack.enter_context(patch.object(ledger, "entries", wraps=ledger.entries))
        yield SimpleNamespace(client=client, headers=headers, app=app, original=original,
                              state=state, reads=reads, path=path)
    for guard in guards:
        guard.assert_not_called()


def selection(destination="all", content=""):
    return dict(destination=destination, nameHash=digest(NAME) if content else "",
                sha256=digest(content) if content else "")


def open_page(desk):
    _, boot, _ = bootstrap(desk.client, PAGE)
    commands = desk.client.get(COMMANDS).json
    sharing = [c for c in commands["commands"] if c["page"] == "sharing"]
    assert not boot["capabilities"].get("fixture")
    assert not any(c["id"] == "sharing.state" for c in sharing)
    item = next(c for c in sharing if c["id"] == COMMAND)
    assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=commands["revision"], request=selection())


def query(desk, event, **changes):
    response = desk.client.post(INVOKE, json=event | changes, headers=desk.headers)
    assert response.status_code == 200, response.json
    return response.json["result"]


def test_file_name_and_content_choose_a_receipt_at_each_destination(tmp_path):
    with desktop(tmp_path) as desk:
        event = open_page(desk)
        before = desk.path.read_bytes()
        first = query(desk, event, request=selection(content="first"))
        second = query(desk, event, request=selection(content="second"))
        for report, expected in [(first, {"wigle": "done"}), (second, {"wigle": "pending", "wardrift": "done"})]:
            rows = report["ledger"]["receipts"]
            assert len(rows) == 10
            assert next(r for r in rows if r["state"] == UNCONFIRMED)["queued"] is None
            assert {r["destination"]: r["state"] for r in rows if r["comparison"] == "match"} == expected
            assert next(r for r in rows if r["state"] == REJECTED)["comparison"] == "unknown"
            assert next(r for r in rows if r["sent"] == 7)["state"] == RETRY
            assert not any(value in json.dumps(report) for value in ("private", ".csv", NAME))
        assert any(r["comparison"] == "stale" and r["state"] == DONE for r in second["ledger"]["receipts"])
        assert desk.path.read_bytes() == before
        assert desk.reads.call_count == 2


def test_queue_counts_and_partial_progress_match_the_engine(tmp_path):
    with desktop(tmp_path) as desk:
        event = open_page(desk)
        for service in SERVICES:
            report = query(desk, event, request=selection(service))
            assert list(report["destinations"]) == [service]
            counts = report["destinations"][service]
            engine = desk.state["services"][service]
            assert counts["held"] == engine["blocked"]
            for field in ("waiting", "sent", "refused", "nothing", "unconfirmed"):
                assert counts[field] == engine[field]
            assert counts["busy"] == (service == desk.state["current"]["service"])
            assert report["saveFailures"] == desk.state["failures"]
        wigle = query(desk, event)["destinations"]["wigle"]
        assert (wigle["pending"], wigle["accepted"], wigle["waiting"]) == (2, 1, 3)
        assert wigle["progress"] == {"done": 2, "total": 8}


def test_shortened_version_keys_still_require_the_full_original_name(tmp_path):
    first, second = ("x" * 150 + ending for ending in ("a.csv", "b.csv"))

    def versions(ledger):
        for name in (first, second):
            record(ledger, name, "wigle", DONE, "original")
            record(ledger, name, "wigle", PENDING, "changed")

    with desktop(tmp_path, versions) as desk:
        request = selection("wigle", "changed") | {"nameHash": digest(second)}
        rows = query(desk, open_page(desk), request=request)["ledger"]["receipts"]
        assert len(rows) == 4
        assert [(row["fileId"], row["state"]) for row in rows if row["comparison"] == "match"] == [
            (digest(second), PENDING)
        ]
        assert all(row["comparison"] is None for row in rows if row["fileId"] == digest(first))


def test_stale_or_denied_requests_never_read_the_ledger(tmp_path):
    with desktop(tmp_path) as desk:
        event = open_page(desk)
        assert desk.client.post(INVOKE, json=event).status_code == 403
        assert desk.app.test_client().post(INVOKE, json=event).status_code == 401
        for changes, status in [
            (dict(revision=event["revision"] + 1), 409),
            (dict(id="sharing.queue"), 403),
            (dict(request=selection("send")), 400),
            (dict(request=selection() | {"sha256": "invalid"}), 400),
            (dict(request=selection() | {"confirm": True}), 409),
        ]:
            reply = desk.client.post(INVOKE, json=event | changes, headers=desk.headers)
            assert reply.status_code == status and reply.json["refused"]
        desk.reads.assert_not_called()


def test_zero_byte_history_is_incomplete(tmp_path):
    with desktop(tmp_path, lambda ledger: (tmp_path / "ledger.json").write_bytes(b"")) as desk:
        report = query(desk, open_page(desk))
        assert report["incomplete"] is True
        assert report["ledger"]["receipts"] == []


def test_partial_history_and_unknown_destinations_are_explicit(tmp_path):
    def damaged(ledger):
        record(ledger, "old.csv", "private", DONE, "unknown")
        path = tmp_path / "ledger.json"
        data = json.loads(path.read_text())
        data["files"]["broken"] = {"wigle": {"state": "unexpected"}}
        path.write_text(json.dumps(data))

    with desktop(tmp_path, damaged) as desk:
        report = query(desk, open_page(desk))
        assert report["incomplete"] and report["unknownDestinations"] == 1
        assert report["ledger"]["receipts"] == []
        assert "private" not in json.dumps(report)


def browser(desk, message):
    if message.get("evidence"):
        return dict(reads=desk.reads.call_count, entries=desk.original, state=desk.state)
    if message.get("expire"):
        desk.app.extensions["cc_field"].device_manager._devices.clear()
        return {}
    assert message["path"] in {PAGE, COMMANDS, INVOKE} or message["path"].startswith("/work/assets/")
    with desk.client.open(**message) as reply:
        return dict(status=reply.status_code, contentType=reply.content_type, body=reply.get_data(as_text=True))


if __name__ == "__main__":
    folder = Path(tempfile.mkdtemp())

    def partial(ledger):
        populate(ledger)
        path = folder / "ledger.json"
        data = json.loads(path.read_text())
        data["files"]["broken"] = {"wigle": {"state": "unexpected"}}
        path.write_text(json.dumps(data))

    with desktop(folder, partial) as session:
        for line in sys.stdin:
            print(json.dumps(browser(session, json.loads(line))), flush=True)
