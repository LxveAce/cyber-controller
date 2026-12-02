"""Tests for ``src.core.cyd_detect`` — CYD board/panel detection report parsing.

Covered (no serial, no esptool, no device): ``parse_report`` maps real probe serial output to the
right Marauder variant, and the bundled probe image exists. The report strings below are captured
verbatim from the probe running on real hardware (2-USB ST7789 CYD and a bare ESP32).
"""

from __future__ import annotations

import pytest

cyd_detect = pytest.importorskip("src.core.cyd_detect")
from src.core.cyd_detect import PROBE_BIN, parse_report  # noqa: E402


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
        cyd_detect._flash_probe("PORT-OF-A-TEST", timeout=17)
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
        cyd_detect._flash_probe("PORT-OF-A-TEST")


def test_flash_probe_succeeds_only_for_a_gone_tree(monkeypatch):
    seen = []

    def run(argv, on_line, **options):
        seen.append(options)
        on_line("Hash of data verified.")
        return 0

    monkeypatch.setattr(cyd_detect.tool_process, "run", run)
    monkeypatch.setattr(cyd_detect, "esptool_argv", lambda *args: ["inert-tool"])
    assert cyd_detect._flash_probe("PORT-OF-A-TEST") is None
    assert seen[0]["whole"] == 120


def test_flash_probe_keeps_only_the_last_400_error_characters(monkeypatch):
    def run(argv, on_line, **options):
        on_line("x" * 500 + " last failure")
        return 7

    monkeypatch.setattr(cyd_detect.tool_process, "run", run)
    monkeypatch.setattr(cyd_detect, "esptool_argv", lambda *args: ["inert-tool"])
    with pytest.raises(RuntimeError) as error:
        cyd_detect._flash_probe("PORT-OF-A-TEST")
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
        cyd_detect._flash_probe("PORT-OF-A-TEST")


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
    # The owner's bug: a 2.8" ILI9341 whose 0xD3 read-ID fails to latch falls into the probe's ST7789
    # fallback with NO 04 register signature and NO capacitive touch, so the probe DEFAULTS to 2-USB and
    # (from liveness+LDR alone) still stamps CONF=high. Flashing that 2-USB build blanks the ILI9341 panel.
    # The host must re-derive an honest LOW confidence + ambiguous flag so the UI warns instead of silently
    # pre-selecting the wrong variant.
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
    assert r.responded  # the probe DID answer — this is a confirmed bare-ESP32 verdict
    assert r.variant == ""  # 'none' normalizes to empty so nothing gets pre-selected
    assert "No CYD" in r.summary


def test_parse_ili9341_and_st7796():
    # Positive read-ID matches (0x9341 / 0x7796) stay confident and unambiguous — no downgrade.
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
    # A read that captured NO probe report (timeout, wrong firmware, missed reset window) must not be
    # dressed up as a confident "bare ESP32" verdict — that false negative would let the user flash the
    # wrong CYD build (blank/mirrored screen), defeating the whole safeguard. It must be a distinct
    # "no response" outcome so the caller/UI can say "detection failed, retry" instead.
    for raw in ("", "boot noise\r\nrst:0x1 (POWERON)\r\nno probe here\r\n"):
        r = parse_report(raw)
        assert not r.responded, f"expected no-response for {raw!r}"
        assert not r.is_cyd  # still not a CYD, but...
        assert "No CYD" not in r.summary  # ...must NOT claim a confirmed bare ESP32
        assert "No response" in r.summary


def test_real_report_marks_responded():
    # Sanity: a genuine probe report (CYD or not) flips responded True, so the "no response" branch
    # only fires when there truly was no report.
    r = parse_report(_block("yes", "high", "ILI9341", "resistive", "cyd_2432S028", 1, 2100))
    assert r.responded and r.is_cyd


def test_probe_binary_is_bundled():
    assert PROBE_BIN.is_file(), f"probe image missing at {PROBE_BIN}"
    assert PROBE_BIN.stat().st_size > 100_000  # merged esp32 image, ~340 KB


# ── detect_cyd non-destructive read-retry (detect-audit P1 #5) ────────────────

def _valid_report():
    # Two complete probe blocks — what _read_report collects (it waits for 2 END markers).
    return _block("yes", "high", "ST7789", "resistive", "cyd_2432S028", 1, 2100) * 2


def test_detect_cyd_rereads_a_missed_report_without_reflashing(monkeypatch):
    # The first read misses the report (late connect / reset race) — indistinguishable from a blank
    # board. A non-destructive re-READ recovers it; the board is NOT reflashed a second time.
    reads = ["", _valid_report()]                       # silent, then a real report
    flashes = []
    monkeypatch.setattr(cyd_detect, "_flash_probe", lambda port, *a, **k: flashes.append(port))
    monkeypatch.setattr(cyd_detect, "_read_report", lambda port, secs=6.0: reads.pop(0))
    r = cyd_detect.detect_cyd("COM_FAKE", read_retries=2)
    assert r.responded                                  # recovered — not misreported as blank
    assert flashes == ["COM_FAKE"]                      # flashed ONCE; the retry did NOT reflash
    assert reads == []                                  # used exactly 2 reads (initial + 1 retry)


def test_detect_cyd_gives_up_after_retries_when_truly_silent(monkeypatch):
    calls = {"reads": 0}

    def _silent(port, secs=6.0):
        calls["reads"] += 1
        return ""

    monkeypatch.setattr(cyd_detect, "_flash_probe", lambda *a, **k: None)
    monkeypatch.setattr(cyd_detect, "_read_report", _silent)
    r = cyd_detect.detect_cyd("COM_FAKE", read_retries=2)
    assert not r.responded
    assert calls["reads"] == 3                           # 1 initial + 2 retries, then stop


def test_detect_cyd_flash_probe_false_is_non_destructive(monkeypatch):
    # The UI's "retry read" affordance: flash_probe=False must NEVER touch the board's flash.
    flashed = []
    monkeypatch.setattr(cyd_detect, "_flash_probe", lambda *a, **k: flashed.append(1))
    monkeypatch.setattr(cyd_detect, "_read_report", lambda port, secs=6.0: _valid_report())
    r = cyd_detect.detect_cyd("COM_FAKE", flash_probe=False)
    assert r.responded
    assert flashed == []                                 # read-only — no reflash
