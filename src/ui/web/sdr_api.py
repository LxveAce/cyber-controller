"""Receive-only radio controls, decoder jobs and saved spectrum checks."""

from copy import deepcopy
from functools import partial, wraps
from threading import Lock
from time import time
from uuid import uuid4

from flask import Response, request

from src.config import settings
from src.core import tool_process
from src.core.field import codec
from src.core.sdr import bands, calibration, discovery, programs, spectrum
from src.core.sdr.decoders import DECODERS
from src.core.sdr.owner import Busy, Overtaken

from . import gate_api
from .field_wiring import admitted_on_arrival, not_admitted


def _refusals(view):
    @gate_api.refusals
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except Overtaken as exc:
            return {"error": "stopped", "message": str(exc)}, 409
        except Busy as exc:
            return {"error": "busy", "message": str(exc)}, 409
        except KeyError:
            return {"error": "not_found", "message": "No such job or spectrum check."}, 404
        except ValueError as exc:
            return {"error": "invalid", "message": str(exc)}, 400
        except RuntimeError as exc:
            return {"error": "unavailable", "message": str(exc)}, 503
        except OSError:
            return {"error": "io", "message": "Could not access the program or saved data."}, 503
    return wrapped


def _body(*fields):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or data.keys() - {*fields, "_csrf"}:
        raise ValueError("Send a JSON object with the requested fields.")
    return data


def _bounds():
    try:
        cursor = codec.integer(int(request.args.get("cursor", "0")))
        limit = codec.integer(int(request.args.get("limit", "500")), 1)
    except ValueError:
        raise ValueError("Use a nonnegative cursor and a positive limit.") from None
    return cursor, min(limit, 500)


def _page(rows):
    cursor, limit = _bounds()
    batch = rows[cursor:cursor + limit]
    return codec.Page(batch, cursor + len(batch), 0).to_json()


class _Operations:
    def __init__(self, ctx, reports):
        self.ctx = ctx
        self.reports = reports
        self.lock = Lock()
        self.running = {}
        self.receivers = ()
        self._listed_at = None
        self._has_serial = ()
        self.checks = {}

    def owner(self):
        owner = self.ctx.service("receiver_owner")
        if owner is None:
            raise RuntimeError("Receiver access is unavailable.")
        return owner

    def claim(self, receiver_id, job_id, *, kind="spectrum", stopped=None, what="receiver"):
        with self.ctx.starting() as ready:
            if not ready:
                raise RuntimeError("The app is closing.")
            claim = self.owner().claim(receiver_id, job_id, stopped=stopped, what=what)
            with self.lock:
                self.running[job_id] = (kind, claim)
            return claim

    def release(self, claim, *, owner=None):
        (owner or self.owner()).release(claim)
        with self.lock:
            self.running.pop(claim.job_id)

    def diagnostic(self, receiver_id, kind, *, stopped=None):
        what = "receiver check" if kind == "check" else "clock measurement"
        claim = self.claim(receiver_id, uuid4().hex, kind=kind, stopped=stopped, what=what)
        check = "health" if kind == "check" else "clock"
        revision = self.reports.begin(claim, check)
        release = partial(self.release, owner=self.owner())
        report = None
        try:
            with tool_process.for_work(claim.cancel):
                if check == "health":
                    report = discovery.check(calibration.select_receiver(receiver_id))
                    with self.lock:
                        self.checks[receiver_id] = report
                else:
                    report = calibration.measure(receiver_id, should_cancel=claim.cancel.is_set)
        finally:
            outcome = self.reports.finish(claim, release, revision, check, report)
        if outcome == "discarded":
            raise Busy("Check cancelled or superseded. Check the receiver again.")
        return report

    def state(self):
        with self.lock:
            ids = self.receivers
            operations = [
                {"id": claim.job_id, "kind": kind, "receiver_id": claim.receiver_id}
                for kind, claim in self.running.values()
            ]
        owner = self.ctx.service("receiver_owner")
        owners = {key: owner.owner_of(key) for key in ids} if owner else {}
        return {"operations": operations, "owners": owners}

    def lease_summary(self, owner):
        leases = owner.leases()
        operations = {}
        with self.lock:
            for kind, claim in self.running.values():
                operations.setdefault(claim.receiver_id, []).append(kind)
        rows = []
        for key in sorted(leases.keys() | operations.keys()):
            count, stopping = leases.get(key, (0, False))
            rows.append(dict(kind=key.partition(":")[0], leases=count, stopping=stopping,
                             operations=operations.get(key, [])))
        return tuple(rows)

    def cached_checks(self) -> tuple[float | None, tuple[tuple[str, bool, dict | None], ...]]:
        with self.lock:
            return self._listed_at, tuple(
                (key, serial, deepcopy(self.checks.get(key)))
                for key, serial in zip(self.receivers, self._has_serial, strict=True))

    def inventory(self):
        owner = self.owner()
        devices = discovery.list_receivers()
        with self.lock:
            self.receivers = tuple(device.id for device in devices)
            self._has_serial = tuple(bool(device.serial) for device in devices)
            self._listed_at = time()
            checks = self.checks.copy()
        rows = []
        for device in devices:
            row = device.to_json()
            row["owner"] = owner.owner_of(device.id) or device.owner
            row["last_check"] = checks.get(device.id, device.last_check)
            if device.kind == "rtlsdr":
                with settings._WRITE_LOCK:
                    row["ppm_applied"] = calibration.applied_ppm(device.id)
                    row["measurement"] = self.reports.measurement(device.id)
                    if row["measurement"]:
                        row["ppm_pending"] = row["measurement"]["ppm_pending"]
            rows.append(row)
        return rows


def program_paths(ctx):
    prefs = ctx.load_settings().get("sdr")
    paths = prefs.get("program_paths") if isinstance(prefs, dict) else None
    return paths if isinstance(paths, dict) else {}


def change_program(ctx, name, path, *, expected=None):
    gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Receiver controls are available")
    name = codec.choice(*programs.PROGRAM_NAMES)(name)
    if path:
        path = programs.verify(path, name).path
    with _program_changes:
        if expected is not None and program_paths(ctx).get(name, "") != expected:
            raise ValueError("The saved choice changed. Refresh receiver programs.")
        settings.patch_map_entry("sdr", "program_paths", name, path, patch=ctx.patch_settings)
        run_only = not settings.last_change_written()
    ctx.audit("sdr_program_path")
    return {"name": name, "run_only": run_only}


_program_changes = Lock()


def register(app, ctx):
    from .workspace.handlers.parity_receiver_diagnostics import REPORTS, Reports

    reports = app.extensions[REPORTS.extension] = Reports(ctx)
    ops = _Operations(ctx, reports)
    app.extensions["cc_receiver_leases"] = ops.lease_summary
    app.extensions["cc_receiver_checks"] = ops.cached_checks

    def service():
        instance = ctx.service("sdr")
        if instance is None:
            raise RuntimeError("Decoder jobs are unavailable.")
        return instance

    def local():
        return ctx.local_only and gate_api.made_here(ctx.behind_proxy)

    def asked_here():
        gate_api.asked_here(ctx.local_only, ctx.behind_proxy, "Receiver controls are available")

    @app.route("/api/sdr/state")
    @ctx.requires_auth
    def sdr_state():
        sdr = ctx.service("sdr")
        jobs = sdr.jobs() if sdr else []
        return {
            **ops.state(), "available": sdr is not None, "local": local(),
            "active": sum(job.state in ("starting", "running", "stopping") for job in jobs),
            "can_delete": sdr is not None,
        }

    @app.route("/api/sdr/programs")
    @ctx.requires_auth
    @_refusals
    def sdr_programs():
        if not local() or not gate_api.allows_operator(ctx.vault):
            rows = [dict(name=name, available=False, version="", status="Local operator only")
                    for name in programs.PROGRAM_NAMES]
            return {**_page(rows), "local": False}
        rows = []
        for name, saved, candidate, state in programs.locations(program_paths(ctx)):
            rows.append(dict(name=name, path=saved, available=bool(candidate), version="", status=state))
        return {**_page(rows), "local": True}

    @app.route("/api/sdr/programs", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_refusals
    def sdr_set_program():
        asked_here()
        if not gate_api.allows_operator(ctx.vault):
            return {"error": "denied", "message": "Unlock the access gate first."}, 403
        data = _body("name", "path")
        name = codec.choice(*programs.PROGRAM_NAMES)(data.get("name"))
        path = codec.text(data.get("path"), 4096).strip()
        return change_program(ctx, name, path)

    @app.route("/api/sdr/receivers")
    @ctx.requires_auth
    @_refusals
    def sdr_receivers():
        return _page(ops.inventory())

    admitted_on_arrival(app, "sdr_check", "stopped", lambda: ctx.admit())

    @app.route("/api/sdr/receivers/<receiver_id>/check", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_refusals
    def sdr_check(receiver_id, *, stopped=not_admitted):
        asked_here()
        return ops.diagnostic(receiver_id, "check", stopped=stopped)

    admitted_on_arrival(app, "sdr_calibrate", "stopped", lambda: ctx.admit())

    @app.route("/api/sdr/receivers/<receiver_id>/calibrate", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_refusals
    def sdr_calibrate(receiver_id, *, stopped=not_admitted):
        asked_here()
        return ops.diagnostic(receiver_id, "calibrate", stopped=stopped)

    @app.route("/api/sdr/receivers/<receiver_id>/correction", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_refusals
    def sdr_correction(receiver_id):
        asked_here()
        ppm = codec.integer(_body("ppm").get("ppm"), -200, 200)
        with settings._WRITE_LOCK:
            measurement = reports.measurement(receiver_id) or {}
            if ppm not in (0, calibration.applied_ppm(receiver_id), measurement.get("ppm_pending")):
                raise ValueError("Choose zero, the current correction or the new measurement.")
            calibration.apply(receiver_id, ppm)
            reports.corrected(receiver_id)
        ctx.audit("sdr_correction")
        return {"ppm_applied": ppm, "run_only": not settings.last_change_written()}

    @app.route("/api/sdr/decoders")
    @ctx.requires_auth
    @_refusals
    def sdr_decoders():
        return _page([{"name": key, "options": spec.options} for key, spec in DECODERS.items()])

    admitted_on_arrival(app, "sdr_start", "stopped", lambda: ctx.admit())

    @app.route("/api/sdr/jobs", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_refusals
    def sdr_start(*, stopped=not_admitted):
        asked_here()
        data = _body("decoder", "receiver_id", "options")
        decoder = codec.identifier(data.get("decoder"))
        receiver = codec.identifier(data.get("receiver_id"))
        with ctx.starting() as ready:
            if not ready:
                raise RuntimeError("The app is closing.")
            job = service().start(decoder, receiver, data.get("options", {}), stopped=stopped)
        ctx.audit("sdr_start")
        return job.to_json(), 202

    @app.route("/api/sdr/jobs")
    @ctx.requires_auth
    @_refusals
    def sdr_jobs():
        return _page([job.to_json() for job in service().jobs()])

    @app.route("/api/sdr/jobs/<job_id>")
    @ctx.requires_auth
    @_refusals
    def sdr_job(job_id):
        return service().job(job_id).to_json()

    @app.route("/api/sdr/jobs/<job_id>/records")
    @ctx.requires_auth
    @_refusals
    def sdr_records(job_id):
        return service().records(job_id, *_bounds()).to_json()

    @app.route("/api/sdr/jobs/<job_id>/stop", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_refusals
    def sdr_stop(job_id):
        with ops.lock:
            if job_id in ops.running:
                _, claim = ops.running[job_id]
                claim.cancel.set()
                return {"id": job_id, "state": "stopping"}
        return service().stop(job_id).to_json()

    @app.route("/api/sdr/jobs/<job_id>", methods=["DELETE"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_refusals
    def sdr_delete(job_id):
        service().delete(job_id)
        ctx.audit("sdr_delete")
        return {"deleted": True}

    @app.route("/api/sdr/jobs/<job_id>/export")
    @ctx.requires_auth
    @_refusals
    def sdr_export(job_id):
        fmt = codec.choice("csv", "jsonl")(request.args.get("format", "csv"))
        mime = "text/csv" if fmt == "csv" else "application/x-ndjson"
        response = Response(service().export(job_id, fmt), mimetype=mime)
        response.headers.set("Content-Disposition", "attachment", filename=f"decoder.{fmt}")
        return response

    admitted_on_arrival(app, "sdr_sweep", "stopped", lambda: ctx.admit())

    @app.route("/api/sdr/spectrum", methods=["POST"])
    @ctx.requires_auth
    @ctx.requires_csrf
    @_refusals
    def sdr_sweep(*, stopped=not_admitted):
        asked_here()
        data = _body("receiver_id", "start_hz", "stop_hz", "bin_hz", "seconds")
        result = spectrum.run_sweep(
            ops, codec.identifier(data.get("receiver_id")), data.get("start_hz"),
            data.get("stop_hz"), data.get("bin_hz"), data.get("seconds", 8), stopped=stopped,
        )
        ctx.audit("sdr_sweep")
        return result.to_json()

    @app.route("/api/sdr/spectrum")
    @ctx.requires_auth
    @_refusals
    def sdr_saved_sweeps():
        cursor, limit = _bounds()
        rows, skipped = spectrum.library()
        batch = rows[cursor:cursor + limit]
        page = codec.Page(batch, cursor + len(batch), skipped)
        return {**page.to_json(), "has_more": page.next_cursor < len(rows)}

    @app.route("/api/sdr/spectrum/<result_id>")
    @ctx.requires_auth
    @_refusals
    def sdr_spectrum(result_id):
        result = spectrum.load(result_id)
        if result is None:
            return {"error": "not_found", "message": "Saved sweep is missing or unreadable."}, 404
        return result.to_json()

    @app.route("/api/sdr/bands")
    @ctx.requires_auth
    @_refusals
    def sdr_bands():
        return _page(bands.presets(request.args.get("country", "")))
