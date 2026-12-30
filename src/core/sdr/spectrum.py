"""One-shot receive sweeps and their saved relative power readings."""

import json
import math
import time
import uuid
from collections.abc import Iterable
from pathlib import Path

from src.core import install
from src.core.field import codec, files
from src.core.field.sdr import Receiver, SpectrumBin, SpectrumResult

from . import calibration, programs, runner
from .owner import ReceiverOwner


_WINDOW = 65536
_MAX_SPAN = 40_000_000
_MAX_STEP = 5_000_000
_RESULT_ID = codec.pattern(r"(?!(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])$)[A-Za-z0-9_-]{1,64}")
_MAX_SAVED_BYTES = 4 * 1024 * 1024


def parse_power_line(text: str, *, start_hz=0, stop_hz=math.inf) -> list[SpectrumBin]:
    """Read the common rtl_power and hackrf_sweep CSV layout."""
    if len(text) > _WINDOW:
        return []
    fields = text.split(",", 1030)
    if not 7 <= len(fields) <= 1030:
        return []
    try:
        low, high, width, samples = map(float, fields[2:6])
    except ValueError:
        return []
    if not (0 < high - low <= _MAX_SPAN and 0 < width <= _MAX_STEP
            and math.isfinite(samples) and samples > 0):
        return []
    bins = []
    for index, cell in enumerate(fields[6:]):
        midpoint = low + (index + 0.5) * width
        if midpoint >= high or midpoint > stop_hz:
            break
        try:
            power = float(cell)
        except ValueError:
            break
        hz = round(midpoint)
        if start_hz <= midpoint and hz > 0 and -200 <= power <= 100:
            bins.append(SpectrumBin(hz, max(1, round(width)), power))
    return bins


def peaks(bins: Iterable[SpectrumBin], n: int = 8) -> list[SpectrumBin]:
    strongest = {}
    for cell in bins:
        previous = strongest.get(cell.freq_hz)
        if previous is None or cell.power_db > previous.power_db:
            strongest[cell.freq_hz] = cell
    ranked = sorted(strongest.values(), key=lambda cell: (-cell.power_db, cell.freq_hz))
    return ranked[:max(0, min(n, 8))]


def _argv(device: Receiver, start: int, stop: int, width: int) -> list[str]:
    if device.kind == "hackrf":
        codec.integer(stop, 1, 6_000_000_000)
        band = f"{start // 1_000_000}:{math.ceil(stop / 1_000_000)}"
        name = "hackrf_sweep"
        args = ["-d", device.serial, "-f", band, "-w", str(width), "-1",
                "-a", "0", "-p", "0", "-l", "16", "-g", "16", "-P", "estimate"]
    else:
        codec.integer(stop, 1, 2_147_483_647)
        ppm = calibration.applied_ppm(device.id)
        selector = device.serial if device.id == f"rtlsdr:{device.serial}" else str(device.index)
        name = "rtl_power"
        args = ["-d", selector, "-f", f"{start}:{stop}:{width}", "-p", str(ppm), "-i", "1", "-1"]
    program = programs.find(name)
    if not program:
        raise ValueError(f"{name} is unavailable.")
    return [program.path, *args]


def run_sweep(owner: ReceiverOwner, receiver_id: str, start_hz: int, stop_hz: int,
              bin_hz: int, seconds: float, *, stopped=None) -> SpectrumResult:
    codec.integer(start_hz, 1)
    codec.integer(stop_hz, start_hz + 1, start_hz + _MAX_SPAN)
    codec.integer(bin_hz, 1, _MAX_STEP)
    seconds = codec.number(seconds, 0.001, 8)
    result_id = uuid.uuid4().hex
    blocks = files.LiveRing(2)
    pending = b""

    def receive(chunk):
        nonlocal pending
        data = pending + chunk
        complete = len(data) // _WINDOW * _WINDOW
        for offset in range(0, complete, _WINDOW):
            blocks.add(data[offset:offset + _WINDOW])
        pending = data[complete:]

    claim = owner.claim(receiver_id, result_id, stopped=stopped, what="spectrum sweep")
    try:
        device = calibration.select_receiver(receiver_id)
        argv = _argv(device, start_hz, stop_hz, bin_hz)
        deadline = time.monotonic() + seconds
        end = runner.run_program(
            argv, on_bytes=receive, on_line=lambda line: None,
            should_cancel=lambda: claim.cancel.is_set() or time.monotonic() >= deadline,
        )
    finally:
        owner.release(claim)

    output = b"".join(blocks.items()) + pending
    incomplete = not end.ok or not end.seen_gone or end.dropped or len(output) > _WINDOW
    offset = max(0, len(output) - _WINDOW)
    if offset and not output.startswith(b"\n", offset - 1):
        newline = output.find(b"\n", offset)
        offset = len(output) if newline == -1 else newline + 1
    rows = []
    at = time.time()
    for line in output[offset:].decode("ascii", errors="replace").splitlines():
        bins = parse_power_line(line, start_hz=start_hz, stop_hz=stop_hz)
        if bins:
            rows.append((at, tuple(bins)))
    strongest = peaks(cell for _, bins in rows for cell in bins)
    reason = ""
    if not rows:
        reason = "No samples. Check USB mode, permissions, the sweep program and receiver power."
    result = SpectrumResult(result_id, receiver_id, start_hz, stop_hz, bin_hz,
                            tuple(rows), tuple(strongest), "failed" if incomplete else "ended", reason)
    save(result)
    return result


def _path(result_id: str) -> Path:
    name = _RESULT_ID(result_id) + ".json"
    return install.sdr_dir() / "spectrum" / name


def save(result: SpectrumResult) -> None:
    data = json.dumps(result.to_json(), allow_nan=False, separators=(",", ":"))
    files.atomic_write(_path(result.id), data.encode("utf-8"))


def load(id: str) -> SpectrumResult | None:
    try:
        path = _path(id)
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            data = stream.read(_MAX_SAVED_BYTES + 1)
        if len(data) > _MAX_SAVED_BYTES:
            return None
        result = SpectrumResult.from_json(json.loads(data))
    except (OSError, ValueError, RecursionError):
        return None
    return result if result.id == id and result.start_hz < result.stop_hz else None


def library() -> tuple[list[dict], int]:
    """Return newest measurements first and count unreadable entries separately."""
    folder = install.sdr_dir() / "spectrum"
    if folder.is_symlink():
        raise OSError("Invalid spectrum directory.")
    summaries = []
    skipped = 0
    for path in folder.glob("*.json"):
        result = load(path.stem)
        if result is None:
            skipped += 1
            continue
        summaries.append({"id": result.id, "receiver_id": result.receiver_id,
                          "time_utc": result.rows[0][0] if result.rows else None,
                          "start_hz": result.start_hz, "stop_hz": result.stop_hz,
                          "bin_hz": result.bin_hz, "state": result.state,
                          "empty_reason": result.empty_reason, "rows": len(result.rows),
                          "peaks": [cell.to_json() for cell in result.peaks]})
    summaries.sort(key=lambda row: (-(row["time_utc"] or 0), row["time_utc"] is None, row["id"]))
    return summaries, skipped


def list_results() -> list[dict]:
    return library()[0]
