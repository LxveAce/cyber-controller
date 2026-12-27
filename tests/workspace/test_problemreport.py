import json
import secrets
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.core import diagnostics, redaction
from src.ui.web import diagnostics_api
from tests.workspace.bench import INVOKE, Bench, signed_in, workspace_app
from tests.workspace.panel_shell import respond

NOTE = "drawer sticks at noon"
PRIVATE = "SampleStation"
COMMANDS = {"help.report", "help.support", "help.copy", "help.save", "help.issue", "terminal.exclude"}


@contextmanager
def opened():
    ring = diagnostics.RingLogHandler()
    known = redaction.Known(network_names=(PRIVATE,))
    data = diagnostics_api.Gathered({"ui": "web"}, known, ("computer",), ("user",))
    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("serial.Serial.open", side_effect=AssertionError),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch.object(diagnostics_api, "gathered", return_value=data) as gather,
        patch.object(diagnostics, "get_ring_handler", return_value=ring) as current,
        patch.object(diagnostics, "_LOG_FILE", None),
        workspace_app(specimen=False) as app,
    ):
        field = app.extensions["cc_field"]
        field.audit = Mock()
        yield SimpleNamespace(bench=signed_in(app, "help"), field=field, ring=ring,
                              current=current, gather=gather, app=app)


@pytest.fixture
def desk():
    with opened() as state:
        yield state


def test_access(desk):
    b = desk.bench
    assert not COMMANDS.intersection(b.snapshot()["disabled"])
    assert b.send("help.support").state == "done"
    assert not desk.gather.called
    event = dict(id="help.report", registryRevision=b.snapshot()["revision"],
                 documentId=b.document, revision=b.boot["revision"], request=dict(note=NOTE, logs="none"))
    assert b.client.post(INVOKE, json=event).status_code == 403
    headers = {"X-Forwarded-For": "192.0.2.3", "X-CSRF-Token": b.csrf}
    assert b.client.post(INVOKE, headers=headers, json=event).status_code == 403
    snap = b.client.get("/api/work/commands", headers=headers).json
    assert {c["id"] for c in snap["commands"]} & COMMANDS == {"help.support", "help.report", "help.copy"}
    desk.field.local_only = False
    assert b.send("help.report", note=NOTE, logs="none").status == 403
    assert not desk.gather.called


def report(b, note=NOTE, logs="none"):
    result = b.send("help.report", note=note, logs=logs)
    assert result.state == "done", result
    return result.result["preview"]


def test_private_report_and_review(desk, caplog):
    b = desk.bench
    note = NOTE + " SampleStation 192.0.2.23 lat=48.123456 password=private-key-example"
    for logs in ("none", "this_run", "log_file"):
        made = report(b, note, logs)
        body = made["body"]
        data = desk.gather.return_value
        expected = diagnostics.build_report(note, facts=data.facts, logs=logs, known=data.known,
                                            now=datetime.fromisoformat(made["madeAt"]),
                                            not_listed=data.not_listed, passed_over=data.passed_over)
        assert body.encode() == expected.text.encode()
        assert NOTE in body and "Not looked for" in body and "could not list" in body
        assert all(value not in body for value in (PRIVATE, "192.0.2.23", "48.123456", "private-key-example"))
        assert made["logs"] == logs
        assert ("The log file could not be read." in body) == (logs == "log_file")
        assert ("Nothing was logged." in body) == (logs == "this_run")
        assert len(body.encode()) == made["size"]
        assert sha256(body.encode()).hexdigest() == made["sha256"]
    assert b.send(made["copy"]).result["ready"]["sha256"] == made["sha256"]
    assert b.send(made["save"], confirm=False).status == 428
    save = b.send(made["save"])
    assert save.state == "done" and str(made["size"]) in save.review
    issue = b.send(made["issue"])
    assert issue.result["ready"]["url"] == "https://github.com/LxveAce/cyber-controller/issues/new"
    assert "public" in issue.review and "blank" in issue.review
    assert desk.gather.call_count == 3
    for item in (b.unseen(), desk.field.audit.call_args_list, caplog.text, save.review, issue.review):
        assert NOTE not in str(item) and PRIVATE not in str(item) and "private-key-example" not in str(item)
    assert b.send("help.copy", sha256=made["sha256"], checked=False).state == "refused"
    assert b.send("help.report", note="x" * 4001, logs="none").field == "note"
    assert b.send("help.report", note="", logs="other").field == "logs"
    assert "(no description given)" in report(b, None, None)["body"]


@pytest.mark.parametrize("clock", ["monotonic", "time"])
def test_held(desk, clock):
    b = desk.bench
    made = report(b)
    assert Bench(b.client, "help").send(made["copy"]).status == 404
    with patch.object(diagnostics_api, clock, return_value=getattr(diagnostics_api, clock)() + 1801):
        assert b.send(made["save"]).status == 404
    assert b.send(made["copy"]).status == 404
    first = report(b, "first")
    for index in range(4):
        fresh = report(b, str(index))
    assert b.send(first["copy"]).status == 404
    assert b.send(fresh["copy"]).state == "done"
    assert b.send("help.copy", sha256="0" * 64, checked=True).status == 404
    held = desk.app.extensions["cc_problem_reports"]._held
    assert len(held._reports) == 4
    assert all(held.get(key) is None for key in held._reports)


def test_serial_cutoff(desk):
    b, ring = desk.bench, desk.ring
    for port in ("one", "two"):
        ring.terminal_line(port, 1, port, "before-" + port)
    ring.terminal_line("one", 1, "one", "-----BEGIN PRIVATE KEY-----")
    old = report(b, logs="this_run")
    assert "before-two" in old["body"]
    assert b.send("terminal.exclude", scope="one").state == "refused"
    assert b.send("terminal.exclude", scope="all_ports", confirm=False).status == 428
    assert len(ring.terminal_sources()) == 2
    done = b.send("terminal.exclude", scope="all_ports")
    assert "every port" in done.review and done.state == "done"
    assert not ring.terminal_sources()
    for port in ("one", "two"):
        ring.terminal_line(port, 1, port, "after-" + port)
    body = report(b, logs="this_run")["body"]
    assert "after-two" in body and "before-two" not in body
    assert "Output withheld" in body and "after-one" not in body
    assert b.send(old["copy"]).state == "done"
    desk.current.return_value = None
    assert b.send("terminal.exclude", scope="all_ports").code == "unavailable"


def test_changed_during_review(desk):
    b = desk.bench
    post = b.client.post

    def send(path, **kwargs):
        if "X-Workspace-Decision" in kwargs["headers"]:
            desk.current.return_value = diagnostics.RingLogHandler()
        return post(path, **kwargs)

    desk.ring.terminal_line("one", 1, "one", "keep")
    with patch.object(b.client, "post", send):
        assert b.send("terminal.exclude", scope="all_ports").state == "refused"
    assert desk.ring.terminal_sources()


def test_legacy_id_only_serves_legacy_bytes(desk):
    b = desk.bench
    headers = {"X-CSRF-Token": b.csrf}
    path = "/api/diagnostics"
    assert b.client.post(path, json={}).status_code == 403
    made = b.client.post(path, headers=headers, json={"note": NOTE}).json
    assert made["logs"] == "this_run"
    endpoint = path + "/" + made["id"]
    assert b.client.head(endpoint).data == b""
    assert b.client.get(endpoint).data == made["text"].encode()
    assert b.send("help.copy", sha256=made["sha256"], checked=True).status == 404
    report(b)
    held = desk.app.extensions["cc_problem_reports"]._held
    assert b.client.get(path + "/" + next(reversed(held._reports))).status_code == 404
    history = path + "/terminal-history"
    assert b.client.post(history, headers=headers, json={"scope": "all_ports"}).json == {"ok": True}


def test_summary_builds_a_log_free_report_without_evicting_help(desk):
    b = desk.bench
    first = report(b)
    for index in range(3):
        report(b, str(index))
    desk.ring.terminal_line("one", 1, "one", "absent-from-summary")
    summary = Bench(b.client, "diagnostics").send("diagnostics.summary", expected="", observed="")
    assert summary.state == "done"
    body = summary.result["report"]["text"]
    assert "(no description given)" in body and "absent-from-summary" not in body
    assert summary.result["fleet"]["boards"] == []
    assert desk.gather.call_count == 5
    assert b.send(first["copy"]).state == "done"


def test_bytes_changed_after_approval(desk):
    b = desk.bench
    made = report(b)
    post = b.client.post
    held = desk.app.extensions["cc_problem_reports"]._held

    def send(path, **kwargs):
        if "X-Workspace-Decision" in kwargs["headers"]:
            key, = held._reports
            awake, wall, item, owner = held._reports[key]
            damaged = replace(item, text=item.text.replace(NOTE, "x" * len(NOTE)))
            held._reports[key] = awake, wall, damaged, owner
        return post(path, **kwargs)

    with patch.object(b.client, "post", send):
        assert b.send(made["save"]).state == "refused"
    assert b.send(made["copy"]).state == "refused"


if __name__ == "__main__":
    with opened() as state:
        for line in sys.stdin:
            print(json.dumps(respond(state.bench.client, json.loads(line))), flush=True)
