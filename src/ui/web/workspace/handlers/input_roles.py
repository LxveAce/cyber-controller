"""Review cached input roles and replay synthetic surveys without acquiring a radio."""

import json
import re
from hashlib import sha256
from math import ceil
from time import monotonic, time

from flask import abort, current_app, session

from src.config import settings
from src.config.settings_schema import rejected_in
from src.core.field import codec
from src.core.field.observation import Observation
from src.core.field.radio_units import band_of, mhz_to_channel
from src.core.field.security import SecurityLabel
from src.core.field.source import SourceRef
from src.core.hostradio import deepscan, service
from src.core.hostradio.service_status import SessionChanged

from .parity_host_inputs import _current
from .parity_listener_status import _OWNERS
from .wire_input_state import _state

_PLANS = ("balanced", "flock")
_RETRY_SECONDS = 30
_KINDS = ("beacon", "response")


def _observation(line):
    kind, stamp, sample, mhz, signal = line.split()
    if (kind not in _KINDS or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", stamp)
            or not re.fullmatch(r"[0-9]{1,5}", sample) or not re.fullmatch(r"[0-9]{4}", mhz)
            or not re.fullmatch(r"-?[0-9]{1,3}", signal)):
        raise ValueError
    sample = codec.integer(int(sample), 1, 65535)
    frequency = int(mhz)
    channel = mhz_to_channel(frequency)
    if channel is None:
        raise ValueError
    # A sample row carries no capability field, so its security is unknown, never open.
    return Observation.wifi(
        address=f"02:00:00:00:{sample >> 8:02X}:{sample & 255:02X}", name=f"Sample {sample}",
        security=SecurityLabel.of(""), channel=channel, frequency_mhz=frequency,
        band=band_of(frequency), rssi=codec.integer(int(signal), -127, 0),
        heard_at=codec.epoch(float(stamp)), received_at=time(),
        source=SourceRef("deepscan", "synthetic"),
    )


def _survey(text):
    lines = [line for line in text.splitlines() if line.strip()]
    if len(text) > 16384 or len(lines) > 128:
        abort(400, "Use up to 128 observations and 16384 characters.")
    records = []
    for line in lines:
        try:
            row = _observation(line)
        except ValueError:
            continue
        if row:
            records.append(row.to_json())
    if lines and not records:
        abort(400, "No valid synthetic observations. Check the five fields in each row.")
    return dict(synthetic=True, records=records, omitted=len(lines) - len(records))


def _samples(text):
    values = text.split()
    if len(values) > 16 or any(not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", v) for v in values):
        abort(400, "Use at most 16 CPU percentages separated by spaces.")
    try:
        return [codec.number(float(value), 0, 100) for value in values]
    except ValueError:
        abort(400, "Use CPU percentages from 0 to 100.")


def _workload(chosen, plan, cap, samples, reasons):
    # Only this detached engine receives the load samples. No reader is started or claimed.
    replay = deepscan.DeepScan(None)
    replay._cap = cap
    split = deepscan._split_steps(chosen, plan) if len(chosen) > 1 else {}
    for row in chosen:
        steps = (split[row["interface"]] if split else deepscan._steps(plan, set(row["bands"])))
        replay._listeners.append(deepscan._Listener(row, steps))

    def coverage():
        return {band_of(mhz) for reader in replay._listeners if not reader.stop.is_set()
                for mhz, _ in reader.steps}

    initial = coverage()
    for tick, cpu in enumerate(samples, 1):
        now = tick * deepscan._SAMPLE_SECONDS
        active = [r for r in replay._listeners if not r.stop.is_set()]
        if not active:
            break
        for reader in active:
            reader.cpu_sample = (now, {})
            replay._reduce_load(reader, cpu, now)
            if cpu > deepscan._CPU_LIMIT:
                break
        for reader in active:
            if reader.stop.is_set():
                # Offline readers never held a claim or a process.
                reader.check = {"verified": reader.claim is None and reader.tree is None}
    work = []
    for reader in replay._listeners:
        name = reader.adapter["interface"]
        if reader.stop.is_set():
            reasons[name] = "Paused in replay. " + reader.relief
        elif not reader.steps:
            reasons[name] = "No work for this band in the selected plan."
        else:
            work.append(dict(interface=name, steps=len(reader.steps),
                             bands=sorted({band_of(mhz) for mhz, _ in reader.steps})))
    return dict(work=work, lost=sorted(initial - coverage()), level=replay._level,
                capacity=replay._cap, samples=samples)


def _roles(state, preference, waits):
    adapters = state["adapters"]
    checks = {item["interface"]: item for item in state["capabilities"]}
    owners = state["wifi"].get("owners", {})
    protected = {service._radio(row) for row in adapters if row.get("connected")
                 or checks.get(row["interface"], {}).get("reason", "").startswith("Connected")}
    reasons = {}
    inventory = []
    seen = set()
    for row in adapters:
        name = row["interface"]
        radio = service._radio(row)
        check = checks.get(name)
        owner = owners.get(name)
        if owner:
            reason = _OWNERS.get(owner, (None, "Another reader"))[1] + " holds this radio."
        elif radio in protected:
            reason = "Protected for the host connection."
        elif radio in seen:
            reason = "Shares a radio with another interface."
        elif row.get("reason") or not row.get("bands") or row.get("type") != "managed":
            reason = "No usable managed bands in the inventory."
        elif not row.get("external"):
            reason = "Built-in adapter stays on ordinary surveys."
        elif not check:
            reason = "No matching adapter check. Review inventory first."
        elif not check["available"]:
            reason = "Last listener check failed. Review reader status."
        elif radio in waits:
            reason = f"Previous join refused. Wait {waits[radio]} s and review again."
        elif preference not in ("auto", name):
            reason = "Kept for ordinary surveys by adapter choice."
        else:
            reason = ""
        reasons[name] = reason
        # One representative per physical radio. A connected or held sibling cannot
        # supply ordinary coverage for another interface on the same radio.
        unavailable = bool(owner or radio in protected or radio in seen or not row.get("bands"))
        inventory.append(dict(row, external=not reason, connected=unavailable))
        seen.add(radio)

    cap = state["deepscan"].get("cap", 0)
    windows = any(row.get("guid") for row in inventory)
    chosen, denied = deepscan._allocate(inventory, preference, cap, set(), windows=windows)
    names = {row["interface"] for row in chosen}
    for name, reason in reasons.items():
        if not reason:
            if name in names:
                reasons[name] = "Spare for the optional plan. Ordinary coverage stays intact."
            elif denied[name] and not denied[name].startswith("Needed"):
                reasons[name] = denied[name]
            elif len(names) >= cap:
                reasons[name] = "Reader limit reached."
            else:
                reasons[name] = "Needed to keep ordinary band coverage."
    return chosen, reasons


def _lock(field, state):
    wifi, scan = state["wifi"], state["deepscan"]
    drive = field.service("drive")
    if state["health"]["restoration_uncertain"]:
        return "Adapter restoration is uncertain."
    if not wifi["available"] or not scan["available"] or drive is None:
        return "Radio or drive service unavailable. Check service status."
    if drive.running() or wifi.get("session_id"):
        return "Drive recording owns the inputs."
    if field.service("deepscan").running() or scan.get("listeners"):
        return "Deep scan holds the listener plan."
    if field.service("hostradio").running():
        return "Host Wi-Fi is in use."
    if wifi["owners"]:
        owner = next(iter(wifi["owners"].values()))
        return _OWNERS.get(owner, (None, "Another reader"))[1] + " holds a radio."
    return ""


def _choice(plan, adapter):
    if plan not in _PLANS or not isinstance(adapter, str) or not re.fullmatch(
            r"[\w. -]{1,128}", adapter):
        abort(400, "Choose a supported plan and adapter.")
    return dict(plan=plan, adapter=adapter)


def bind(services):
    retry_at = {}

    def snapshot(call, *, review=False):
        nonlocal retry_at
        field = services.field
        state = _state("hostradio_state", "/api/hostradio/state")
        view = field.load_settings()
        prefs = view.get("hostradio")
        if not isinstance(prefs, dict):
            abort(409, "Check the saved radio settings.")
        if rejected_in(view, "hostradio.deep_scan_plan", "hostradio.deep_scan_adapter"):
            abort(400, "Choose a supported plan and adapter.")
        saved = _choice(prefs.get("deep_scan_plan"), prefs.get("deep_scan_adapter"))
        plan, adapter = call.request["plan"], call.request["adapter"]
        draft = _choice(saved["plan"] if plan == "saved" else plan,
                        saved["adapter"] if adapter == "saved" else adapter)
        lock = _lock(field, state)
        now = monotonic()
        if review:
            retry_at = {key: until for key, until in retry_at.items() if until > now}
            for row in state["adapters"]:
                if row["interface"] in state["wifi"].get("owners", {}):
                    retry_at.setdefault(service._radio(row), now + _RETRY_SECONDS)
        waits = {key: ceil(until - now) for key, until in retry_at.items() if until > now}
        chosen, reasons = _roles(state, draft["adapter"], waits)
        problem = lock
        if not chosen:
            problem = problem or "No spare matches this choice. Check the adapter inventory."
        cap = state["deepscan"].get("cap", 0)
        material = [saved, draft, state["adapters"], state["capabilities"], sorted(waits),
                    cap, lock]
        digest = sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()
        tuning = dict(requested=prefs.get("temporary_tuning") is True, available=False,
                      reason="Neither the desktop nor the helper offers temporary tuning.")
        report = dict(kind="inputRoles", saved=saved, draft=draft, snapshot=digest,
                      reasons=reasons, lock=lock, problem=problem, tuning=tuning)
        return report, chosen, cap

    def read(call):
        _current(call)
        survey = _survey(call.request["samples"])
        samples = _samples(call.request["load"])
        try:
            helper, _ = current_app.extensions["hostradio_session"].check()
        except SessionChanged as exc:
            abort(409, str(exc))
        with service.radio_control:
            report, chosen, cap = snapshot(call, review=True)
        workload = _workload(chosen, report["draft"]["plan"], cap, samples, report["reasons"])
        return dict(report, helper=helper, survey=survey, **workload)

    def subjects(call):
        _current(call)
        if "file" in session["workspace"][call.document_id][2]:
            abort(403, "Saved documents are read only.")
        draft = _choice(call.request["plan"], call.request["adapter"])
        with service.radio_control:
            report, _, _ = snapshot(call)
            if report["problem"]:
                abort(409, report["problem"])
            if draft != report["draft"] or call.request["snapshot"] != report["snapshot"]:
                abort(409, "Inventory or choices changed. Review input roles again.")
        return ("listener-" + report["snapshot"],)

    def save(call):
        field = services.field
        drive = field.service("drive")
        if drive is None:
            abort(409, "Drive service unavailable.")
        with drive._lock, service.radio_control, settings._WRITE_LOCK:
            if subjects(call) != call.subjects:
                abort(409, "Review input roles again.")
            draft = _choice(call.request["plan"], call.request["adapter"])
            field.patch_settings({"hostradio": {"deep_scan_plan": draft["plan"],
                                                "deep_scan_adapter": draft["adapter"]}})
            return dict(kind="listenerChoices", saved=draft, written=settings.last_change_written())

    read.classify = lambda call: ({"READ"}, set())
    save.classify = lambda call: ({"WRITES"}, set())
    save.subjects = subjects
    save.review = lambda call: (
        f"Save {call.request['plan']} with {call.request['adapter']} for future surveys on "
        "this computer. This replaces the listener choices without enabling or starting a reader.")
    return {"receivers.reviewRoles": read, "receivers.saveRoles": save}
