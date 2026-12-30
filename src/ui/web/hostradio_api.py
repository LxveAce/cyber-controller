"""Drive Sources controls for this computer's radios."""

import re
from pathlib import Path

from flask import request

from src.config import settings
from src.core import safety, tool_process
from src.core.hostradio.ble_host import _MAX_RESTARTS
from src.core.hostradio.service import radio_control
from src.core.hostradio.service_status import RadioSession
from src.ui.web import gate_api
from src.ui.web.field_wiring import admitted_on_arrival, not_admitted


def _status(service):
    if service is None:
        return {"available": False, "reason": "Service not available."}
    return {"available": True, **service.status()}


def _wifi_status(wifi):
    status = _status(wifi)
    service = status.get("service")
    if service:
        version = service["version"]
        if service["mode"] == "helper":
            summary = f"Local radio service {version} handles Wi-Fi sweeps. Desktop checks adapters."
        else:
            reported = f" Reported version {version}." if version else ""
            summary = f"{service['reason']}{reported} Desktop checks adapters and runs Wi-Fi sweeps."
        status["fallback"] = " ".join(filter(None, (status.get("fallback"), summary)))
    return status


def _bluetooth_status(service):
    status = _status(service)
    retries = status.get("restarts")
    attempted = status.get("running") or retries or (status["available"] and status.get("reason"))
    status.update(retry_limit=_MAX_RESTARTS,
                  attempts=retries + 1 if attempted and retries is not None else None,
                  exhausted=bool(not status.get("running") and retries == _MAX_RESTARTS
                                 and status.get("reason")))
    return status


def _scan_status(service):
    scan = _status(service)
    if scan.get("listeners"):
        scan["released"] = [row for row in scan["listeners"] if row.get("check")]
        scan["listeners"] = [row for row in scan["listeners"] if not row.get("check")]
    return scan


def _invalid(message):
    return {"error": "invalid", "message": message}, 400


def _result(answer):
    return answer, 200 if answer.get("ok", True) else 409


def _is_tshark(path):
    program = Path(path)
    if (len(path) > 4096 or not path.isprintable() or not program.is_absolute()
            or path.startswith("//") or program.drive.startswith("\\\\")
            or program.name.lower() not in ("tshark", "tshark.exe")
            or not program.is_file()):
        return False
    probe = tool_process.capture(
        tool_process.Command([path, "--version"], tool_process.Touch.COMPUTER), whole=3)
    return (probe.code == 0 and probe.seen_gone
            and re.search(r"^TShark (?:\(Wireshark\) )?\d+\.", probe.stdout, re.I) is not None)


def register(app, ctx):
    app.extensions["hostradio_session"] = RadioSession(ctx)
    unavailable = {"error": "unavailable", "message": "Service not available."}, 503
    closing = {"error": "closing", "message": "Cyber Controller is closing."}, 503
    capability_check = {}

    @app.route("/api/hostradio/state")
    @ctx.requires_auth
    def hostradio_state():
        wifi = ctx.service("hostradio")
        ble = ctx.service("host_ble")
        deep = ctx.service("deepscan")
        local = ctx.local_only and gate_api.made_here(ctx.behind_proxy)
        state = dict(local=local, wifi=_wifi_status(wifi), ble=_bluetooth_status(ble), deepscan=_scan_status(deep),
                     available=any(s is not None for s in (wifi, ble, deep)))
        scan = state["deepscan"]
        uncertain = "Adapter restoration uncertain"
        unresolved = {
            row["interface"] for group in ("listeners", "released", "completed") for row in scan.get(group, ())
            if row.get("restoration_uncertain") or row.get("error") == uncertain
            or (row.get("check") or {}).get("verified") is False
        }
        state["health"] = {
            "restoration_uncertain": (bool(scan.get("restoration_uncertain") or unresolved)
                                      or uncertain in (scan.get("error"), scan.get("reason"))),
        }
        if request.args.get("brief") != "1":
            check = capability_check
            adapters = wifi.adapters() if wifi else []
            checked, capabilities = check.get("inventory", (None, []))
            known = checked == adapters
            if checked is not None and not known:
                check.pop("inventory", None)
            reserved = {row["interface"] for row in scan.get("listeners", ())}
            reasons = {name: "Deep scan has not released this adapter." for name in reserved}
            reasons.update(dict.fromkeys(unresolved, uncertain))
            state.update(adapters=adapters, tshark_configured=check.get("configured"),
                         capabilities=[dict(row, available=False, reason=reasons[row["interface"]])
                                       if row["interface"] in reasons else row
                                       for row in capabilities] if known else [],
                         capabilities_reason="" if known else "not looked yet")
        return state

    @app.route("/api/hostradio/refresh", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def hostradio_refresh():
        nonlocal capability_check
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Radio adapters are checked")
        if request.content_length:
            gate_api.sent()
        wifi = ctx.service("hostradio")
        if wifi is None:
            return unavailable
        with ctx.starting() as ready:
            if not ready:
                return closing
            # A later refresh or path change supersedes any check still in progress.
            check = capability_check = {}
            adapters = wifi.adapters(refresh=True)
            prefs = ctx.load_settings().get("hostradio", {})
            check["configured"] = isinstance(prefs, dict) and bool(prefs.get("tshark_path"))
            deep = ctx.service("deepscan")
            if deep is not None:
                check["inventory"] = (adapters, deep.capabilities())
        return {"ok": True, "count": len(adapters)}

    admitted_on_arrival(app, "hostradio_sweep", "stopped", lambda: ctx.admit())

    @app.route("/api/hostradio/sweep", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def hostradio_sweep(*, stopped=not_admitted):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "A Wi-Fi sweep is started")
        adapter = gate_api.sent("adapter").get("adapter")
        if not adapter or not adapter.strip():
            return _invalid("Choose a Wi-Fi adapter.")
        wifi = ctx.service("hostradio")
        if wifi is None:
            return unavailable
        with ctx.starting() as ready:
            if not ready:
                return closing
            deep = ctx.service("deepscan")
            scan = deep.status() if deep else {}
            if (any(row["interface"] == adapter for row in scan.get("listeners", ()))
                    or any(row["interface"] == adapter and row.get("restoration_uncertain")
                           for row in scan.get("completed", ()))):
                return {"error": "busy", "message": "Deep scan is using this adapter."}, 409
            answer = wifi.sweep_now(adapter, stopped=stopped)
        return _result({k: v for k, v in answer.items() if k != "observations"})

    admitted_on_arrival(app, "hostradio_ble", "stopped", lambda: ctx.admit())

    @app.route("/api/hostradio/ble", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def hostradio_ble(*, stopped=not_admitted):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Host Bluetooth is controlled")
        action = gate_api.sent("action").get("action")
        if action not in ("on", "off"):
            return _invalid("Choose on or off for host Bluetooth.")
        if action == "on" and (refused := gate_api.refusal()):
            return refused
        ble = ctx.service("host_ble")
        if ble is None:
            return unavailable
        if action == "off":
            return _result(ble.stop())
        with ctx.starting() as ready:
            return _result(ble.start(stopped=stopped)) if ready else closing

    admitted_on_arrival(app, "hostradio_deepscan", "stopped", lambda: ctx.admit())

    @app.route("/api/hostradio/deepscan", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def hostradio_deepscan(*, stopped=not_admitted):
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Deep scan is controlled")
        data = gate_api.sent("action", "plan", "adapter")
        if data.get("action") != "stop" and (refused := gate_api.refusal()):
            return refused
        deep = ctx.service("deepscan")
        if deep is None:
            return unavailable
        if data.get("action") == "stop":
            with radio_control:
                return _result(deep.stop())
        plan = data.get("plan", "balanced")
        name = data.get("adapter", "auto")
        if data.get("action") != "start" or plan not in ("balanced", "flock") or not name:
            return _invalid("Choose start with a plan and adapter, or stop.")
        wifi = ctx.service("hostradio")
        if wifi is None:
            return unavailable
        with ctx.starting() as ready, radio_control:
            if not ready:
                return closing
            # Another start can hold the radios for seconds. The scan asks again at each
            # listener, but only after its tools looked at the adapters.
            if stopped():
                return _result({"ok": False, "reason": safety.STOPPED_FIRST.format("deep scan")})
            adapters = wifi.adapters()
            status = wifi.status()
            busy = set(status.get("selected", ())) | set(status.get("owners", ()))
            if name != "auto" and not any(a["interface"] == name for a in adapters):
                return _invalid("Choose an adapter from this computer.")
            if name in busy or (name == "auto" and busy and not any(
                    a.get("external") and a["interface"] not in busy for a in adapters)):
                return {"error": "busy", "message": "Wi-Fi is using this adapter."}, 409
            # The allocator needs built-in radios to check remaining band coverage.
            candidates = [
                a for a in adapters
                if a.get("external") is False
                or (a["interface"] not in busy and name in ("auto", a["interface"]))
            ]
            return _result(deep.start(plan, candidates, stopped=stopped))

    @app.route("/api/hostradio/programs", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @gate_api.refusals
    def hostradio_programs():
        nonlocal capability_check
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "The TShark path is set")
        path = gate_api.sent("path").get("path")
        if path is None:
            return _invalid("Send a TShark path or an empty string to clear it.")
        path = path.strip()
        if path and not _is_tshark(path):
            return _invalid("Choose a local tshark or tshark.exe file that answers as TShark.")
        ctx.patch_settings({"hostradio": {"tshark_path": path}})
        capability_check = {"configured": bool(path)}
        ctx.audit("hostradio_tshark_path", configured=bool(path))
        answer = {"ok": True, "tshark_configured": bool(path)}
        if not settings.last_change_written():
            answer.update(run_only=True, message="This change lasts until the app closes.")
        return answer
