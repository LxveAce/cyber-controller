"""Plain lines and structured replies on the same feed."""

import pytest

from src.core.serial_handler import _CappedLine
from src.protocols import esp_at, events, get_protocol
from src.protocols.events import LineKind, TextLine
from tests.test_feed_tap import listen, settle
from tests.test_feed_tap import rig as rig


@pytest.mark.parametrize("firmware", ["raw", "", "unregistered", "generic"])
def test_generic_line_reaches_both_readers(rig, firmware):
    ingestor, connection = rig.wire(get_protocol(firmware))
    old = []
    ingestor.add_event_observer(lambda event, port: old.append(event))
    inbox = listen(ingestor.feed)
    line = "  OK  "
    connection.feed(line)
    settle(ingestor.feed)

    (view,) = old
    assert (view.event_type, view.data) == ("info", {"message": "OK"})
    assert len(inbox.records) == 1
    assert inbox.records == [TextLine(kind=LineKind.INFO, text="OK")]
    assert view.event is inbox.records[0] and view.raw == line
    assert not hasattr(view.event, "raw")


@pytest.mark.parametrize(("line", "ok", "ready", "message"), [
    ("ready", True, True, None),
    ("OK", True, None, None),
    ("ERROR", False, None, "ERROR"),
    ("Busy p...", False, None, "Busy p..."),
])
def test_at_status(line, ok, ready, message):
    event = get_protocol("esp_at").parse_line("  " + line + "\r\n")
    assert event == esp_at.AtStatus(ok=ok, ready=ready, message=message)


@pytest.mark.parametrize(("line", "value"), [
    ("+RESULT", None), ("+RESULT:", ""), (" +RESULT : a:b  ", "a:b"),
])
def test_at_response_keeps_the_first_separator(line, value):
    event = get_protocol("esp_at").parse_line(line)
    assert event == esp_at.AtResponse(response="RESULT", value=value)


@pytest.mark.parametrize(("prefix", "field"), [
    ("+", "response"), ("+RESULT:", "value"), ("busy ", "message"),
])
def test_at_reply_fields_are_bounded(prefix, field):
    parse = get_protocol("esp_at").parse_line
    line = prefix + "x" * (65536 - (len(prefix) if field == "message" else 0))
    event = parse(line)
    assert getattr(event, field) == (line if field == "message" else "x" * 65536)
    assert parse(line + "x") is None


@pytest.mark.parametrize(("firmware", "line", "name", "data"), [
    ("esp_at", "ready", "status", {"ok": True, "ready": True}),
    ("esp_at", "OK", "status", {"ok": True}),
    ("esp_at", "ERROR", "status", {"ok": False, "message": "ERROR"}),
    ("esp_at", "busy p...", "status", {"ok": False, "message": "busy p..."}),
    ("esp_at", "+RESULT", "info", {"response": "RESULT"}),
    ("esp_at", "+RESULT:", "info", {"response": "RESULT", "value": ""}),
    ("esp_at", "+RESULT: a:b", "info", {"response": "RESULT", "value": "a:b"}),
    ("esp_at", "AT+GMR", "info", {"message": "AT+GMR"}),
    ("esp_at", "boot OK", "info", {"message": "boot OK"}),
    ("meshtastic", "Node: OK", "info", {"message": "Node: OK"}),
])
def test_one_record_and_one_old_view(rig, firmware, line, name, data):
    ingestor, connection = rig.wire(get_protocol(firmware))
    old = []
    ingestor.add_event_observer(lambda event, port: old.append(event))
    inbox = listen(ingestor.feed)
    raw = " " + line + "\r\n"
    connection.feed(" \t ")
    connection.feed(raw)
    settle(ingestor.feed)

    (view,) = old
    event, heard = inbox.only()
    assert view.event is event and view.heard == heard
    assert (view.event_type, view.data, view.raw) == (name, data, raw)
    assert not hasattr(event, "raw")
    if name == "info" and "message" in data:
        assert event == TextLine(kind=LineKind.INFO, text=line)
    assert rig.pool.count == 0


@pytest.mark.parametrize(("firmware", "source"), [
    ("raw", "protocols"), ("meshtastic", "meshtastic"), ("esp_at", "esp_at"),
])
def test_a_cut_line_is_heard_before_its_length_is_checked(
        rig, firmware, source, monkeypatch, caplog):
    parser = get_protocol(firmware)
    ingestor, connection = rig.wire(parser)
    old, heard = [], []
    ingestor.add_event_observer(lambda event, port: old.append(event))
    inbox = listen(ingestor.feed)
    monkeypatch.setattr(parser.hearing, "heard", heard.append)
    monkeypatch.setattr(events, "_told", set())
    lines = [_CappedLine("private".ljust(n, "x")) for n in (80, 65536, 65537)]
    lines.extend([_CappedLine(lines[1] + " "), "  next  "])
    for line in lines:
        connection.feed(line)
    settle(ingestor.feed)

    assert heard == lines
    accepted = [lines[0], lines[1], lines[-1]]
    assert [view.raw for view in old] == accepted
    assert inbox.records == [TextLine(text=line.strip(), kind=LineKind.INFO)
                             for line in accepted]
    assert all(type(row.text) is str and not hasattr(row, "raw") for row in inbox.records)
    (message,) = caplog.messages
    assert f"{source} gave no TextLine" in message and "private" not in message
