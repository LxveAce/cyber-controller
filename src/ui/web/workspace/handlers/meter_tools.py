"""Review consented synthetic beacon samples on their recording clock."""

from dataclasses import asdict, dataclass
from statistics import median

from flask import abort, current_app, request, session

from src.core.alerts.finder import MARGINS
from src.core.ble_beacon import parse_ibeacon


@dataclass(frozen=True)
class Recording:
    address: str
    start: int
    left: tuple[int, ...]
    right: tuple[int, ...]
    calibrated: bool = False


# Both changed addresses repeat the same payload. Neither inherits A's calibration.
_RECORDINGS = (
    Recording("A", 1,
              (-94, -91, -88, -85, -82, -79, -75, -71, -65, -59, -53, -48,
               -45, -43, -43, -46, -48, -50, -53, -56, -59, -62, -65, -68,
               -71, -74, -77, -80, -80, -79, -77, -73, -70, -67, -65, -65),
              (-92, -89, -86, -83, -80, -77, -73, -69, -63, -57, -51, -46,
               -43, -41, -41, -44, -46, -48, -51, -54, -57, -60, -63, -66,
               -69, -72, -75, -78, -78, -77, -75, -71, -68, -65, -63, -63),
              calibrated=True),
    Recording("B", 37, (-81, -80, -83, -85), ()),
    Recording("C", 37, (), (-54, -52, -51, -49)),
)
_FRAME = bytes.fromhex("4c00 0215 00000000 0000 4000 8000 000000000001 0007 0003 c5")


def _replay(sample, second, reset_at, scale, volume, muted):
    recording = _RECORDINGS[sample]
    channels = {"Left": recording.left, "Right": recording.right}
    signals = {}
    inputs = []
    for name, readings in channels.items():
        times = []
        for stamp, value in enumerate(readings, recording.start):
            if stamp > second:
                break
            signals.setdefault(stamp, []).append(value)
            times.append(stamp)
        age = second - times[-1] if times else None
        inputs.append(dict(name=name, age=age, rate=sum(second - t < 5 for t in times) / 5,
                           status="Active" if age is not None and age <= 2 else "Idle"))
    failed = second >= 29 and parse_ibeacon(bytes.fromhex("4c00 0215")) is None
    inputs.append(dict(name="Auxiliary", age=None, rate=0, status="Failed" if failed else "Idle",
                       error="Incomplete frame at 29 s" if failed else None))

    smooth = None
    history = []
    for stamp, values in sorted(signals.items()):
        raw = median(values)
        smooth = raw if smooth is None else 0.6 * smooth + 0.4 * raw
        history.append(dict(second=stamp, raw=raw, smooth=round(smooth, 1)))
    age = second - history[-1]["second"] if history else None
    if age is None:
        state = "Waiting"
    elif age <= 2:
        state = "Recent"
    elif age <= 12:
        state = "Stale"
    else:
        state = "Lost"

    recent = state == "Recent"
    trail = [row for row in history if row["second"] >= reset_at]
    window = [row for row in trail if second - row["second"] < 30]
    trend = "Unknown"
    if recent and len(window) >= 4:
        half = len(window) // 2
        values = [row["smooth"] for row in window]
        change = median(values[half:]) - median(values[:half])
        trend = "Rising" if change > 2 else "Falling" if change < -2 else "Steady"

    level = frequency = None
    if recent:
        level = 1 + sum(smooth + scale >= -48 - margin for margin in MARGINS)
        frequency = 220 + 55 * (level - 1)
    beacon = parse_ibeacon(_FRAME) if history else None
    grade = "Unknown"
    distance = None
    if beacon:
        grade = "Decoded" if recording.calibrated else "Ambiguous"
        corroborated = sum(len(values) == 2 for values in signals.values())
        if recording.calibrated and corroborated >= 3:
            grade = "Corroborated"
            if recent:
                distance = round(10 ** ((beacon.tx_power - smooth) / 20), 1)

    return dict(kind="beaconReplay", address=recording.address, second=second, state=state,
                scale=scale, resetAt=reset_at, volume=volume, muted=muted, age=age,
                fields=asdict(beacon) if beacon else None, grade=grade, range_m=distance,
                level=level, frequency=frequency, audible=recent and not muted and volume > 0,
                current=history[-1] if recent else None, trend=trend, recorded=len(history),
                peak=max((row["smooth"] for row in trail), default=None),
                replay=dict(inputs=inputs, history=window))


def _read(call):
    event = request.get_json()
    key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if key != call.document_id or event["revision"] != call.document.revision:
        abort(409, "The document changed. Reopen Evidence.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != snapshot["revision"]:
        abort(409, "Commands changed. Reopen Evidence.")
    data = call.request
    if (data["sample"] not in range(len(_RECORDINGS))
            or not 0 <= data["resetAt"] <= data["second"] <= 70
            or data["scale"] not in range(-20, 21, 5)
            or data["volume"] not in range(0, 101, 10)):
        abort(400, "Choose a test sample, replay time, scale and volume from the list.")
    return _replay(data["sample"], data["second"], data["resetAt"], data["scale"],
                   data["volume"], data["muted"])


def bind(services):
    return {"evidence.readMeter": _read}
