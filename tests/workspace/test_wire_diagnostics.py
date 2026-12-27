"""Exercise the local summary and supplied snapshots without opening a device or listener."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from datetime import UTC, datetime, timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from src.core import diagnostics, redaction
from src.core.toolkit import fleet_drift
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/reports/diagnostics"
COMMAND = "diagnostics.summary"
PRIVATE = "private-example"
PLAN = f"{PRIVATE} relay 2.0 1.1\nB relay 2.0 -"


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


def browser(desk, message):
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
