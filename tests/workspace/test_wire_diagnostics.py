"""Exercise the local summary and supplied snapshots without opening a device or listener."""

import json
import sys
import threading
from contextlib import ExitStack, contextmanager, redirect_stderr
from datetime import UTC, datetime, timedelta
from io import StringIO
from types import SimpleNamespace
from typing import Annotated
from unittest.mock import patch

from src.core import diagnostics, redaction
from src.core.observe.feed import AtClose, EventFeed, HandlerState, Heard, Link
from src.core.toolkit import fleet_drift
from src.protocols.events import BoardSaid, Length, record
from src.ui.web.workspace.kit import providers
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/reports/diagnostics"
COMMAND = "diagnostics.summary"
PRIVATE = "private-example"
PLAN = f"{PRIVATE} relay 2.0 1.1\nB relay 2.0 -"
READER_FIELDS = (
    "name queue at_close raw waiting waiting_bytes dropped raw_dropped late lost "
    "calls failed in_flight slowest_ms"
).split()


@record
class Status(BoardSaid):
    word: Annotated[str, Length(0, 32)]


def publish(feed, seq, session=1, line="private-line"):
    heard = Heard(session=session, seq=seq, port="private-port", firmware="demo",
                  link=Link.WIRED, at=float(seq), wall=1000.0 + seq)
    feed.publish(Status(word="private-event"), heard, line)


@contextmanager
def desktop():
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen",
            "serial.Serial.open", "serial.tools.list_ports.comports",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        stack.enter_context(patch("src.ui.web.diagnostics_api._saved", return_value={}))
        stack.enter_context(patch.object(redaction.Known, "here", return_value=redaction.Known()))
        stack.enter_context(patch.object(diagnostics.host_platform, "description", return_value="Offline"))
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        manager = app.extensions["cc_field"].device_manager
        manager.get_device("USB-A").serial_number = PRIVATE
        client, headers = sign_in(app)
        reports, comparisons = [], []
        build = diagnostics.build_report
        compare = fleet_drift.compare_fleet

        def record_report(note, **options):
            assert note == "" and options["logs"] == "none"
            assert PRIVATE in options["known"].device_names
            reports.append(build(note, **options))
            return reports[-1]

        def record_comparison(*args, **options):
            comparisons.append(compare(*args, **options))
            return comparisons[-1]

        stack.enter_context(patch.object(diagnostics, "build_report", record_report))
        stack.enter_context(patch.object(fleet_drift, "compare_fleet", record_comparison))
        yield SimpleNamespace(app=app, client=client, headers=headers, manager=manager,
                              reports=reports, comparisons=comparisons)
    for operation in blocked:
        operation.assert_not_called()


def event(desk):
    _, boot, _ = bootstrap(desk.client, PAGE)
    snapshot = desk.client.get(COMMANDS).json
    command, = (c for c in snapshot["commands"] if c["page"] == "diagnostics")
    assert command["id"] == COMMAND and command["dangerClass"] == ["READ"]
    assert command["confirmation"] == "none" and COMMAND not in snapshot["disabled"]
    assert "fixture" not in boot["capabilities"]
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=snapshot["revision"], request=dict(expected="", observed=""))


def check_evidence(desk, response):
    assert response.status_code == 200
    assert PRIVATE.encode() not in response.data and b"USB-" not in response.data
    result = response.json["result"]
    report = desk.reports[-1]
    assert result["report"] == dict(text=report.text, size=report.size, sha256=report.sha256,
                                    made_at=report.made_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                    removed=report.removed)
    assert "devices: 2" in report.text and "connected: 1" in report.text
    rows = result["fleet"]["boards"]
    actual = desk.comparisons[-1]
    assert len(rows) == len(actual)
    for row, board in zip(rows, actual, strict=True):
        assert row["state"] == board.state
        assert row["unknown_fields"] == list(board.unknown_fields)
        age = board.observed_age
        assert row["age_seconds"] == (age.total_seconds() if age is not None else None)
        assert [d["field"] for d in row["differences"]] == [d.field for d in board.differences]
        for value, change in zip(row["differences"], board.differences, strict=True):
            if change.field == "role" or PRIVATE in (change.expected, change.observed):
                assert value["expected"] == value["observed"] == "[withheld]"
            else:
                assert value["expected"] == change.expected
                assert value["observed"] == change.observed
    return rows


def test_summary_and_offline_differences():
    with desktop() as desk:
        call = event(desk)

        def submit(expected="", observed=""):
            data = call | {"request": dict(expected=expected, observed=observed)}
            return check_evidence(desk, desk.client.post(INVOKE, json=data, headers=desk.headers))

        assert submit() == []
        now = datetime.now(UTC).isoformat(timespec="seconds")
        report = f"{PRIVATE} relay 2.0 - {now} verified"
        same, missing = submit(PLAN, report)
        assert not same["differences"] and same["unknown_fields"] == ["radio.revision"]
        assert missing["state"] == "missing"
        changed, _ = submit(PLAN, report.replace("2.0", "2.1"))
        assert changed["differences"] == [
            dict(field="main.revision", expected="2.0", observed="2.1")]
        hidden, _ = submit(PLAN, f"{PRIVATE} {PRIVATE} {PRIVATE} - {now} verified")
        assert len(hidden["differences"]) == 2
        for ambiguous in (report + "\n" + report, report.replace("verified", "unverified"),
                          report.replace(now, "2000-01-01T00:00:00Z")):
            assert submit(PLAN, ambiguous)[0]["state"] == "unresolved"
        assert len(desk.reports) == len(desk.comparisons) == 7


def test_refusals_do_not_compute_or_echo():
    with desktop() as desk:
        call = event(desk)
        assert desk.app.test_client().post(INVOKE, json=call).status_code == 401
        assert desk.client.post(INVOKE, json=call).status_code == 403
        remote = desk.headers | {"X-Forwarded-For": "192.0.2.1"}
        assert desk.client.post(INVOKE, json=call, headers=remote).status_code == 403
        for changes, status in (
            (dict(revision=call["revision"] + 1), 409),
            (dict(request=dict(expected="", observed="", logs="this_run")), 409),
            (dict(request=dict(expected=PRIVATE, observed="")), 400),
            (dict(request=dict(expected=PLAN, observed="B relay 2 - yesterday verified")), 400),
        ):
            response = desk.client.post(INVOKE, json=call | changes, headers=desk.headers)
            assert response.status_code == status and PRIVATE.encode() not in response.data
        assert not desk.reports and not desk.comparisons


@contextmanager
def feed_desktop():
    with desktop() as desk:
        feed = EventFeed()
        desk.app.config["cc_hub"] = SimpleNamespace(feed=feed)
        feed.open(1)
        try:
            yield desk, feed
        finally:
            assert feed.shutdown(0).wait(10)


def preview_feed(desk, call):
    response = desk.client.post(INVOKE, json=call, headers=desk.headers)
    assert check_evidence(desk, response) == []
    for marker in (b"private-event", b"private-line", b"private-port", b"private-exception",
                   b"PrivateFeedError"):
        assert marker not in response.data
    return response.json["result"]["feed"]


def check_readers(desk, call, feed):
    before = feed.handlers()
    with patch.object(feed, "handlers", wraps=feed.handlers) as read:
        result = preview_feed(desk, call)
        read.assert_called_once_with()
    assert feed.handlers() == before
    expected = []
    for state in before:
        row = {key: getattr(state, key) for key in READER_FIELDS}
        row["at_close"] = state.at_close.value if state.at_close else None
        expected.append(row)
    assert result == {"mailbox_bytes": 8_388_608, "handlers": expected}
    return result["handlers"]


def test_feed_counts_keep_duplicate_names_and_separate_lines_from_records():
    def fail(event, heard):
        raise RuntimeError("private-exception")

    with feed_desktop() as (desk, feed):
        call = event(desk)
        feed.on(fail, Status, name="same")
        publish(feed, 1, session=2)
        lines = []
        feed.on(lambda event, heard, line: lines.append(line), name="same", queue=2,
                at_close=AtClose.DROP, raw=True)
        publish(feed, 1, line="private-line" + "x" * EventFeed.MAILBOX_BYTES)
        assert feed.idle(10) and lines == [None]
        inline, mailbox = check_readers(desk, call, feed)
        assert inline["queue"] == 0 and inline["at_close"] is None
        assert inline["late"] == inline["failed"] == inline["calls"] == 1
        assert isinstance(inline["slowest_ms"], float)
        assert mailbox["at_close"] == "drop" and mailbox["raw"] is True
        assert mailbox["raw_dropped"] == mailbox["calls"] == 1
        assert mailbox["dropped"] == mailbox["lost"] == mailbox["failed"] == 0


def test_feed_keeps_a_closed_reader_until_its_call_returns():
    entered, release = threading.Event(), threading.Event()

    def hold(event, heard, line):
        entered.set()
        release.wait()

    with feed_desktop() as (desk, feed):
        call = event(desk)
        reader = feed.on(hold, name="held", queue=1, at_close=AtClose.DRAIN, raw=True)
        try:
            publish(feed, 1)
            assert entered.wait(10)
            publish(feed, 2)
            publish(feed, 3)
            waiting, = check_readers(desk, call, feed)
            assert waiting["waiting"] == waiting["dropped"] == 1
            assert waiting["in_flight"] == waiting["calls"] == 1
            assert waiting["waiting_bytes"] > 0 and waiting["lost"] == 0
            assert check_readers(desk, call, feed) == [waiting]
            closing = reader.close(0)
            closed, = check_readers(desk, call, feed)
            assert closed["lost"] == closed["in_flight"] == 1
            assert closed["waiting"] == closed["waiting_bytes"] == 0
        finally:
            release.set()
        assert closing.wait(10)
        assert check_readers(desk, call, feed) == []


def test_feed_read_follows_access_and_final_document_check():
    with (
        patch.object(providers.FieldDocuments, "read_role", return_value="operator") as role,
        feed_desktop() as (desk, feed),
        patch.object(feed, "handlers", wraps=feed.handlers) as read,
    ):
        call = event(desk)
        assert desk.client.post(INVOKE, json=call).status_code == 403
        role.return_value = "guest"
        assert desk.client.post(INVOKE, json=call, headers=desk.headers).status_code == 403
        role.return_value = "operator"
        stale = call | {"revision": call["revision"] + 1}
        assert desk.client.post(INVOKE, json=stale, headers=desk.headers).status_code == 409
        read.assert_not_called()
        assert preview_feed(desk, call)["handlers"] == []
        read.assert_called_once_with()

        def change_inventory(*args, **kwargs):
            desk.manager.get_device("USB-A").connected = False
            return ()

        with patch.object(fleet_drift, "compare_fleet", change_inventory):
            assert desk.client.post(INVOKE, json=call, headers=desk.headers).status_code == 409
        read.assert_called_once_with()


def test_feed_unavailable_preserves_the_report_without_disclosing_the_error(caplog):
    class PrivateFeedError(Exception):
        pass

    with desktop() as desk:
        call = event(desk)
        assert preview_feed(desk, call) is None
        feed = EventFeed()
        desk.app.config["cc_hub"] = SimpleNamespace(feed=feed)
        with patch.object(feed, "handlers", side_effect=PrivateFeedError("private-exception")):
            assert preview_feed(desk, call) is None
        assert "PrivateFeedError" not in caplog.text and "private-exception" not in caplog.text


def browser(desk, message):
    if "readers" in message:
        rows = []
        for row in message["readers"]:
            if row["at_close"]:
                row["at_close"] = AtClose(row["at_close"])
            rows.append(HandlerState(**row))
        desk.app.config["cc_hub"] = SimpleNamespace(feed=SimpleNamespace(handlers=lambda: rows))
        return True
    if "counts" in message:
        return [len(desk.reports), len(desk.comparisons)]
    if "change" in message:
        desk.manager.get_device("USB-A").connected = False
        return True
    if "time" in message:
        return (datetime.now(UTC) - timedelta(minutes=5)).isoformat(timespec="minutes")
    path = message["path"]
    assert path in (PAGE, COMMANDS, INVOKE) or path.startswith("/work/assets/")
    with desk.client.open(path, method=message["method"], headers=message["headers"],
                          data=message["body"]) as response:
        if path == INVOKE and response.status_code == 200:
            check_evidence(desk, response)
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    with desktop() as session:
        for line in sys.stdin:
            print(json.dumps(browser(session, json.loads(line))), flush=True)
