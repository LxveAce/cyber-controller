"""Private-key boundaries and uncertain gate masks."""

from __future__ import annotations

import logging
import random
import time

import pytest

from src.core import diagnostics, redaction
from src.core.deadman_auth import GateWatch
from src.core.device_manager import DeviceManager, Origin, PortGated, PortState, SendRefused, Stop
from src.core.serial_handler import SerialConnection
from src.models.device import Device
from tests.ports import identified
from tests.test_meshtastic_fidelity import InertConnection


def _parts() -> list[str]:
    return ["UXJpYWRuZVJldmlldzAx", "VGVzdEtleUJ5dGVzMDI=", "Wjk3PQ=="]


def _no_key_run(text: str, parts: list[str]) -> bool:
    return not any(part[pos:pos + 4] in text
                   for part in parts for pos in range(len(part) - 3))


def _leak_positions(text: str, parts: list[str]) -> list[tuple[int, int, int]]:
    return [(part_index, pos, text.index(part[pos:pos + 4]))
            for part_index, part in enumerate(parts)
            for pos in range(len(part) - 3) if part[pos:pos + 4] in text]


@pytest.mark.parametrize("eol", ["\n", "\r", "\r\n"], ids=["lf", "cr", "crlf"])
@pytest.mark.parametrize("place", [0, 1, 2, 3])
@pytest.mark.parametrize("dress", ["bare", "timestamp", "port", "ansi"])
def test_key_after_forged_end_has_no_four_character_run(eol, place, dress):
    parts = _parts()
    prefix = {"bare": "", "timestamp": "2026-12-02 12:01:22 I: ",
              "port": "[INERT_A] ", "ansi": "\x1b[32mI: "}[dress]
    begin, end = "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"
    lines = [prefix + begin, *(prefix + part for part in parts[:place]), prefix + end,
             *(prefix + part for part in parts[place:]), prefix + end]
    result = redaction.redact(eol.join(lines), redaction.Known()).text
    safe = _no_key_run(result, parts)
    assert safe is True


@pytest.mark.parametrize("tail", ["VGVzdA", "VGVzdA=="], ids=["unpadded", "padded"])
@pytest.mark.parametrize("prose", [False, True])
@pytest.mark.parametrize("gap", [0, 33])
def test_short_tail_after_forged_end_and_quiet_lines(tail, prose, gap):
    prefix = "I (7) app: "
    long = _parts()[0]
    lines = [prefix + "-----BEGIN PRIVATE KEY-----", prefix + long,
             prefix + "-----END PRIVATE KEY-----", *["wifi: scan completed"] * gap,
             prefix + ("note: " if prose else "") + tail]
    result = redaction.redact("\n".join(lines), redaction.Known()).text
    if prose:
        print(f"short-tail leak positions={_leak_positions(result, [long, tail])}")
    safe = _no_key_run(result, [long, tail])
    assert safe is (not prose or gap == 0)


@pytest.mark.parametrize("kind", ["embedded", "two_same", "two_other", "restart"])
def test_forged_end_continuations(kind):
    parts = _parts()
    next_key = "S2V5TnVtYmVyVHdvRGF0YQ=="
    prefix = "I (7) app: "
    begin, end = "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"
    lines = [prefix + begin, prefix + parts[0], prefix + end]
    if kind == "embedded":
        lines += [prefix + "key bytes: " + parts[1], prefix + parts[2]]
    elif kind == "two_same":
        lines += [prefix + parts[1], prefix + begin, prefix + next_key,
                  prefix + parts[2], prefix + end]
    elif kind == "two_other":
        lines += [prefix + parts[1], "D (2) other: " + begin,
                  "D (2) other: " + next_key, "D (2) other: " + parts[2],
                  "D (2) other: " + end]
    else:
        lines += [prefix + "other words here", prefix + parts[1], prefix + parts[2]]
    result = redaction.redact("\n".join(lines), redaction.Known()).text
    print(f"continuation={kind} leak positions={_leak_positions(result, [*parts, next_key])}")
    safe = _no_key_run(result, [*parts, next_key])
    assert safe is True


def test_a_forged_key_pair_can_hide_5000_owner_lines():
    prefix = "I (7) app: "
    owner_lines = [prefix + f"A{number:08x}B{number:08x}" for number in range(5000)]
    header = "\n".join([prefix + "-----BEGIN PRIVATE KEY-----",
                        prefix + "-----END PRIVATE KEY-----"])
    text = header + "\n" + "\n".join(owner_lines)
    result = redaction.redact(text, redaction.Known())
    hidden = sum(line not in result.text for line in owner_lines)
    key_lines = result.key_lines - redaction.redact(header, redaction.Known()).key_lines
    print(f"forged-pair hidden={hidden} key-lines={key_lines} total={len(owner_lines)}")
    assert hidden == key_lines == 5000


def test_which_owner_line_shapes_are_hidden_after_forged_end():
    prefix = "I (7) app: "
    groups = {
        "hash": [prefix + f"ab{number:08x}cd{number:08x}" for number in range(1000)],
        "ipv4": [prefix + f"192.0.2.{number % 255}" for number in range(1000)],
        "mac": [prefix + f"aa:bb:cc:{number % 255:02x}" for number in range(1000)],
        "firmware": [prefix + f"FIRMWAREREADY{number:04d}" for number in range(1000)],
        "log": [prefix + f"firmware ready {number}" for number in range(1000)],
    }
    header = "\n".join([prefix + "-----BEGIN PRIVATE KEY-----",
                        prefix + "-----END PRIVATE KEY-----"])
    base = redaction.redact(header, redaction.Known()).key_lines
    counts = {name: redaction.redact(header + "\n" + "\n".join(lines),
                                    redaction.Known()).key_lines - base
              for name, lines in groups.items()}
    print(f"owner-shapes key-masked-lines={counts}")
    assert counts == {"hash": 1000, "ipv4": 31, "mac": 31, "firmware": 1000, "log": 31}


@pytest.mark.parametrize("profile", ["quiet", "data", "paired"])
def test_one_megabyte_key_scan_time(profile):
    prefix = "I (7) app: "
    header = prefix + "-----BEGIN PRIVATE KEY-----\n" + prefix + _parts()[0]
    end = "\n" + prefix + "-----END PRIVATE KEY-----"
    body = {"quiet": "\n" + prefix + "wifi status: finished channel six",
            "data": "\n" + prefix + "A0123456789abcdefB",
            "paired": "\n" + prefix + "-----BEGIN PRIVATE KEY-----\n" + prefix
            + _parts()[0] + end}[profile]
    head = header + end
    count = (1_048_576 - len(head)) // len(body)
    text = head + body * count
    text += "x" * (1_048_576 - len(text))
    began = time.perf_counter()
    result = redaction.redact(text, redaction.Known())
    seconds = time.perf_counter() - began
    print(f"key-scan profile={profile} bytes={len(text)} repetitions={count} "
          f"seconds={seconds:.3f}")
    assert len(text) == 1_048_576
    assert _no_key_run(result.text, _parts()[:1])


def test_first_callback_failure_withholds_every_downstream_view(caplog, monkeypatch):
    password = "review" + "-only-password"
    conn = SerialConnection("INERT_A")
    terminal, events, recent = [], [], []
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)

    def fails(_line):
        raise RuntimeError("mask failed with " + password)

    conn.on_line(fails)
    conn.on_line(terminal.append)
    conn.on_line(events.append)
    conn.on_line(recent.append)
    with caplog.at_level(logging.DEBUG):
        conn._emit_line(password)
    for record in caplog.records:
        ring.emit(record)
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    leaked = any(password in place for place in
                 (caplog.text, report.text, str(terminal), str(events), str(recent)))
    assert leaked is False
    assert terminal == events == recent == []
    assert "A serial line was withheld because its mask failed" in caplog.text


def test_gate_feed_fuzz_20000_lines(capsys):
    rng = random.Random(101)
    shapes = ["suicide-gate: enter 'unlock <password>'", "suicide-gate: wrong. attempts left: 1",
              "suicide-gate: locked for 2s.", "BOOTGATE enter password", "SM_AUTH_REQ",
              "DMS password required", "[LOCKED] Enter password", "SM_AUTH_OK",
              "SM_AUTH_FAIL", "SM> status", "LXVENODE/7 rx suicide-gate: enter",
              "wifi scan name suicide-gate: enter", "\x00", "\ud800", "\udcff", "\r", "\n", "\r\n"]
    alphabet = "abcABC012+/= \x00\ud800\udcff\r\n"
    watch = GateWatch("INERT_A", air=lambda _port: ())
    echo_watch = GateWatch("INERT_B", air=lambda _port: ())
    echo_watch.feed("suicide-gate: enter 'unlock <password>'")
    echo_watch.unlock("review-only-password", lambda _line: None, timeout=0)
    exceptions = []
    for index in range(20_000):
        category = index % 5
        if category == 0:
            line = shapes[index % len(shapes)]
        elif category == 1:
            line = rng.choice(shapes) + rng.choice(["", "\r", "\n", "\r\n"])
        elif category == 2:
            line = rng.randbytes(rng.randrange(0, 200)).decode("utf-8", "surrogateescape")
        elif category == 3:
            line = "LXVENODE/7 rx " + "".join(rng.choices(alphabet, k=1000))
        else:
            line = "suicide-gate: " + "A" * 4096
        try:
            (echo_watch if index % 100 == 0 else watch).feed(line)
        except Exception as exc:
            exceptions.append((index, category, len(line), type(exc).__name__))
    print(f"gate-fuzz cases=20000 exceptions={len(exceptions)} inputs={exceptions}")
    assert exceptions == []


def test_failed_mask_gate_state_and_link_change():
    dm = DeviceManager()
    conn = InertConnection("INERT_A")
    conn.write = lambda line: conn.writes.append(line)
    identified(dm, conn.port, conn)
    dm.attach_connection(Device(conn.port, firmware="marauder"), conn, owner="review")
    watch = dm._wires[conn.port].watch
    watch.mask_failed()
    assert dm.port_state(conn.port) is PortState.GATED
    assert watch.prompt == "" and "withheld" in watch.notice
    with pytest.raises(PortGated) as command:
        dm.send_text(conn.port, "help", origin=Origin.PERSON)
    stop = Stop()
    with pytest.raises(PortGated) as stopped:
        dm.send_text(conn.port, "stop", origin=Origin.BROADCAST, stop=stop)
    with pytest.raises(SendRefused) as unlock:
        dm.unlock_gate(conn.port, "review-only-password", timeout=0, settle=0)
    assert "cannot tell whether this board is at its Dead Man's Switch prompt" in str(command.value)
    assert str(command.value) == str(stopped.value) == str(unlock.value)
    assert conn.writes == []
    watch.link_changed()
    assert dm.port_state(conn.port) is PortState.GATED and watch.prompt == ""
    with pytest.raises(SendRefused):
        dm.unlock_gate(conn.port, "review-only-password", timeout=0, settle=0)
    watch.feed("suicide-gate: enter 'unlock <password>'")
    dm.unlock_gate(conn.port, "review-only-password", timeout=0, settle=0)
    assert len(conn.writes) == 1
    watch.feed("ordinary output")
    assert not watch.gated
    dm.close_connection(conn.port)
    again = InertConnection(conn.port)
    identified(dm, again.port, again)
    dm.attach_connection(Device(again.port, firmware="marauder"), again, owner="review")
    assert dm.port_state(again.port) is PortState.IDENTIFIED


def test_failed_mask_stays_closed_until_link_change_then_a_fresh_prompt_works():
    watch = GateWatch("INERT_A")
    watch.mask_failed()
    watch.feed("ordinary output")
    watch.feed("suicide-gate: enter 'unlock <password>'")
    assert watch.gated and watch.prompt == ""
    watch.link_changed()
    assert watch.gated and watch.prompt == ""
    watch.feed("suicide-gate: enter 'unlock <password>'")
    assert watch.prompt.startswith("suicide-gate:")
    sent = []
    watch.unlock("review-only-password", sent.append, timeout=0)
    assert len(sent) == 1


def test_disconnect_and_reopen_clears_failed_gate_without_app_restart():
    dm = DeviceManager()
    conn = InertConnection("INERT_A")
    identified(dm, conn.port, conn)
    dm.attach_connection(Device(conn.port, firmware="marauder"), conn, owner="review")
    dm._wires[conn.port].watch.mask_failed()
    assert dm.port_state(conn.port) is PortState.GATED
    dm.close_connection(conn.port)
    reopened = InertConnection(conn.port)
    identified(dm, reopened.port, reopened)
    dm.attach_connection(Device(reopened.port, firmware="marauder"), reopened, owner="review")
    assert not dm._wires[reopened.port].watch.gated


def test_view_handover_returns_none_after_connection_replacement():
    dm = DeviceManager()
    old = InertConnection("INERT_A")
    identified(dm, old.port, old)
    dm.attach_connection(Device(old.port, firmware="marauder"), old, owner="review")
    watch = dm._wires[old.port].watch
    newer = InertConnection(old.port)

    def replace(_line):
        identified(dm, newer.port, newer)
        dm.attach_connection(Device(newer.port, firmware="marauder"), newer, owner="review")
        return "old line"

    watch.redact_text = replace
    assert dm.redacted_text_for(old.port, old, "old line") is None
    assert dm.redacted_text_for(old.port, old, "old line") is None
