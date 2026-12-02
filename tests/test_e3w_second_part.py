from __future__ import annotations

import logging

import pytest

from src.core import diagnostics, redaction
from src.core.device_manager import DeviceManager, Origin, PortGated, SendRefused, Stop
from src.models.device import Device
from tests.ports import identified
from tests.test_meshtastic_fidelity import InertConnection


def _parts() -> list[str]:
    return ["UXJpYWRuZVJldmlldzAx", "VGVzdEtleUJ5dGVzMDI=", "Wjk3PQ=="]


def _no_run(text: str, parts: list[str]) -> bool:
    return not any(part[at:at + 4] in text for part in parts
                   for at in range(len(part) - 3))


@pytest.mark.parametrize("tail", ["VGVzdA", "VGVzdA=="], ids=["unpadded", "padded"])
@pytest.mark.parametrize("gap", [0, 33])
def test_mixed_short_key_tail_after_end_stays_hidden(tail, gap):
    prefix = "I (7) app: "
    parts = _parts()
    lines = [prefix + "-----BEGIN PRIVATE KEY-----", prefix + parts[0],
             prefix + "-----END PRIVATE KEY-----", *["wifi: scan completed"] * gap,
             prefix + "note: " + tail]

    result = redaction.redact("\n".join(lines), redaction.Known())

    safe = _no_run(result.text, [parts[0], tail])
    assert safe is (gap == 0)


def test_mixed_long_key_line_after_end_stays_hidden():
    prefix = "I (7) app: "
    parts = _parts()
    lines = [prefix + "-----BEGIN PRIVATE KEY-----", prefix + parts[0],
             prefix + "-----END PRIVATE KEY-----", prefix + "key bytes: " + parts[1],
             prefix + parts[2]]

    result = redaction.redact("\n".join(lines), redaction.Known())

    safe = _no_run(result.text, parts)
    assert safe is True


@pytest.mark.parametrize("tail", ["VGVzdA", "VGVzdA=="], ids=["unpadded", "padded"])
def test_short_key_token_before_trailing_prose_stays_hidden(tail):
    prefix = "I (7) app: "
    lines = [prefix + "-----BEGIN PRIVATE KEY-----", prefix + _parts()[0],
             prefix + "-----END PRIVATE KEY-----", prefix + "note: " + tail + " wrote it"]

    result = redaction.redact("\n".join(lines), redaction.Known())

    safe = _no_run(result.text, [_parts()[0], tail])
    assert safe is True
    assert "wrote it" not in result.text


def test_lowercase_short_tail_after_a_label_stays_hidden():
    prefix = "I (7) app: "
    tail = "abcdef"
    lines = [prefix + "-----BEGIN PRIVATE KEY-----", prefix + _parts()[0],
             prefix + "-----END PRIVATE KEY-----", prefix + "note: " + tail]

    result = redaction.redact("\n".join(lines), redaction.Known())

    safe = _no_run(result.text, [tail])
    assert safe is True


def test_plain_prose_and_other_dress_stay_visible_after_end():
    prefix = "I (7) app: "
    lines = [prefix + "-----BEGIN PRIVATE KEY-----", prefix + _parts()[0],
             prefix + "-----END PRIVATE KEY-----", prefix + "firmware ready",
             "D (2) other: scan finished"]

    result = redaction.redact("\n".join(lines), redaction.Known())

    assert "firmware ready" not in result.text
    assert "D (2) other: scan finished" not in result.text


def test_short_padded_token_in_another_dress_stays_visible():
    prefix = "I (7) app: "
    second = "D (2) other: "
    unrelated = "X (3) sensor: Q3JvPQ=="
    lines = [prefix + "-----BEGIN PRIVATE KEY-----", prefix + _parts()[0],
             prefix + "-----END PRIVATE KEY-----", prefix + _parts()[1],
             second + "-----BEGIN PRIVATE KEY-----", second + _parts()[0], unrelated]

    result = redaction.redact("\n".join(lines), redaction.Known())

    visible = unrelated in result.text
    assert visible is False


def test_unpadded_short_key_tail_after_end_is_withheld():
    prefix = "I (7) app: "
    tail = "VGVzdA"
    lines = [prefix + "-----BEGIN PRIVATE KEY-----", prefix + _parts()[0],
             prefix + "-----END PRIVATE KEY-----", prefix + tail]

    result = redaction.redact("\n".join(lines), redaction.Known())

    safe = _no_run(result.text, [_parts()[0], tail])
    assert safe is True


def test_second_key_in_other_dress_keeps_its_short_tail():
    parts = _parts()
    next_key = "S2V5TnVtYmVyVHdvRGF0YQ=="
    foreign_tail = "Wjk3PQ"
    first, second = "I (7) app: ", "D (2) other: "
    begin, end = "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"
    lines = [first + begin, first + parts[0], first + end,
             first + parts[1], second + begin, second + next_key,
             second + foreign_tail, second + end, first + parts[2]]

    result = redaction.redact("\n".join(lines), redaction.Known())

    safe = _no_run(result.text, [*parts, next_key, foreign_tail])
    assert safe is True
    assert result.removed.get("private-key") == 2


def test_report_says_how_many_possible_key_lines_each_known_section_lost(monkeypatch):
    prefix = "I (7) app: "
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    note = "-----BEGIN PRIVATE KEY----- " + _parts()[0] + " -----END PRIVATE KEY-----"
    records = [prefix + "-----BEGIN PRIVATE KEY-----",
               prefix + "-----END PRIVATE KEY-----",
               *(prefix + f"A{number:08x}B{number:08x}" for number in range(5))]
    for record in records:
        ring.emit(logging.LogRecord("cc.board", logging.INFO, __file__, 1,
                                   record, None, None))

    report = diagnostics.build_report(note, facts={}, logs="this_run", known=redaction.Known())

    note_count = "Possible private-key data was withheld from 1 line in your description."
    log_count = "Possible private-key data was withheld from 7 lines in the log of this run."
    has_note = note_count in report.text
    has_log = log_count in report.text
    assert has_note is True
    assert has_log is True
    safe = _no_run(report.text, _parts()[:1])
    assert safe is True


UNCERTAIN = ("A line from INERT_A could not be read safely. The app cannot tell whether "
             "this board is at its Dead Man's Switch prompt. Nothing was sent. Disconnect "
             "and connect again to start fresh.")
LINK_CHANGED = ("INERT_A has not shown a new Dead Man's Switch prompt since the link changed. "
                "Nothing was sent. Wait for the board's next output. Disconnect and connect "
                "again if it stays silent.")


def _gated_manager():
    dm = DeviceManager()
    conn = InertConnection("INERT_A")
    conn.write = lambda line: conn.writes.append(line)
    identified(dm, conn.port, conn)
    dm.attach_connection(Device(conn.port, firmware="marauder"), conn, owner="review")
    watch = dm._wires[conn.port].watch
    watch.port = conn.port
    return dm, conn, watch


def test_uncertain_mask_refuses_every_send_with_the_same_true_words():
    dm, conn, watch = _gated_manager()
    watch.mask_failed()

    with pytest.raises(PortGated) as command:
        dm.send_text(conn.port, "help", origin=Origin.PERSON)
    with pytest.raises(PortGated) as stopped:
        dm.send_text(conn.port, "stop", origin=Origin.BROADCAST, stop=Stop())
    with pytest.raises(SendRefused) as unlock:
        dm.unlock_gate(conn.port, "review-only-password", timeout=0, settle=0)

    same_words = [str(error.value) for error in (command, stopped, unlock)] == [UNCERTAIN] * 3
    assert same_words is True
    assert conn.writes == []


def test_link_change_needs_a_new_prompt_before_any_unlock():
    dm, conn, watch = _gated_manager()
    watch.mask_failed()
    watch.link_changed()

    with pytest.raises(SendRefused) as unlock:
        dm.unlock_gate(conn.port, "review-only-password", timeout=0, settle=0)
    with pytest.raises(PortGated) as command:
        dm.send_text(conn.port, "help", origin=Origin.PERSON)
    refused = str(unlock.value) == str(command.value) == LINK_CHANGED
    assert refused is True
    assert conn.writes == []

    watch.feed("suicide-gate: enter 'unlock <password>'")
    assert watch.notice == ""
    dm.unlock_gate(conn.port, "review-only-password", timeout=0, settle=0)
    assert len(conn.writes) == 1


def test_ordinary_output_after_link_change_lifts_the_gate():
    dm, conn, watch = _gated_manager()
    watch.mask_failed()
    watch.link_changed()

    watch.feed("ordinary output")

    assert watch.gated is False
    assert dm.port_state(conn.port).value == "identified"
