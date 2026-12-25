"""The probe reports come from a dual-USB ST7789 CYD and a bare ESP32. Parsing the captured
output and checking the bundled image require no serial port, esptool or device.
"""

from __future__ import annotations

import pytest

cyd_detect = pytest.importorskip("src.core.cyd_detect")
from src.core.cyd_detect import PROBE_BIN, parse_report  # noqa: E402


def a_mark():
    """The mark of the probe's write, as the work that holds the board gives it."""
    return cyd_detect.tool_process._write_mark("a write of the test", lambda: True)


@pytest.mark.parametrize("answer, word", [
    (7, "exit 7"),
    (cyd_detect.tool_process.NOT_STARTED, "could not start"),
    (cyd_detect.tool_process.TIMED_OUT, "timed out"),
    (cyd_detect.tool_process.CANCELLED, "cancelled"),
])
def test_flash_probe_uses_owned_runner_and_reports_failure(monkeypatch, answer, word):
    seen = []

    def run(argv, on_line, **options):
        seen.append(options)
        on_line(f"failure in {PROBE_BIN}")
        return answer

    monkeypatch.setattr(cyd_detect.tool_process, "run", run)
    monkeypatch.setattr(cyd_detect, "esptool_argv", lambda *args: ["inert-tool"])
    with pytest.raises(RuntimeError) as error:
        cyd_detect._flash_probe("PORT-OF-A-TEST", a_mark(), timeout=17)
    assert word in str(error.value).lower()
    assert str(PROBE_BIN) not in str(error.value)
    assert seen[0]["whole"] == 17


def test_flash_probe_refuses_a_tree_not_seen_gone(monkeypatch):
    def run(argv, on_line, **options):
        on_line(cyd_detect.tool_process.RunnerNotice(
            f"[note] {cyd_detect.tool_process.NOT_SEEN_GONE}"))
        return 0

    monkeypatch.setattr(cyd_detect.tool_process, "run", run)
    monkeypatch.setattr(cyd_detect, "esptool_argv", lambda *args: ["inert-tool"])
    with pytest.raises(RuntimeError, match="may still hold the port"):
        cyd_detect._flash_probe("PORT-OF-A-TEST", a_mark())


def test_flash_probe_succeeds_only_for_a_gone_tree(monkeypatch):
    seen = []

    def run(argv, on_line, **options):
        seen.append(options)
        on_line("Hash of data verified.")
        return 0

    monkeypatch.setattr(cyd_detect.tool_process, "run", run)
    monkeypatch.setattr(cyd_detect, "esptool_argv", lambda *args: ["inert-tool"])
    assert cyd_detect._flash_probe("PORT-OF-A-TEST", a_mark()) is None
    assert seen[0]["whole"] == 120


def test_flash_probe_keeps_only_the_last_400_error_characters(monkeypatch):
    def run(argv, on_line, **options):
        on_line("x" * 500 + " last failure")
        return 7

    monkeypatch.setattr(cyd_detect.tool_process, "run", run)
    monkeypatch.setattr(cyd_detect, "esptool_argv", lambda *args: ["inert-tool"])
    with pytest.raises(RuntimeError) as error:
        cyd_detect._flash_probe("PORT-OF-A-TEST", a_mark())
    assert str(error.value).endswith(" last failure")
    assert len(str(error.value).split(": ", 1)[1]) == 400


def test_flash_probe_says_when_a_timed_out_tree_may_still_hold_the_port(monkeypatch):
    def run(argv, on_line, **options):
        on_line(cyd_detect.tool_process.RunnerNotice(
            f"[ended] esptool timed out. {cyd_detect.tool_process.NOT_SEEN_GONE}"))
        return cyd_detect.tool_process.TIMED_OUT

    monkeypatch.setattr(cyd_detect.tool_process, "run", run)
    monkeypatch.setattr(cyd_detect, "esptool_argv", lambda *args: ["inert-tool"])
    with pytest.raises(RuntimeError, match="may still hold the port"):
        cyd_detect._flash_probe("PORT-OF-A-TEST", a_mark())


def _block(cyd, conf, ctrl, touch, variant, alive, ldr, r04="0x00000000", cap="0x00"):
    return (
        "\n=====CYD_PROBE=====\n"
        f"CYD={cyd} CONF={conf} CONTROLLER={ctrl} TOUCH={touch}\n"
        f"VARIANT={variant}\n"
        f"D3=0x00000000 04={r04} 09=0x00610000 alive={alive} cap_i2c={cap} LDR={ldr}\n"
        "=====END=====\n"
    )


def test_parse_2usb_st7789_cyd():
    # A real 2-USB board carries the ST7789 register signature (04 high byte 0x85), so it stays a
    # confident, unambiguous identification.
    raw = _block("yes", "high", "ST7789", "resistive", "cyd_2432S028_2usb", 1, 2368, r04="0x85000000") * 2
    r = parse_report(raw)
    assert r.is_cyd
    assert r.confidence == "high"
    assert not r.ambiguous
    assert r.controller == "ST7789"
    assert r.variant == "cyd_2432S028_2usb"
    assert "ST7789" in r.label and "2-USB" in r.label
    assert r.ldr == 2368


def test_unsupported_st7789_guess_is_ambiguous():
    # An ILI9341 can miss the read-ID latch. Without a register signature or capacitive touch,
    # the probe can still report high confidence from liveness and the light sensor. Flag the
    # result as ambiguous because choosing the wrong build can blank the panel.
    raw = _block("yes", "high", "ST7789", "resistive", "cyd_2432S028_2usb", 1, 2100, r04="0x00000000", cap="0x00")
    r = parse_report(raw)
    assert r.is_cyd
    assert r.ambiguous is True
    assert r.confidence == "low", "an unsupported ST7789 guess must not keep the probe's CONF=high"
    assert "verify" in r.summary.lower() or "not positively" in r.summary.lower()


def test_parse_bare_esp32_is_not_a_cyd():
    raw = _block("no", "none", "none", "resistive", "none", 0, 82)
    r = parse_report(raw)
    assert not r.is_cyd
    assert r.responded
    assert r.variant == ""
    assert "No CYD" in r.summary


def test_parse_ili9341_and_st7796():
    r1 = parse_report(_block("yes", "high", "ILI9341", "resistive", "cyd_2432S028", 1, 2100))
    assert r1.variant == "cyd_2432S028" and "ILI9341" in r1.label
    assert r1.confidence == "high" and not r1.ambiguous
    r2 = parse_report(_block("yes", "high", "ST7796", "resistive", "cyd_3_5_inch", 1, 1900))
    assert r2.variant == "cyd_3_5_inch" and "3.5" in r2.label
    assert r2.confidence == "high" and not r2.ambiguous


def test_parse_uses_last_complete_block():
    # A late-connecting reader may capture a partial first block then full ones; take the last full one.
    raw = "garbageCYD=partial\n" + _block("yes", "medium", "ST7789", "capacitive", "cyd_2432S024_guition", 1, 2600)
    r = parse_report(raw)
    assert r.variant == "cyd_2432S024_guition"
    assert r.touch == "capacitive"


def test_parse_empty_is_safe():
    r = parse_report("")
    assert not r.is_cyd and r.variant == "" and r.confidence == "none"


def test_no_report_is_not_reported_as_bare_esp32():
    # A missing report can mean a timeout or a missed reset. Calling it a bare ESP32 could lead
    # to a build that blanks or mirrors the screen. Report no response so the user can retry.
    for raw in ("", "boot noise\r\nrst:0x1 (POWERON)\r\nno probe here\r\n"):
        r = parse_report(raw)
        assert not r.responded, f"expected no-response for {raw!r}"
        assert not r.is_cyd
        assert "No CYD" not in r.summary
        assert "No response" in r.summary


def test_real_report_marks_responded():
    r = parse_report(_block("yes", "high", "ILI9341", "resistive", "cyd_2432S028", 1, 2100))
    assert r.responded and r.is_cyd


def test_probe_binary_is_bundled():
    assert PROBE_BIN.is_file(), f"probe image missing at {PROBE_BIN}"
    image = PROBE_BIN.read_bytes().lower().replace(b"\\", b"/")
    assert len(image) > 100_000
    assert b"/users/" not in image
    assert b"/home/" not in image


def _valid_report():
    # The reader waits for two END markers.
    return _block("yes", "high", "ST7789", "resistive", "cyd_2432S028", 1, 2100) * 2


def test_detect_cyd_rereads_a_missed_report_without_reflashing(monkeypatch):
    # A late reader can miss the first report. Retry the read without writing the probe again.
    reads = ["", _valid_report()]
    flashes = []
    monkeypatch.setattr(cyd_detect, "_flash_probe", lambda port, *a, **k: flashes.append(port))
    monkeypatch.setattr(cyd_detect, "_read_report", lambda port, secs=6.0: reads.pop(0))
    r = cyd_detect.detect_cyd("COM_FAKE", read_retries=2)
    assert r.responded
    assert flashes == ["COM_FAKE"]
    assert reads == []


def test_detect_cyd_gives_up_after_retries_when_truly_silent(monkeypatch):
    calls = {"reads": 0}

    def _silent(port, secs=6.0):
        calls["reads"] += 1
        return ""

    monkeypatch.setattr(cyd_detect, "_flash_probe", lambda *a, **k: None)
    monkeypatch.setattr(cyd_detect, "_read_report", _silent)
    r = cyd_detect.detect_cyd("COM_FAKE", read_retries=2)
    assert not r.responded
    assert calls["reads"] == 3


def test_detect_cyd_flash_probe_false_is_non_destructive(monkeypatch):
    # Read-only retries must leave flash untouched.
    flashed = []
    monkeypatch.setattr(cyd_detect, "_flash_probe", lambda *a, **k: flashed.append(1))
    monkeypatch.setattr(cyd_detect, "_read_report", lambda port, secs=6.0: _valid_report())
    r = cyd_detect.detect_cyd("COM_FAKE", flash_probe=False)
    assert r.responded
    assert flashed == []
