"""What the activity log's answer gives of the records the workspace writes: each as it was
written, with only a home folder written from ``~``.

The records are made through the real routes of one app, into a real trail on disk: a target
action and an intent whose lines were cleaned of a password, one of them with a line the app
could not be sure went, a mesh message that was sent, and a diagnostics report that was saved.
The boards are the stand-in ports of the send gate's tests and a stand-in Meshtastic node. No
port is opened.
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("flask")

from src.config import settings as app_settings
from src.core import redaction
from src.core.broadcast import BroadcastVerb
from src.models.action import ActionCategory, TargetAction
from src.protocols import get_protocol_module
from src.security.audit_trail import AuditTrail
from tests.test_mesh_status_api import _burst
from tests.test_meshtastic_hub_wireup import _plug
from tests.test_web_target_actions import (  # noqa: F401
    _creds,
    safety_settings,
    with_table,
    ws,
)

USER = "Jane Q. Example"
HOME = rf"C:\Users\{USER}"


def fails_once_after(conn, count):
    """The port takes *count* lines in all and fails the write of the next in a way that may
    have put it on the board."""
    original = conn.write

    def write(text):
        if len(conn.wire) == count:
            conn.write = original
            raise OSError("The port went away")
        original(text)
    conn.write = write


def from_home(value):
    """*value*, details as the trail holds them, with the test's home folder written as ``~``
    in every text, and nothing else changed."""
    if isinstance(value, str):
        return value.replace(HOME, "~")
    if isinstance(value, list):
        return [from_home(item) for item in value]
    if isinstance(value, dict):
        return {name: from_home(item) for name, item in value.items()}
    return value


def texts(value, at=()):
    """Every text in *value*, by where it stands."""
    if isinstance(value, str):
        yield at, value
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from texts(item, (*at, index))
    elif isinstance(value, dict):
        for name, item in value.items():
            yield from texts(item, (*at, name))


def test_each_record_of_a_run_a_message_and_a_report_is_shown_as_it_was_written(
        ws, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(redaction.Known, "here", classmethod(
        lambda cls: redaction.Known(homes=(HOME,), user_names=(USER,))))
    monkeypatch.setattr(app_settings, "SETTINGS_PATH", tmp_path / "settings.json")
    app_settings.SETTINGS_PATH.write_text(json.dumps(app_settings._defaults_copy()),
                                          encoding="utf-8")
    # A target action of three lines: a home folder's path in the second, a password in the
    # third. An intent of three lines whose password begins the last, after its flag.
    with_table(monkeypatch, TargetAction(
        "Join", "join -a {index} -p hunter2", "Join this network", ActionCategory.UTILITY,
        pre_commands=["select -a {index}", rf"save -f {HOME}\caps\lab.pcap"]))
    monkeypatch.setitem(get_protocol_module("marauder").BROADCAST_CAPABILITIES,
                        BroadcastVerb.FIND_APS,
                        ((rf"save -f {HOME}\scans", "join -a 3 -p"), "hunter2 two"))
    trail = AuditTrail(tmp_path / "log" / "audit-trail.jsonl")
    ws.audit = trail
    conn = ws.board()
    ws.start(host_shell_loopback=True)

    action = ws.post("/api/targets/action", {
        "target": ws.found(), "port": "COM7", "action": "Join", "confirm": True,
        "lines": ["select -a 3", rf"save -f {HOME}\caps\lab.pcap", "join -a 3 -p hunter2"]})
    assert action.status_code == 200
    [signature] = [intent["signature"] for intent in ws.client.get("/api/broadcast/intents")
                   .get_json() if intent["verb"] == "find_aps"]
    fails_once_after(conn, len(conn.wire) + 2)
    intent = ws.post("/api/broadcast/intent",
                     {"verb": "find_aps", "signature": signature, "confirm": True})
    assert intent.get_json()["unknown"] == 1
    node = _plug(ws.hub, "COM-MESH")
    _burst(node)
    message = ws.post("/api/mesh/messages",
                      {"port": "COM-MESH", "text": rf"notes are in {HOME}\mesh.txt"})
    assert message.get_json()["state"] == "sent"
    report = ws.post("/api/diagnostics", {"note": rf"it broke in {HOME}", "logs": "none"})
    assert report.status_code == 200
    assert ws.client.get(f"/api/diagnostics/{report.get_json()['id']}").status_code == 200
    stored = trail.path.read_bytes()

    answer = ws.client.get("/api/activity-log")

    assert answer.status_code == 200
    shown = [(record["action"], record["details"])
             for record in reversed(answer.get_json()["records"])]
    written = [(entry.action, entry.details) for entry in trail.entries]
    assert [action for action, _details in written] == [
        "target_action", "broadcast_intent", "mesh_message_sent", "diagnostics_given"]
    run, sent = dict(written)["target_action"], dict(written)["broadcast_intent"]
    assert run["command"] == rf"select -a 3 ; save -f {HOME}\caps\lab.pcap ; join -a 3 -p [removed]"
    assert (sent["command"], sent["not_known"]) == (rf"save -f {HOME}\scans ; join -a 3 -p",
                                                    "[removed]")
    assert shown == [(action, from_home(details)) for action, details in written]
    run, sent = dict(shown)["target_action"], dict(shown)["broadcast_intent"]
    assert run["command"] == r"select -a 3 ; save -f ~\caps\lab.pcap ; join -a 3 -p [removed]"
    assert (sent["command"], sent["not_known"]) == (r"save -f ~\scans ; join -a 3 -p", "[removed]")
    for (_action, details), (_same, as_shown) in zip(written, shown):
        given = dict(texts(as_shown))
        for at, text in texts(details):
            assert (given[at] == "") is (text == ""), at
            assert ("[removed]" in given[at]) is ("[removed]" in text), at
    assert "users" not in answer.get_data(as_text=True).casefold()
    assert trail.path.read_bytes() == stored
    assert trail.verify_integrity()[0] is True
