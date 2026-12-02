"""Adversarial review probes for the provisional private-key mask."""

from __future__ import annotations

import base64
import logging
import os
import random
import time
from pathlib import Path

import pytest

from src.core import diagnostics, redaction
from src.core.device_manager import DeviceManager, Origin, PortGated, SendRefused, Stop
from src.core.serial_handler import SerialConnection, WithheldLine
from src.models.device import Device
from tests.ports import identified
from tests.test_meshtastic_fidelity import InertConnection

SEED = 113_202_612_02
BEGIN = "-----BEGIN PRIVATE KEY-----"
END = "-----END PRIVATE KEY-----"
DRESSES = ("", "I (7) app: ", "[INERT_A] ", "2026-12-02 12:01:22 I: ",
           "\x1b[32mI: ")


def _leaks(masked: str, data: list[str]) -> list[tuple[int, int, int]]:
    return [(index, offset, masked.index(part[offset:offset + 4]))
            for index, part in enumerate(data) for offset in range(len(part) - 3)
            if part[offset:offset + 4] in masked]


def _check(lines: list[str], data: list[str], *, label: str, eol: str = "\n") -> None:
    result = redaction.redact(eol.join(lines), redaction.Known())
    leaks = _leaks(result.text, data)
    if leaks:
        pytest.fail(f"{label}: lines={len(lines)} lengths={[len(x) for x in data]} "
                    f"first={leaks[0]} count={len(leaks)}", pytrace=False)


def _part(rng: random.Random, size: int, *, pad: bool) -> str:
    part = base64.b64encode(rng.randbytes(size)).decode("ascii")
    return part if pad else part.rstrip("=")


def _reduce(lines: list[str], part: str, eol: str) -> tuple[int, int, int]:
    kept = list(lines)
    at = 0
    while at < len(kept):
        trial = kept[:at] + kept[at + 1:]
        candidate = eol.join(trial)
        if (part in candidate and "BEGIN " in candidate and "END " in candidate
                and _leaks(redaction.redact(candidate, redaction.Known()).text, [part])):
            kept = trial
        else:
            at += 1
    masked = redaction.redact(eol.join(kept), redaction.Known()).text
    return len(kept), len(eol.join(kept)), _leaks(masked, [part])[0][2]


def test_random_keys_dresses_and_interference() -> None:
    rng = random.Random(SEED)
    failures: list[tuple[int, int, tuple[int, ...], int, tuple[int, int, int],
                         tuple[int, int, int]]] = []
    for case in range(3000):
        eol = rng.choice(("\n", "\r", "\r\n"))
        lines: list[str] = []
        parts: list[str] = []
        for _ in range(rng.randint(1, 3)):
            prefix = rng.choice(DRESSES)
            kind = rng.choice(("PRIVATE KEY", "RSA PRIVATE KEY", "OPENSSH PRIVATE KEY",
                               "ENCRYPTED PRIVATE KEY", "PRIVATE KEY BLOCK"))
            fence = rng.choice(("-----", "---- "))
            close = "-----" if fence == "-----" else " ----"
            begin = fence + "BEGIN " + kind + close
            end = fence + "END " + kind + close
            key_parts = [_part(rng, rng.randint(12, 56), pad=rng.choice((True, False)))
                         for _ in range(rng.randint(1, 3))]
            if rng.randrange(3):
                key_parts.append(_part(rng, rng.randint(3, 11),
                                       pad=rng.choice((True, False))))
            parts.extend(key_parts)
            lines.append(prefix + begin)
            if rng.randrange(2) == 0:
                lines.extend((prefix + "Proc-Type: 4,ENCRYPTED",
                              prefix + "DEK-Info: AES-256-CBC,0123456789ABCDEF", ""))
            for index, part in enumerate(key_parts):
                if index and rng.randrange(3) == 0:
                    lines.append(rng.choice((prefix, rng.choice(DRESSES))) + end)
                if rng.randrange(4) == 0:
                    lines.append(rng.choice(("", "wifi: scan finished", "ordinary prose here",
                                             "note: QWxwaGE= words QmV0YQ==")))
                if rng.randrange(5) == 0:
                    lines.append(rng.choice(DRESSES) + begin)
                mode = rng.randrange(5)
                if mode == 0:
                    lines.append(prefix + "note: " + part)
                elif mode == 1:
                    lines.append(prefix + "note: " + part + " wrote it")
                elif mode == 2:
                    lines.append(prefix + "key bytes: " + part + " other words")
                else:
                    lines.append(prefix + part)
            lines.append(prefix + end)
        report = eol.join(lines)
        result = redaction.redact(report, redaction.Known())
        leaks = _leaks(result.text, parts)
        if leaks:
            reduced = _reduce(lines, parts[leaks[0][0]], eol)
            failures.append((case, len(report), tuple(map(len, parts)), len(lines),
                             leaks[0], reduced))
    if failures:
        output = Path(os.environ["P0113_OUT"]) / "reduced-cases.tsv"
        output.write_text("case\tchars\tdata_lengths\tlines\tfirst_leak\t"
                          "reduced_lines\treduced_chars\treduced_output_offset\n" +
                          "".join(f"{case}\t{chars}\t{','.join(map(str, lengths))}\t{lines}\t"
                                  f"{leak}\t{reduced[0]}\t{reduced[1]}\t{reduced[2]}\n"
                                  for case, chars, lengths, lines, leak, reduced in failures),
                          encoding="utf-8")
        smallest = min(failures, key=lambda item: (item[5][1], item[5][0]))
        pytest.fail(f"seed={SEED} tried=3000 failed={len(failures)} "
                    f"smallest={smallest} reductions={output}", pytrace=False)


@pytest.mark.parametrize("case", (
    "split", "fifteen", "sixteen", "lowercase", "label", "trailing", "after_prose",
    "third_key", "second_first_dress", "middle_padding"))
def test_mend_branch_edges(case: str) -> None:
    rng = random.Random(SEED + 1)
    first = _part(rng, 30, pad=True)
    second = _part(rng, 32, pad=True)
    tail = _part(rng, 6, pad=False)
    prefix = "I (7) app: "
    other = "D (2) other: "
    lines = [prefix + BEGIN, prefix + first, prefix + END]
    data = [first]
    if case == "split":
        left, right = second[:8], second[8:]
        lines.append(prefix + "key bytes: " + left + " " + right)
        data.extend((left, right))
    elif case in ("fifteen", "sixteen"):
        token = second[:15 if case == "fifteen" else 16]
        lines.append(prefix + "note: " + token + " after")
        data.append(token)
    elif case == "lowercase":
        token = "abcdefghijklmno"
        lines.append(prefix + "note: " + token + " after")
        data.append(token)
    elif case == "label":
        lines.append(prefix + "label: " + tail)
        data.append(tail)
    elif case == "trailing":
        lines.append(prefix + "key bytes: " + tail + " after trailing prose")
        data.append(tail)
    elif case == "after_prose":
        lines.append(prefix + "ordinary words then " + tail)
        data.append(tail)
    elif case == "third_key":
        third = _part(rng, 29, pad=False)
        lines.extend((other + BEGIN, other + second, other + END,
                      "[INERT_B] " + BEGIN, "[INERT_B] " + third,
                      "[INERT_B] " + tail,
                      "[INERT_B] " + END))
        data.extend((second, third, tail))
    elif case == "second_first_dress":
        lines.extend((other + BEGIN, other + second, other + END,
                      prefix + BEGIN, prefix + second, prefix + tail, prefix + END))
        data.extend((second, tail))
    else:
        token = second[:8] + "=" + second[8:20]
        lines.append(prefix + "key bytes: " + token)
        data.append(token)
    _check(lines, data, label=case)


@pytest.mark.parametrize("eol", ("\n", "\r", "\r\n"), ids=("lf", "cr", "crlf"))
def test_bare_one_line_false_end_cannot_expose_later_data(eol: str) -> None:
    rng = random.Random(SEED + 3)
    first = _part(rng, 32, pad=True)
    later = _part(rng, 6, pad=True)
    lines = [BEGIN + " " + first + " " + END, later]
    _check(lines, [first, later], label="bare_one_line_false_end", eol=eol)


@pytest.mark.parametrize("case", ("mixed_tail", "bare_one_line"))
def test_exported_report_has_no_key_run_after_false_end(case: str) -> None:
    rng = random.Random(SEED + 4)
    first = _part(rng, 30, pad=True)
    tail = _part(rng, 6, pad=True)
    if case == "mixed_tail":
        prefix = "I (7) app: "
        note = "\n".join((prefix + BEGIN, prefix + first, prefix + END,
                          prefix + "label: " + tail))
    else:
        note = BEGIN + " " + first + " " + END + "\n" + tail
    report = diagnostics.build_report(note, facts={}, logs="none", known=redaction.Known())
    leaks = _leaks(report.text, [first, tail])
    if leaks:
        pytest.fail(f"report={case}: lengths={[len(first), len(tail)]} "
                    f"first={leaks[0]} count={len(leaks)}", pytrace=False)


@pytest.mark.parametrize("shape", ("hash", "address", "single", "prose"))
def test_forged_pair_hides_owner_lines_and_report_counts_them(monkeypatch, shape: str) -> None:
    prefix = "I (7) app: "
    owner_lines = {
        "hash": lambda i: prefix + f"A{i:08x}B{i:08x}",
        "address": lambda i: prefix + f"192.0.2.{i % 255}",
        "single": lambda i: prefix + f"FIRMWAREREADY{i:04d}",
        "prose": lambda i: prefix + f"firmware ready {i}",
    }
    lines = [prefix + BEGIN, prefix + END,
             *(owner_lines[shape](i) for i in range(5000))]
    masked = redaction.redact("\n".join(lines), redaction.Known())
    hidden = 5000 if shape in ("hash", "single") else 0
    base_count = redaction.redact("\n".join(lines[:2]), redaction.Known()).key_lines
    measured = masked.key_lines - base_count
    print(f"shape={shape} hidden_by_key={measured} expected={hidden}")
    assert hidden == measured

    forged_notice = ("Possible private-key data was withheld from 999999 lines "
                     "in the log of this run.")
    text = "\n".join([*lines, forged_notice])
    monkeypatch.setitem(diagnostics._LOGS, "this_run", lambda: diagnostics._Log(
        "Log of this run", (), [text]))
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    actual = diagnostics._redacted(text, redaction.Known()).key_lines
    notice = (f"Possible private-key data was withheld from {actual} "
              f"{'line' if actual == 1 else 'lines'} in the log of this run.")
    print(f"shape={shape} report_count={actual} "
          f"forged_notice_visible={forged_notice in report.text}")
    has_notice = notice in report.text
    assert has_notice is True
    assert report.text.index(notice) < report.text.index("## Log of this run")


def test_multiline_log_record_key_stays_hidden_in_report(monkeypatch) -> None:
    rng = random.Random(SEED + 2)
    parts = [_part(rng, 32, pad=True), _part(rng, 5, pad=True)]
    ring = diagnostics.RingLogHandler()
    monkeypatch.setattr(diagnostics, "_RING", ring)
    record = "\n".join((BEGIN, *parts, END))
    ring.emit(logging.LogRecord("cc.board", logging.INFO, __file__, 1, record, None, None))
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    leaks = _leaks(report.text, parts)
    if leaks:
        pytest.fail(f"multiline_log_record: lengths={[len(x) for x in parts]} "
                    f"first={leaks[0]} count={len(leaks)}", pytrace=False)


def test_report_count_after_oversized_record_is_dropped(monkeypatch) -> None:
    prefix = "I (7) app: "
    lines = [prefix + BEGIN, prefix + END,
             *(prefix + f"A{i:08x}B{i:08x}" for i in range(30000))]
    text = "\n".join(lines)
    monkeypatch.setitem(diagnostics._LOGS, "this_run", lambda: diagnostics._Log(
        "Log of this run", (), [text]))
    report = diagnostics.build_report("", facts={}, logs="this_run", known=redaction.Known())
    print(f"oversized_record_lines={len(lines)} report_bytes={report.size} "
          f"record_cut={'oldest record was left out' in report.text}")
    assert "oldest record was left out" in report.text
    assert "Possible private-key data was withheld from 30002 lines" not in report.text


def test_one_megabyte_adversarial_time() -> None:
    prefix = "I (7) app: "
    head = prefix + BEGIN + "\n" + prefix + "TWFkZVVwS2V5RGF0YTAxMjM0" + "\n" + prefix + END
    bodies = ("\n" + prefix + "note: QWxwaGFCZXRhR2FtbWE= after",
              "\n" + prefix + "QWxwaGFCZXRhR2FtbWE=",
              "\n" + prefix + BEGIN + "\n" + prefix + "QWxwaGFCZXRhR2FtbWE=" +
              "\n" + prefix + END)
    timings = []
    for body in bodies:
        count = (1_048_576 - len(head)) // len(body)
        report = head + body * count
        report += "x" * (1_048_576 - len(report))
        start = time.perf_counter()
        redaction.redact(report, redaction.Known())
        timings.append((count, time.perf_counter() - start))
    print(f"bytes=1048576 timings={[(n, round(t, 3)) for n, t in timings]}")
    assert len(timings) == 3


def _manager_with_fake_link() -> tuple[DeviceManager, InertConnection]:
    dm = DeviceManager()
    conn = InertConnection("INERT_A")
    conn.write = lambda line: conn.writes.append(line)
    identified(dm, conn.port, conn)
    dm.attach_connection(Device(conn.port, firmware="marauder"), conn, owner="review")
    return dm, conn


def test_silent_board_after_mask_failure_and_link_change() -> None:
    dm, conn = _manager_with_fake_link()
    watch = dm._wires[conn.port].watch
    watch.mask_failed()
    uncertain = []
    for send in (lambda: dm.send_text(conn.port, "help", origin=Origin.PERSON),
                 lambda: dm.send_text(conn.port, "stop", origin=Origin.BROADCAST, stop=Stop()),
                 lambda: dm.unlock_gate(conn.port, "made-up-password", timeout=0, settle=0)):
        with pytest.raises((PortGated, SendRefused)) as error:
            send()
        uncertain.append(str(error.value))
    assert len(set(uncertain)) == 1
    assert "Disconnect and connect again to start fresh." in uncertain[0]
    assert len(conn.writes) == 0

    watch.link_changed()
    changed = []
    for send in (lambda: dm.send_text(conn.port, "help", origin=Origin.PERSON),
                 lambda: dm.unlock_gate(conn.port, "made-up-password", timeout=0, settle=0)):
        with pytest.raises((PortGated, SendRefused)) as error:
            send()
        changed.append(str(error.value))
    assert len(set(changed)) == 1
    assert "Wait for the board's next output." in changed[0]
    assert len(conn.writes) == 0
    assert watch.awaiting_link_prompt is True

    watch.feed("suicide-gate: enter 'unlock <password>'")
    dm.unlock_gate(conn.port, "made-up-password", timeout=0, settle=0)
    assert len(conn.writes) == 1


def test_full_disconnect_reconnect_clears_silent_changed_link() -> None:
    dm, old = _manager_with_fake_link()
    old_watch = dm._wires[old.port].watch
    old_watch.mask_failed()
    old_watch.link_changed()
    dm.close_connection(old.port, owner="review")

    new = InertConnection(old.port)
    new.write = lambda line: new.writes.append(line)
    identified(dm, new.port, new)
    dm.attach_connection(Device(new.port, firmware="marauder"), new, owner="review")
    dm.send_text(new.port, "help", origin=Origin.PERSON)
    assert len(new.writes) == 1
    assert len(old.writes) == 0


def test_terminal_only_notice_and_forged_identical_line() -> None:
    conn = SerialConnection("INERT_A")
    terminals: list[list[str | WithheldLine]] = [[], []]
    other: list[str] = []
    fail = True

    def first(line: str) -> str:
        if fail:
            raise RuntimeError("made-up-password")
        return line

    conn.on_line(first)
    conn.on_terminal_line(terminals[0].append)
    conn.on_line(other.append)
    conn.on_terminal_line(terminals[1].append)
    conn._emit_line("made-up-password")
    expected = "A line from INERT_A was withheld because it could not be masked."
    assert all(len(lines) == 1 and isinstance(lines[0], WithheldLine)
               and lines[0].message == expected for lines in terminals)
    assert other == []

    fail = False
    conn._emit_line(expected)
    assert all(len(lines) == 2 and isinstance(lines[1], str)
               and lines[1] == expected for lines in terminals)
    assert other == [expected]
