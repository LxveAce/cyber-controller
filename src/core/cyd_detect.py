"""Detect a Cheap Yellow Display (CYD) board and its exact panel variant.

CYD boards share the plain-ESP32 chip, so esptool/the bootloader cannot tell a 2.8" ILI9341 from a
2.8" 2-USB ST7789 from a 3.5" ST7796 — only code running on the board and reading the display
controller can. This flashes a tiny bundled probe firmware (``src/config/probes/cyd_probe.bin``) that
reads the panel's controller ID + touch type + LDR over SPI/I2C and prints the matching Marauder
variant, then parses that report. The Flash tab's "Detect board" button uses it so users don't have to
guess which CYD they have (guessing wrong is what leaves the screen blank or mirrored/"oriented weird").

The probe verdict distinguishes a real CYD from a bare ESP32: a present display controller answers the
0x09 status register stably (a floating MISO reads 0x00/0xFF), and the LDR divider reads a plausible
mid-range value (a floating GPIO34 reads at the rail). So a display-less ESP32 reports CYD=no.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from src.core import tool_process
from src.core.flash_core import esptool_argv
from src.core.resources import resource_path

PROBE_BIN = resource_path("src", "config", "probes", "cyd_probe.bin")

# Marauder variant key -> human label (controller + size + touch). Keep in sync with the keys in
# src/config/profiles/marauder.json (resolver_params label_map) and the probe's decision tree.
VARIANT_LABELS = {
    "cyd_2432S028": 'CYD 2.8" (ILI9341, resistive)',
    "cyd_2432S028_2usb": 'CYD 2.8" 2-USB (ST7789, resistive)',
    "cyd_2432S024_guition": 'CYD Guition (ST7789, capacitive touch)',
    "cyd_3_5_inch": 'CYD 3.5" (ST7796, 320x480)',
}


@dataclass
class CydResult:
    """Outcome of a CYD detection pass."""

    is_cyd: bool = False
    confidence: str = "none"     # high / medium / low / none
    ambiguous: bool = False      # True when the panel controller was NOT positively identified (the
                                 # ST7789 fallback bucket) so the exact variant is a guess, not a read
    controller: str = "none"     # ILI9341 / ST7796 / ST7789 / none
    touch: str = ""              # resistive / capacitive
    variant: str = ""            # marauder variant key ("" when not a CYD)
    label: str = ""              # human label for variant
    ldr: int = -1
    responded: bool = False      # True only when a parseable probe report block was actually seen
    raw: str = ""                # the parsed probe block, for the log / bug reports

    @property
    def summary(self) -> str:
        # A read that never produced a probe report block is NOT proof of a bare ESP32 — the board
        # may not be running the probe, or the reset/report window was missed (CH340 re-enumeration,
        # an adapter without control lines). Reporting that as a confident "bare ESP32" would defeat
        # the safeguard, so surface it as a distinct "no response" outcome instead of a false negative.
        if not self.responded:
            return (
                "No response from the detection probe — the board emitted no readable report. "
                "Re-flash the probe and retry (this is NOT a confirmed bare ESP32)."
            )
        if not self.is_cyd:
            return "No CYD display detected on this board (looks like a bare ESP32)."
        if self.ambiguous:
            return (
                f"Best guess {self.label or self.variant}  —  confidence: {self.confidence} "
                "(panel controller not positively identified; verify the variant before flashing)."
            )
        return f"Detected {self.label or self.variant}  —  confidence: {self.confidence}"


def _grab(text: str, pattern: str, default: str = "") -> str:
    m = re.search(pattern, text)
    return m.group(1) if m else default


def parse_report(raw: str) -> CydResult:
    """Parse the probe's serial output into a CydResult, using the last complete report block."""
    blocks = [b for b in raw.split("=====CYD_PROBE=====") if "CYD=" in b]
    responded = bool(blocks)  # no CYD= block means the probe never reported — can't judge the panel
    block = blocks[-1] if blocks else raw
    is_cyd = _grab(block, r"CYD=(\w+)") == "yes"
    conf = _grab(block, r"CONF=(\w+)", "none")
    ctrl = _grab(block, r"CONTROLLER=(\S+)", "none")
    touch = _grab(block, r"TOUCH=(\S+)")
    variant = _grab(block, r"VARIANT=(\S+)")
    if variant == "none":
        variant = ""
    ldr_vals = re.findall(r"LDR=(-?\d+)", block)
    ldr = int(ldr_vals[-1]) if ldr_vals else -1

    # The probe sets CONF from liveness+LDR alone, so it can report high/medium confidence even when the
    # panel controller was NOT positively identified: id 0x9341/0x7796 are real read-ID matches, but a
    # "ST7789" controller is only ever the fallback the probe reaches when 0xD3 returned no known id
    # (tools/cyd_probe/src/main.cpp). A 2.8" ILI9341 whose read-ID fails to latch therefore lands here as
    # an ST7789 2-USB/Guition GUESS at CONF=high — exactly the wrong-panel/blank-screen case. Re-derive an
    # honest confidence from the raw '04' register the report already prints so the UI can warn instead of
    # silently pre-selecting a wrong variant.
    ambiguous = False
    if is_cyd and ctrl == "ST7789":
        r04 = int(_grab(block, r"04=0x([0-9A-Fa-f]+)", "0"), 16)
        r04hi = (r04 >> 24) & 0xFF or (r04 >> 16) & 0xFF  # matches the probe's r04hi derivation
        cap = int(_grab(block, r"cap_i2c=0x([0-9A-Fa-f]+)", "0"), 16)
        # The probe's ST7789 branch splits by the '04' register signature (0x85 -> 2-USB, 0x81 -> Guition)
        # or, failing that, by capacitive touch (present -> Guition). With NO register signature AND NO cap
        # touch it just DEFAULTS to 2-USB — and that unsupported default is exactly how a 2.8" ILI9341 with
        # a failed read-ID gets mis-called a 2-USB board (blank screen). Flag only that unsupported guess.
        if r04hi not in (0x85, 0x81) and cap == 0:
            ambiguous = True
            conf = "low"

    return CydResult(
        is_cyd=is_cyd,
        confidence=conf,
        ambiguous=ambiguous,
        controller=ctrl,
        touch=touch,
        variant=variant,
        label=VARIANT_LABELS.get(variant, variant),
        ldr=ldr,
        responded=responded,
        raw=block.strip(),
    )


def _flash_probe(port: str, baud: int = 460800, timeout: float = 120.0) -> None:
    """Flash the bundled probe image at 0x0. This writes a board and may change its firmware."""
    if not PROBE_BIN.is_file():
        raise RuntimeError(f"probe firmware missing: {PROBE_BIN.name}")
    argv = esptool_argv(
        "--chip", "esp32", "--port", port, "--baud", str(baud),
        "--before", "default_reset", "--after", "hard_reset",
        "write_flash", "0x0", str(PROBE_BIN),
    )
    lines = []
    held = False

    def capture(line: str) -> None:
        nonlocal held
        if isinstance(line, tool_process.RunnerNotice):
            held |= line.endswith(tool_process.NOT_SEEN_GONE)
        elif not isinstance(line, tool_process.CommandEcho):
            lines.append(line)

    code = tool_process.run(argv, capture, echo="$ " + " ".join(map(str, argv)),
                            name="esptool", silence=tool_process.ESPTOOL_SILENCE,
                            whole=timeout)
    if code == 0 and not held:
        return
    tail = "\n".join(lines).strip().replace(str(PROBE_BIN), PROBE_BIN.name)[-400:]
    if code is tool_process.NOT_STARTED:
        reason = f"probe flash tool {tool_process.END_WORDS[code]}"
    elif code is tool_process.TIMED_OUT:
        reason = f"probe flash {tool_process.END_WORDS[code]}; what reached the board is not known"
    elif code is tool_process.CANCELLED:
        reason = f"probe flash {tool_process.END_WORDS[code]}; what reached the board is not known"
    elif code is tool_process.OUTPUT_HELD:
        reason = f"probe flash {tool_process.END_WORDS[code]}; what reached the board is not known"
    elif held:
        reason = tool_process.NOT_SEEN_GONE
    else:
        reason = f"probe flash failed (exit {code}); what reached the board is not known"
    if held and reason != tool_process.NOT_SEEN_GONE:
        reason += " " + tool_process.NOT_SEEN_GONE
    raise RuntimeError(f"{reason}: {tail}" if tail else reason)


def _read_report(port: str, secs: float = 6.0) -> str:
    """Reset the board and read its serial output until two report blocks land or the timeout."""
    import serial

    sp = serial.Serial(port, 115200, timeout=0.3)
    try:
        sp.reset_input_buffer()
        try:  # pulse reset so setup() re-runs and reprints even if we connected late
            sp.setDTR(False)
            sp.setRTS(True)
            time.sleep(0.15)
            sp.setRTS(False)
        except Exception:  # noqa: BLE001 — some adapters don't expose the control lines
            pass
        buf = bytearray()
        start = time.time()
        while time.time() - start < secs:
            chunk = sp.read(4096)
            if chunk:
                buf.extend(chunk)
            if buf.count(b"=====END=====") >= 2:
                break
    finally:
        sp.close()
    return buf.decode("utf-8", "replace")


def detect_cyd(
    port: str,
    *,
    flash_probe: bool = True,
    read_secs: float = 6.0,
    read_retries: int = 2,
    progress=None,
) -> CydResult:
    """Flash the probe (unless already present) and return what panel is on ``port``.

    ``progress`` is an optional ``callable(str)`` for UI status lines. With ``flash_probe=True`` this
    OVERWRITES the board's firmware with the probe (callers should warn + re-flash real firmware after);
    ``flash_probe=False`` is the **non-destructive** path — just re-read a board that already has the
    probe, never touching its flash.

    A single read can miss the report (we connected late, the reset pulse raced setup(), the board hadn't
    reprinted yet) — which is indistinguishable from a blank board. So when the first read comes back
    ``responded=False`` we **re-READ up to ``read_retries`` more times (never re-flash)** before giving up,
    so a real CYD isn't misreported as unresponsive on a timing fluke.
    """
    if flash_probe:
        if progress:
            progress("Flashing detection probe…")
        _flash_probe(port)
    if progress:
        progress("Reading panel identity…")
    result = parse_report(_read_report(port, read_secs))
    attempts = max(0, int(read_retries))
    while not result.responded and attempts > 0:
        attempts -= 1
        if progress:
            progress("No report yet — re-reading (no reflash)…")
        result = parse_report(_read_report(port, read_secs))  # READ only — never re-flashes
    if progress:
        progress(result.summary)
    return result
