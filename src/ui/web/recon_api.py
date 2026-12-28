"""HTTP routes of the Recon view: engines, checks, scans, output, import, export, compare and
the inventory.

Everything a request sends is checked here and nowhere else. The service below it runs the
scans and keeps them, and is handed values that are already valid.
"""
from __future__ import annotations

import csv
import dataclasses
import io
import ipaddress
from pathlib import PurePath
from typing import Any, Callable, ContextManager

from flask import Response, jsonify, request, send_file, session

from src.config import settings as app_settings
from src.core import flash_inventory, local_paths, safety
from src.core.recon import builtin_scan, inventory, nmap_command, radio, radio_net
from src.core.recon import targets as target_parser
from src.core.recon.compare import compare_scans
from src.core.recon.model import Scan, scan_to_json
from src.core.recon.nmap_xml import NmapXmlError
from src.core.recon.radio_model import Sighting
from src.core.recon.service import ReconBusy, ReconService
from src.ui.web import gate_api
from src.ui.web.field_wiring import admitted_on_arrival, not_admitted

IMPORT_MAX_BYTES = 64 * 1024 * 1024
_READ_CHUNK = 256 * 1024
_MAX_TEXT = 4096
_MAX_LABEL = 80
_LARGE_SCAN = 1_000_000
_MAX_PORT_NAME = 128
#: A survey with a length runs for at least this long and at most a day.
_SURVEY_SECONDS = (5, 24 * 60 * 60)

PUBLIC_NOTE = ("These addresses are on the public internet. "
               "Scan only what you are authorized to test.")
UNKNOWN_NOTE = "Cyber Controller could not tell whether these targets are on the public internet."
# WiFiScan.cpp:7356 at v1.20.0 sets an active scan for the general Bluetooth scan.
BLUETOOTH_NOTE = ("A Bluetooth scan on this firmware is an active one: the board sends scan "
                  "requests to the devices it hears.")
JOINED_NOTE = ("The board scans the network it has joined, and prints its own address and "
               "subnet when it starts.")
SWEEP_NOTE = ("The board does not say when a sweep is finished. It runs until you stop it, or "
              "for the length you set. A board with a screen shows Done there.")
ARP_NOTE = ("The board does not say when a sweep is finished. With no length set, this one is "
            "stopped after twice the time the firmware's own waits take for the subnet.")
EVERY_PORT_NOTE = ("Probe every port is on: the scan sends an HTTP request to every silent open "
                   "port, and a network printer on 9100 to 9107 prints it.")
PORTS_NOTE = ("The board tries all 65,535 TCP ports of the address, one after the other. That "
              "can take hours. The address has to be in the board's own list, which a ping "
              "sweep or an ARP sweep fills.")
_NET_NOTES = {"ping": SWEEP_NOTE, "arp": ARP_NOTE, "service": SWEEP_NOTE, "ports": PORTS_NOTE}

_CSV_COLUMNS = ("address", "hostname", "mac", "vendor", "protocol", "port", "state", "service",
                "product", "version")
_SIGHTING_COLUMNS = ("kind", "address", "name", "channel", "rssi", "rssi_best", "ap", "rows",
                     "first_seen", "last_seen")


class _Refused(Exception):
    """A request this module answers itself, with a status and a JSON body."""

    def __init__(self, status: int, body: dict) -> None:
        super().__init__(body.get("message") or body.get("error"))
        self.status, self.body = status, body


def _invalid(field: str, message: str) -> _Refused:
    return _Refused(400, {"error": "invalid", "field": field, "message": message})


def _not_found(scan_id: object) -> _Refused:
    return _Refused(404, {"error": "not_found", "id": scan_id if isinstance(scan_id, str) else ""})


@dataclasses.dataclass
class _Plan:
    """A scan request after checking: what would run, and what to tell the user first."""

    engine: str
    label: str
    targets_text: str
    level: str
    reasons: list[str]
    notes: list[str]
    command: nmap_command.NmapCommand | None = None
    nmap_targets: list[str] = dataclasses.field(default_factory=list)
    target_set: target_parser.TargetSet | None = None
    options: builtin_scan.BuiltinOptions | None = None
    estimate: int | None = None
    board: str = ""
    mode: str = ""
    seconds: float | None = None
    net: radio_net.NetScan | None = None

    def answer(self) -> dict:
        body: dict[str, Any] = {"level": self.level, "reasons": self.reasons, "notes": self.notes}
        if self.command is not None:
            full = dataclasses.replace(self.command, args=(*self.command.args, *self.nmap_targets))
            # What the app adds is read from the typed words; the person's own words are shown
            # as the scan will keep them.
            argv = nmap_command.build_argv(full, "nmap", "nmap.xml")
            body["argv"] = [*argv[:len(argv) - len(full.args)],
                            *nmap_command.kept_words(full.args)]
        if self.estimate is not None:
            body["estimate"] = self.estimate
        return body


def _text(data: dict, key: str, *, limit: int, required: bool) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise _invalid(key, f"The {key} must be text.")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise _invalid(key, f"The {key} must be one line with no control characters.")
    if len(value) > limit:
        raise _invalid(key, f"The {key} can be at most {limit} characters.")
    if required and not value.strip():
        raise _invalid(key, f"Enter the {key}.")
    return value


def _reach_notes(targets_text: str) -> list[str]:
    """What this app can say about where the targets are, as notes for the user."""
    try:
        parsed = target_parser.parse_targets(targets_text)
    except target_parser.TargetError:
        # Nmap reads target forms this app does not. That is no reason to refuse its scan.
        return [UNKNOWN_NOTE]
    notes = []
    # A name's address is unknown until it is looked up, so a name says nothing either way.
    names = [spec for spec in parsed.specs
             if ":" not in spec and "/" not in spec and any(c.isalpha() for c in spec)]
    addresses = [spec for spec in parsed.specs if spec not in names]
    if any(target_parser.parse_targets(spec).public for spec in addresses):
        notes.append(PUBLIC_NOTE)
    if names:
        notes.append(UNKNOWN_NOTE)
    return notes


def _builtin_options(raw: object) -> builtin_scan.BuiltinOptions:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise _invalid("options", "The options must be an object.")
    known = {"ports", "discovery", "services", "names", "timeout_s", "concurrency",
             "probe_every_port"}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise _invalid("options", f"Unknown option: {unknown[0]}.")
    values: dict[str, Any] = {}
    try:
        if "ports" in raw:
            if not isinstance(raw["ports"], str) or len(raw["ports"]) > _MAX_TEXT:
                raise ValueError("The ports must be text such as 22,80,8000-8100.")
            values["ports"] = builtin_scan.parse_ports(raw["ports"])
        for key in ("discovery", "services", "names", "probe_every_port"):
            if key in raw:
                if type(raw[key]) is not bool:
                    raise ValueError(f"The {key} option must be true or false.")
                values[key] = raw[key]
        if "timeout_s" in raw:
            if type(raw["timeout_s"]) not in (int, float) or not 0.1 <= raw["timeout_s"] <= 30:
                raise ValueError("The connection timeout must be between 0.1 and 30 seconds.")
            values["timeout_s"] = float(raw["timeout_s"])
        if "concurrency" in raw:
            if type(raw["concurrency"]) is not int or not 1 <= raw["concurrency"] <= 1000:
                raise ValueError("The connection limit must be between 1 and 1000.")
            values["concurrency"] = raw["concurrency"]
        return builtin_scan.BuiltinOptions(**values)
    except ValueError as error:
        raise _invalid("options", str(error)) from None


def _radio_plan(data: dict) -> _Plan:
    """A job for a board: which board, what it listens for or scans, and for how long."""
    mode = data.get("mode")
    if not isinstance(mode, str) or mode not in (*radio.MODES, *radio_net.KINDS):
        raise _invalid("mode", "The mode must be wifi, bluetooth, ping, arp, service or ports.")
    # A field that belongs to another mode is refused, not passed over.
    takes = {"service": {"service"}, "ports": {"address"}}.get(mode, set())
    takes |= set() if mode == "ports" else {"seconds"}
    unknown = sorted(set(data) - {"engine", "board", "mode", "confirm", "_csrf"} - takes)
    if unknown:
        raise _invalid(unknown[0], f"Unknown field for this mode: {unknown[0]}.")
    board = _text(data, "board", limit=_MAX_PORT_NAME, required=True)
    seconds = data.get("seconds")
    low, high = _SURVEY_SECONDS
    if seconds is not None and (type(seconds) not in (int, float) or not low <= seconds <= high):
        raise _invalid("seconds", f"The length must be from {low} seconds to a day, or left out "
                       "to go on until it is stopped.")
    length = None if seconds is None else float(seconds)
    if mode in radio.MODES:
        return _Plan("radio", radio.MODES[mode].label, "", "routine", [],
                     [BLUETOOTH_NOTE] if mode == "bluetooth" else [], board=board, mode=mode,
                     seconds=length)
    net = radio_net.NetScan(mode, service=_net_service(data) if mode == "service" else "",
                            address=_net_address(data) if mode == "ports" else "")
    reason = f"{net.label} will send network traffic on the network that {board} has joined."
    return _Plan("radio", net.label, "", "intrusive", [reason], [JOINED_NOTE, _NET_NOTES[mode]],
                 board=board, mode=mode, seconds=length, net=net)


def _net_service(data: dict) -> str:
    service = data.get("service")
    if not isinstance(service, str) or service not in radio_net.SERVICES:
        raise _invalid("service", "The service must be one of "
                       + ", ".join(sorted(radio_net.SERVICES)) + ".")
    return service


def _net_address(data: dict) -> str:
    """The one address whose ports are tried, as the board prints it."""
    address = data.get("address")
    if isinstance(address, str):
        try:
            return str(ipaddress.IPv4Address(address.strip()))
        except ValueError:
            pass
    raise _invalid("address", "Enter one IPv4 address that the board has found, such as "
                   "192.168.1.20.")


def _plan(data: object, *, starting: bool, made_here: bool) -> _Plan:
    if not isinstance(data, dict):
        raise _invalid("body", "The request must be a JSON object.")
    engine = data.get("engine")
    if engine == "radio":
        return _radio_plan(data)
    allowed = {"engine", "targets", "command", "options", "_csrf"}
    if starting:
        allowed |= {"label", "confirm"}
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise _invalid(unknown[0], f"Unknown field: {unknown[0]}.")
    if engine not in ("nmap", "builtin"):
        raise _invalid("engine", "The engine must be nmap, builtin or radio.")
    targets_text = _text(data, "targets", limit=_MAX_TEXT, required=True)
    label = _text(data, "label", limit=_MAX_LABEL, required=False).strip() if starting else ""
    notes = _reach_notes(targets_text)

    if engine == "nmap":
        if "options" in data:
            raise _invalid("options", "Options belong to the built-in engine. Use the command.")
        words = targets_text.split()
        if any(word.startswith("-") for word in words):
            raise _invalid("targets", "Put options in the command, not in the targets.")
        try:
            command = nmap_command.parse_command(
                _text(data, "command", limit=_MAX_TEXT, required=False))
        except nmap_command.NmapCommandError as error:
            raise _invalid("command", str(error)) from None
        if not made_here and command.args and not any(
                command.args == profile.args for profile in nmap_command.PROFILES):
            raise _Refused(403, {"error": "not_here", "field": "command", "message":
                                 "Custom commands can read files on this computer. Enter them "
                                 "only in the app's own window or a browser on this computer. "
                                 "From another device, choose a profile without editing it "
                                 "or leave Command empty. Enter targets in Targets."})
        return _Plan("nmap", label, targets_text, command.level, list(command.reasons),
                     [*command.notes, *notes], command=command, nmap_targets=words)

    if "command" in data:
        raise _invalid("command", "The built-in engine takes options, not an Nmap command.")
    try:
        target_set = target_parser.parse_targets(targets_text)
    except target_parser.TargetError as error:
        raise _invalid("targets", str(error)) from None
    options = _builtin_options(data.get("options"))
    estimate = builtin_scan.estimate(target_set, options)
    if options.probe_every_port:
        notes.append(EVERY_PORT_NOTE)
    if estimate > _LARGE_SCAN:
        notes.append(f"This scan makes about {estimate:,} connection attempts and will take a "
                     "long time.")
    return _Plan("builtin", label, targets_text, "routine", [], notes, target_set=target_set,
                 options=options, estimate=estimate)


def _declared_length(raw: object) -> int | None:
    """The request's Content-Length as a number, or None when it is not a plain one. A value
    over the limit comes back as the limit plus one, so it is refused without being trusted."""
    if not isinstance(raw, str) or not raw or not raw.isascii() or not raw.isdigit():
        return None
    digits = raw.lstrip("0") or "0"
    cap = str(IMPORT_MAX_BYTES)
    if len(digits) > len(cap) or (len(digits) == len(cap) and digits > cap):
        return IMPORT_MAX_BYTES + 1
    return int(digits)


def _read_exactly(stream, length: int) -> bytes | None:
    chunks, left = [], length
    while left:
        chunk = stream.read(min(left, _READ_CHUNK))
        if not isinstance(chunk, bytes) or not chunk or len(chunk) > left:
            return None
        chunks.append(chunk)
        left -= len(chunk)
    return b"".join(chunks)


def _csv_cell(value: object) -> object:
    """Text a spreadsheet would run as a formula is made plain text with a leading quote."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def _csv(scan: Scan) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(_CSV_COLUMNS)
    for host in scan.hosts:
        ips = [a.addr for a in host.addresses if a.type in ("ipv4", "ipv6")]
        macs = [a for a in host.addresses if a.type == "mac"]
        lead = [ips[0] if ips else "", host.hostnames[0].name if host.hostnames else "",
                macs[0].addr if macs else "", macs[0].vendor if macs else ""]
        if not host.ports:
            writer.writerow([_csv_cell(v) for v in (*lead, "", "", "", "", "", "")])
        for port in host.ports:
            service = port.service
            writer.writerow([_csv_cell(v) for v in (
                *lead, port.protocol, port.port, port.state,
                service.name if service else "", service.product if service else "",
                service.version if service else "")])
    return out.getvalue()


def _sightings_csv(sightings: list[Sighting]) -> str:
    """A survey as a table. A name comes from the air and can be anything, a formula included."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(_SIGHTING_COLUMNS)
    for seen in sightings:
        row = dataclasses.asdict(seen)
        # A field the board did not print is None, which csv writes as an empty one.
        writer.writerow([_csv_cell(row[column]) for column in _SIGHTING_COLUMNS])
    return out.getvalue()


def _summary(scan: Scan) -> dict:
    data = scan_to_json(scan)
    data.pop("hosts", None)
    return data


def register(app, *, service: ReconService, requires_auth, requires_csrf, requires_csrf_header,
             audit: Callable[..., None], load_settings: Callable[[], dict],
             patch_settings: Callable[[dict], dict],
             starting: Callable[[], ContextManager[bool]], local_only: bool,
             behind_proxy: bool) -> None:
    """Add the ``/api/recon`` routes to *app*.

    *starting* is entered around the start of a scan. It yields false once the app has begun
    to close, and no scan is started then. Choosing the program that is run as Nmap is allowed
    only when *local_only* says the app is open to this computer alone and the request was made
    here, as ``gate_api.asked_here`` takes the two flags: from a device on the network, or
    through a proxy, it would let that device pick any program on this computer and run it.
    """

    def refusals(view):
        """Turn a refusal raised anywhere in a view into its JSON answer."""
        def wrapped(*args, **kwargs):
            try:
                return view(*args, **kwargs)
            except _Refused as refused:
                return jsonify(refused.body), refused.status
        wrapped.__name__ = view.__name__
        return wrapped

    def nmap_path() -> str:
        value = load_settings().get("recon", {})
        value = value.get("nmap_path", "") if isinstance(value, dict) else ""
        return value if isinstance(value, str) else ""

    def body() -> object:
        return request.get_json(force=True, silent=True)

    def known(scan_id: str) -> str:
        if not service.exists(scan_id):
            raise _not_found(scan_id)
        return scan_id

    def record(action: str, **details: Any) -> None:
        audit(action, user=session.get("user"), **details)

    def load(scan_id: object) -> tuple[Scan, dict | None]:
        try:
            return service.get(known(scan_id))
        except (OSError, ValueError):
            raise _Refused(500, {"error": "unreadable", "message":
                                 "This scan's saved files could not be read."}) from None

    def seen_by(scan_id: str) -> dict:
        """A survey's sightings for an answer. A file of them that cannot be read does not
        take the scan with it: the scan is given, and the answer says what is missing."""
        try:
            sightings, not_kept = service.sightings(scan_id)
        except (OSError, ValueError):
            return {"sightings": [], "sightings_not_kept": 0, "sightings_unreadable": True}
        return {"sightings": [dataclasses.asdict(seen) for seen in sightings],
                "sightings_not_kept": not_kept, "sightings_unreadable": False}

    @app.route("/api/recon/engines")
    @requires_auth
    def recon_engines():
        return jsonify(service.engines(nmap_path()))

    @app.route("/api/recon/requirements")
    @requires_auth
    def recon_requirements():
        return jsonify(flash_inventory.for_recon(service.engines(nmap_path())))

    @app.route("/api/recon/engines/nmap", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def recon_set_nmap():
        data = body()
        if not isinstance(data, dict) or set(data) - {"path", "_csrf"}:
            raise _invalid(
                "path", "Send the path of the Nmap program, or an empty path to clear it.")
        if not (local_only and gate_api.made_here(behind_proxy)):
            return jsonify({"error": "local_only", "message": gate_api.only_here(
                "The Nmap program is chosen", behind_proxy, local_only)}), 403
        path = _text(data, "path", limit=_MAX_TEXT, required=False).strip()
        if path:
            refused = local_paths.refusal(path)
            if refused:
                raise _invalid("path", refused)
            if PurePath(path).name.lower() not in ("nmap", "nmap.exe"):
                raise _invalid("path", "The file must be named nmap or nmap.exe.")
            found = service.nmap(path)
            if found is None or found.path != path:
                raise _invalid("path", "That file did not answer as Nmap.")
        patch_settings({"recon": {"nmap_path": path}})
        record("recon_nmap_path", path=path)
        answer = service.engines(path)
        if not app_settings.last_change_written():
            answer["problem"] = app_settings.problem()
            answer["run_only"] = True
        return jsonify(answer)

    @app.route("/api/recon/profiles")
    @requires_auth
    def recon_profiles():
        return jsonify({"profiles": [
            {"id": p.id, "label": p.label, "args": list(p.args), "description": p.description}
            for p in nmap_command.PROFILES]})

    @app.route("/api/recon/check", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def recon_check():
        plan = _plan(body(), starting=False, made_here=gate_api.made_here(behind_proxy))
        return jsonify(plan.answer())

    # A board job can still be waiting to write after the board received its stop.
    # The field context is installed after these routes are registered.
    def board_admission():
        field = app.extensions.get("cc_field")
        return field.admit() if field is not None else not_admitted

    admitted_on_arrival(app, "recon_start", "stops", lambda: service.admit())
    admitted_on_arrival(app, "recon_start", "stopped", board_admission)

    # The workspace enters this view by name, for a radio job. No count is taken then, and -1 is
    # never the service's: a network scan asked for that way is refused.
    @app.route("/api/recon/scans", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def recon_start(*, stops=-1, stopped=not_admitted):
        data = body()
        plan = _plan(data, starting=True, made_here=gate_api.made_here(behind_proxy))
        confirmed = isinstance(data, dict) and data.get("confirm") is True
        # A joined-network job needs its own acknowledgement before any board activity.
        needs_confirmation = plan.net is not None or (
            plan.level != "routine" and safety.confirmation_required(safety.LAB_ONLY, load_settings())
        )
        if needs_confirmation and not confirmed:
            return jsonify({"error": "confirm_required", "level": plan.level,
                            "reasons": plan.reasons, "notes": plan.notes}), 409
        nmap = None
        if plan.engine == "nmap":
            nmap = service.nmap(nmap_path())
            if nmap is None:
                return jsonify({"error": "nmap_missing",
                                "message": "Nmap was not found on this computer."}), 503
        admitted = stops if plan.engine in ("nmap", "builtin") else None
        try:
            with starting() as open_for_work:
                if not open_for_work:
                    return jsonify({"error": "closing", "message":
                                    "Cyber Controller is closing, so this was not started."}), 503
                if plan.board and not stopped() and stopped.on(plan.board):
                    raise radio.RadioRefused(safety.STOPPED_BOARD.format(plan.board, "scan"))
                if plan.engine == "nmap":
                    scan = service.start_nmap(plan.command, plan.nmap_targets, plan.label, nmap,
                                              admitted=admitted)
                elif plan.net is not None:
                    scan = service.start_radio_net(plan.board, plan.net, plan.seconds,
                                                   confirmed=confirmed, stopped=stopped)
                elif plan.engine == "radio":
                    scan = service.start_radio_survey(plan.board, plan.mode, plan.seconds,
                                                      stopped=stopped)
                else:
                    scan = service.start_builtin(plan.target_set, plan.options, plan.label,
                                                 admitted=admitted)
        except ReconBusy as busy:
            return jsonify({"error": "busy", "message": str(busy)}), 409
        except radio.RadioRefused as refused:
            return jsonify({"error": "board", "message": str(refused)}), 409
        except OSError:
            return jsonify({"error": "not_saved", "message":
                            "The scan could not be started: its folder could not be written."}), 500
        if plan.engine == "radio":
            what = {key: value for key, value in (("service", plan.net and plan.net.service),
                                                  ("address", plan.net and plan.net.address))
                    if value}
            record("recon_start", scan=scan.id, engine="radio", board=plan.board, mode=plan.mode,
                   **what)
        else:
            # An Nmap scan's targets as its record keeps them: they can hold a password.
            targets = " ".join(scan.targets) if plan.engine == "nmap" else plan.targets_text
            record("recon_start", scan=scan.id, engine=plan.engine, targets=targets,
                   level=plan.level)
        return jsonify({"scan": _summary(scan)}), 202

    @app.route("/api/recon/scans")
    @requires_auth
    def recon_list():
        return jsonify({"scans": [_summary(scan) for scan in service.list()]})

    @app.route("/api/recon/scans/<scan_id>")
    @requires_auth
    @refusals
    def recon_get(scan_id):
        scan, progress = load(scan_id)
        return jsonify({"scan": scan_to_json(scan), "progress": progress, **seen_by(scan_id)})

    @app.route("/api/recon/scans/<scan_id>/output")
    @requires_auth
    @refusals
    def recon_output(scan_id):
        raw = request.args.get("offset", "0")
        if not raw.isascii() or not raw.isdigit() or len(raw) > 12:
            raise _invalid("offset", "The offset must be a whole number of bytes.")
        text, following, done = service.read_output(known(scan_id), int(raw))
        return jsonify({"text": text, "next": following, "done": done})

    @app.route("/api/recon/scans/<scan_id>/cancel", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def recon_cancel(scan_id):
        if not service.cancel(known(scan_id)):
            return jsonify({"error": "not_running", "message": "The scan is not running."}), 409
        record("recon_cancel", scan=scan_id)
        return jsonify({"cancelled": True})

    @app.route("/api/recon/scans/<scan_id>/save", methods=["POST"])
    @requires_auth
    @requires_csrf
    @refusals
    def recon_save_again(scan_id):
        scan = service.save_again(scan_id)
        if scan is None:
            raise _not_found(scan_id)
        return jsonify({"scan": _summary(scan)})

    @app.route("/api/recon/scans/<scan_id>", methods=["DELETE"])
    @requires_auth
    @requires_csrf
    @refusals
    def recon_delete(scan_id):
        try:
            service.delete(known(scan_id))
        except ReconBusy as busy:
            return jsonify({"error": "running", "message": str(busy)}), 409
        record("recon_delete", scan=scan_id)
        return "", 204

    @app.route("/api/recon/import", methods=["POST"])
    @requires_auth
    @requires_csrf_header
    @refusals
    def recon_import():
        length = _declared_length(request.environ.get("CONTENT_LENGTH"))
        if length is None:
            return jsonify({"error": "length_required",
                            "message": "The upload must state its size."}), 411
        if length > IMPORT_MAX_BYTES:
            return jsonify({"error": "too_large", "message":
                            "The file is larger than 64 MiB."}), 413
        data = _read_exactly(request.environ["wsgi.input"], length)
        if data is None:
            raise _invalid("body", "The upload ended before the whole file arrived.")
        name = "".join(c for c in request.args.get("name", "") if c.isprintable())
        label = name.strip()[:_MAX_LABEL] or "Imported scan"
        try:
            scan = service.import_xml(data, label)
        except (NmapXmlError, ValueError) as error:
            raise _invalid("body", str(error)) from None
        record("recon_import", scan=scan.id, label=label)
        return jsonify({"scan": _summary(scan)}), 201

    @app.route("/api/recon/scans/<scan_id>/export")
    @requires_auth
    @refusals
    def recon_export(scan_id):
        kind = request.args.get("format", "json")
        if kind == "xml":
            if not gate_api.made_here(behind_proxy):
                raise _Refused(403, {"error": "not_here", "message":
                                     "The original XML can contain passwords. Download it only "
                                     "on this computer or export JSON or CSV instead."})
            known(scan_id)
            path = service.store.raw_xml_path(scan_id)
            if path is None:
                return jsonify({"error": "no_xml", "message":
                                "This scan has no Nmap XML. Export it as JSON or CSV."}), 404
            answer = send_file(path, mimetype="application/xml", as_attachment=True,
                               download_name=f"{scan_id}.xml", max_age=0)
            answer.headers["Cache-Control"] = "no-store"
            return answer
        scan, _progress = load(scan_id)
        seen = seen_by(scan_id)
        if seen["sightings_unreadable"]:
            raise _Refused(500, {"error": "unreadable", "message":
                                 "This survey's saved sightings could not be read."})
        if kind == "json":
            answer = jsonify({**scan_to_json(scan), "sightings": seen["sightings"]}
                             if scan.engine == "radio" else scan_to_json(scan))
        elif kind == "csv":
            # A survey has no hosts. Its table is its sightings.
            table = (_sightings_csv(service.sightings(scan_id)[0]) if seen["sightings"]
                     else _csv(scan))
            answer = Response(table, mimetype="text/csv")
        else:
            raise _invalid("format", "The format must be xml, json or csv.")
        answer.headers["Content-Disposition"] = f'attachment; filename="{scan_id}.{kind}"'
        answer.headers["Cache-Control"] = "no-store"
        return answer

    @app.route("/api/recon/inventory")
    @requires_auth
    def recon_inventory():
        """The hosts of every scan that has ended and the sightings of every survey, with the
        links between them. Scans whose files cannot be read are named, not skipped in
        silence."""
        kept, unreadable = service.kept()
        return jsonify({**dataclasses.asdict(inventory.build(kept)), "unreadable": unreadable})

    @app.route("/api/recon/compare")
    @requires_auth
    @refusals
    def recon_compare():
        old, _ = load(request.args.get("a", ""))
        new, _ = load(request.args.get("b", ""))
        return jsonify(dataclasses.asdict(compare_scans(old, new)))

