"""Identify a Cheap Yellow Display panel for the Flash tab. The 2.8-inch ILI9341,
dual-USB ST7789 and 3.5-inch ST7796 share the ESP32 chip, so esptool cannot distinguish
them. A wrong variant can leave the screen blank or mirrored.

Flashing ``src/config/probes/cyd_probe.bin`` lets the board report the Marauder variant
from the controller ID, touch type and LDR over SPI/I2C. A real panel answers status
register 0x09 consistently and has a mid-range LDR reading. Floating MISO reads 0x00 or
0xFF and floating GPIO34 reads at the rail, so a bare ESP32 reports CYD=no.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Optional

from src.core import tool_process
from src.core.flash_core import esptool_argv
from src.core.resources import resource_path
from src.core.tool_process import Command, WriteMark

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
    is_cyd: bool = False
    confidence: str = "none"     # high / medium / low / none
    ambiguous: bool = False      # ST7789 can be a fallback when the panel ID is unknown
    controller: str = "none"     # ILI9341 / ST7796 / ST7789 / none
    touch: str = ""              # resistive / capacitive
    variant: str = ""            # marauder variant key ("" when not a CYD)
    label: str = ""
    ldr: int = -1
    responded: bool = False      # True only when a parseable probe report block was actually seen
    raw: str = ""                # the parsed probe block, for the log / bug reports

    @property
    def summary(self) -> str:
        # A missing report can mean the probe isn't running or we missed the reset window during
        # USB re-enumeration. It can't establish that the board is a bare ESP32.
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
    blocks = [b.split("=====END=====", 1)[0] for b in raw.split("=====CYD_PROBE=====")[1:]
              if "=====END=====" in b]
    blocks = [b for b in blocks if re.search(r"\bCYD=(?:yes|no)\b", b)]
    responded = bool(blocks)
    block = blocks[-1] if blocks else ""
    is_cyd = _grab(block, r"CYD=(\w+)") == "yes"
    conf = _grab(block, r"CONF=(\w+)", "none")
    ctrl = _grab(block, r"CONTROLLER=(\S+)", "none")
    touch = _grab(block, r"TOUCH=(\S+)")
    variant = _grab(block, r"VARIANT=(\S+)")
    if variant == "none":
        variant = ""
    ldr_vals = re.findall(r"LDR=(-?\d+)", block)
    ldr = int(ldr_vals[-1]) if ldr_vals else -1

    # Probe confidence uses liveness and the LDR alone (tools/cyd_probe/src/main.cpp). A failed
    # controller ID read can put a 2.8" ILI9341 in the ST7789 fallback even at high confidence.
    # Check register 04 before trusting the variant.
    ambiguous = False
    if is_cyd and ctrl == "ST7789":
        r04 = int(_grab(block, r"04=0x([0-9A-Fa-f]+)", "0"), 16)
        r04hi = (r04 >> 24) & 0xFF or (r04 >> 16) & 0xFF  # matches the probe's r04hi derivation
        cap = int(_grab(block, r"cap_i2c=0x([0-9A-Fa-f]+)", "0"), 16)
        # Without a register signature or capacitive touch the probe defaults to 2-USB. That
        # guess can leave an ILI9341 screen blank.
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


def _flash_probe(port: str, mark: WriteMark, baud: int = 460800,
                 timeout: float = 120.0) -> None:
    """Flash the bundled probe image at 0x0. This writes a board and may change its firmware.
    *mark* is the mark of that write, from the work that holds the board."""
    if not PROBE_BIN.is_file():
        raise RuntimeError(f"probe firmware missing: {PROBE_BIN.name}")
    argv = Command(esptool_argv(
        "--chip", "esp32", "--port", port, "--baud", str(baud),
        "--before", "default_reset", "--after", "hard_reset",
        "write_flash", "0x0", str(PROBE_BIN),
    ), mark)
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

    from src.core.serial_handler import open_exclusively

    try:
        tool_process.check_port()
    except tool_process.PortChanged as error:
        # The probe may already have been written before this read.
        raise RuntimeError("Board changed before the panel report") from error
    sp = serial.Serial(baudrate=115200, timeout=0.3)
    sp.port = port
    open_exclusively(sp)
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
    mark: Optional[WriteMark] = None,
    read_secs: float = 6.0,
    read_retries: int = 2,
    progress=None,
) -> CydResult:
    """Flash the probe (unless already present) and return what panel is on ``port``.

    ``progress`` is an optional ``callable(str)`` for UI status lines. With ``flash_probe=True`` this
    OVERWRITES the board's firmware with the probe (callers should warn + re-flash real firmware after);
    ``flash_probe=False`` is the **non-destructive** path — just re-read a board that already has the
    probe, never touching its flash. The probe's write needs *mark*, from the work that holds the
    board; without one it is refused before esptool starts.

    A single read can miss the report (we connected late, the reset pulse raced setup(), the board hadn't
    reprinted yet) — which is indistinguishable from a blank board. So when the first read comes back
    ``responded=False`` we **re-READ up to ``read_retries`` more times (never re-flash)** before giving up,
    so a real CYD isn't misreported as unresponsive on a timing fluke.
    """
    if flash_probe:
        if progress:
            progress("Flashing detection probe…")
        _flash_probe(port, mark)
    if progress:
        progress("Reading panel identity…")
    result = parse_report(_read_report(port, read_secs))
    attempts = max(0, int(read_retries))
    while not result.responded and attempts > 0:
        attempts -= 1
        if progress:
            progress("No report yet — re-reading (no reflash)…")
        result = parse_report(_read_report(port, read_secs))  # read only, never reflash
    if progress:
        progress(result.summary)
    return result
