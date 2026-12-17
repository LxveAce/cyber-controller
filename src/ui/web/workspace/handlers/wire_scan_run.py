"""Run the built-in inventory scan from Hosts & services, follow its run and stop it.

The page sends the person's scope and one literal ``netscan`` line. The line is the engine's
own command line without ``--started-by``: the server parses it into the engine's typed options
and scope, refuses names (a name could resolve elsewhere after the review) and refuses every
address outside the scope the person set, all before anything is sent. The scan itself goes
through the app's recon service, which keeps its record, its output and its stop.
"""

import asyncio
import hashlib
import ipaddress
import json
import re
from dataclasses import asdict, dataclass

from flask import abort, current_app

from src.core import netscan
from src.core.recon.model import SCAN_ID_RE
from src.core.recon.service import ReconBusy

PROGRAM = "netscan"
LABEL = "Hosts & services scan"
MAX_TEXT = 2048
FLAGS = ("--no-discovery", "--no-services", "--first-address")
VALUES = ("--exclude", "--ports", "--udp", "--profile")
WORD = re.compile(r"[A-Za-z0-9._:/,=+-]+")
NAME = re.compile(r"[A-Za-z0-9.-]+")
NUMERIC = re.compile(r"[0-9.,-]+")
SERVICE = "cc_recon"
UNWIRED = ("Not available in this build. The scan service is not connected to the "
           "workspace.")
#: The recon store's states as the page names them. A run left "running" by a restart reads
#: back as interrupted: what it sent after its last save is not known.
STATES = {"running": "running", "done": "completed", "cancelled": "stopped",
          "failed": "failed", "interrupted": "state unknown"}
UNKNOWN = ("The app stopped during this run. What it sent after its last save is not known. "
           "The run is not resumed.")


@dataclass(frozen=True)
class Plan:
    scope: netscan.Scope
    options: netscan.Options
    targets: str
    subject: str


def _refuse(reason, status=400):
    abort(status, description=reason)


def _text(request, key):
    value = request[key]
    if len(value) > MAX_TEXT or not value.isprintable():
        _refuse(f"The {key} is too long or holds characters that cannot be typed.")
    return value


def _ranges(text):
    """The person's scope as (version, first, last) address ranges."""
    ranges = set()
    for spec in re.split(r"[\s,]+", text.strip()):
        if not spec:
            continue
        try:
            if "%" in spec:
                raise ValueError(spec)
            if "/" in spec:
                network = ipaddress.ip_network(spec, strict=False)
                low, high = network.network_address, network.broadcast_address
            elif "-" in spec:
                first, last = spec.split("-", 1)
                low = ipaddress.ip_address(first)
                if low.version == 4 and last.isdecimal():
                    last = first.rsplit(".", 1)[0] + "." + last
                high = ipaddress.ip_address(last)
            else:
                low = high = ipaddress.ip_address(spec)
        except ValueError:
            _refuse(f"Scope entry {spec} is not an address, a network or a range of addresses.")
        if low.version != high.version or int(high) < int(low):
            _refuse(f"Scope entry {spec} is not an ascending range.")
        ranges.add((low.version, int(low), int(high)))
    if not ranges:
        _refuse("Set the scope first: the addresses and networks you may scan.")
    return tuple(sorted(ranges))


def _words(line):
    words = line.split()
    if not words or words[0] != PROGRAM:
        _refuse("Start the line with netscan.")
    if any(not WORD.fullmatch(word) for word in words):
        _refuse("Use letters, digits and . : / , - = + only. The line is not a shell; "
                "nothing needs quoting.")
    targets, values, flags = [], {}, set()
    rest = iter(words[1:])
    for word in rest:
        name, equals, value = word.partition("=")
        if name == "--started-by":
            _refuse("Leave out --started-by. The app records who started the scan.")
        if name in FLAGS:
            if equals or name in flags:
                _refuse(f"{name} takes no value and is given once.")
            flags.add(name)
        elif name in VALUES:
            if name in values:
                _refuse(f"{name} is given more than once.")
            if not equals:
                value = next(rest, "")
            if not value or value.startswith("-"):
                _refuse(f"{name} needs a value.")
            values[name] = value
        elif word.startswith("-"):
            _refuse(f"netscan has no option {name}. It takes --exclude, --ports, --udp, "
                    "--profile, --no-discovery, --no-services and --first-address.")
        else:
            targets.append(word)
    if len(targets) != 1:
        _refuse("Give the targets as one word, separated by commas.")
    return targets[0], values, flags


def _addresses_only(text):
    for spec in re.split(r"[\s,]+", text):
        if NAME.fullmatch(spec) and not NUMERIC.fullmatch(spec):
            _refuse(f"Enter addresses, not names: {spec}. A name can resolve to another "
                    "address after the review.")


def plan(request):
    """The run that *request* asks for, checked against its scope. Sends nothing."""
    allowed = _ranges(_text(request, "scope"))
    targets, values, flags = _words(_text(request, "line"))
    exclude = values.get("--exclude", "")
    _addresses_only(targets)
    _addresses_only(exclude)
    try:
        resolve_all = "--first-address" not in flags
        options = netscan.Options(
            netscan.parse_ports(values.get("--ports", "top:10")),
            netscan.parse_ports(values["--udp"], "udp") if "--udp" in values else (),
            values.get("--profile", "polite"),
            "--no-discovery" not in flags,
            "--no-services" not in flags,
            resolve_all=resolve_all,
        )
        scope = asyncio.run(netscan.parse_scope(targets, exclude, resolve_all=resolve_all))
        excluded = asyncio.run(netscan.excluded_keys(exclude))
    except ValueError as error:
        _refuse(str(error))
    for address in scope.addresses:
        if netscan.address_key(address) in excluded:
            _refuse(f"{address} is excluded but still in the scan. Nothing was sent.", 403)
        ip = ipaddress.ip_address(address)
        if not any(version == ip.version and low <= int(ip) <= high
                   for version, low, high in allowed):
            _refuse(f"{address} is outside the scope you set. Nothing was sent.", 403)
    digest = hashlib.sha256(json.dumps({
        "scope": allowed, "targets": scope.targets, "exclusions": scope.exclusions,
        "addresses": scope.addresses, "options": asdict(options),
    }, sort_keys=True).encode()).hexdigest()
    return Plan(scope, options, targets, f"netscan:{len(scope.addresses)}:{digest}")


def _rows(hosts):
    host_rows, service_rows = [], []
    for host in hosts:
        address = host.key
        mac = next((item.addr for item in host.addresses if item.type == "mac"), "")
        host_rows.append({
            "id": address, "address": address, "state": host.status, "reason": host.reason,
            "name": host.hostnames[0].name if host.hostnames else "", "mac": mac,
            "open": sum(port.state == "open" for port in host.ports),
        })
        for port in host.ports:
            service = port.service
            service_rows.append({
                "id": f"{address}/{port.protocol}/{port.port}", "address": address,
                "protocol": port.protocol, "port": port.port, "state": port.state,
                "reason": port.reason, "service": service.name if service else "",
                "product": service.product if service else "",
                "version": service.version if service else "",
            })
    return host_rows, service_rows


def report(scan, progress, output, stopping=False):
    state = STATES.get(scan.state, "state unknown")
    if state == "running" and stopping:
        state = "stopping"
    hosts, services = _rows(scan.hosts)
    text, following, done = output
    return {
        "kind": PROGRAM, "runId": scan.id, "state": state, "command": scan.command,
        "targets": list(scan.targets), "startedAt": scan.started_at,
        "finishedAt": scan.finished_at,
        "message": UNKNOWN if state == "state unknown" else scan.message,
        "warnings": list(scan.warnings), "progress": progress,
        "output": {"text": text, "next": following, "done": done},
        "hosts": hosts, "services": services,
    }


def bind(services):
    halted = set()

    def recon():
        service = current_app.extensions.get(SERVICE)
        if service is None:
            _refuse(UNWIRED, 503)
        return service

    def own_run(service, run_id):
        if not isinstance(run_id, str) or not SCAN_ID_RE.fullmatch(run_id):
            _refuse("Choose a run of this page.")
        try:
            scan, progress = service.get(run_id) if service.exists(run_id) else (None, None)
        except (OSError, ValueError):
            _refuse("The run could not be read.", 503)
        if scan is None or scan.engine != PROGRAM:
            _refuse("No scan of this page has that run ID.", 404)
        return scan, progress

    def run(call):
        service = recon()
        # Taken before the door admitted this confirmed run: a STOP ALL since keeps it from starting.
        stops = call.admitted
        if type(stops) is not int:
            _refuse("This scan was not admitted. Nothing was sent.", 409)
        planned = plan(call.request)
        if call.subjects != (planned.subject,):
            _refuse("The scan changed after the review. Nothing was sent.", 409)
        with services.field.starting() as admitted:
            if not admitted:
                _refuse("Cyber Controller is closing, so this was not started.", 503)
            try:
                # The confirmed decision above is the person's authorization for this scope.
                scan = service.start_netscan(planned.scope, planned.options, LABEL, call.user,
                                             authorized=True, admitted=stops)
            except ReconBusy as busy:
                _refuse(str(busy), 409)
            except OSError:
                _refuse("The scan could not be started: its folder could not be written.", 500)
        services.field.audit("recon_start", scan=scan.id, engine=PROGRAM,
                             targets=planned.targets, level="lab-only")
        return {**report(scan, None, ("", 0, False)), "started": True}

    def follow(call):
        service = recon()
        run_id, offset = call.request["runId"], call.request["offset"]
        scan, progress = own_run(service, run_id)
        if offset < 0:
            _refuse("The offset must be a byte count.")
        text, following, done = service.read_output(run_id, offset)
        if done and scan.state == "running":
            scan, progress = own_run(service, run_id)
        if scan.state != "running":
            halted.discard(run_id)
        return report(scan, progress, (text, following, done), run_id in halted)

    def stop(call):
        service = recon()
        run_id = call.request["runId"]
        own_run(service, run_id)
        if not service.cancel(run_id):
            _refuse("The scan is not running.", 409)
        halted.add(run_id)
        services.field.audit("recon_cancel", scan=run_id)
        return {"kind": PROGRAM, "runId": run_id, "state": "stopping"}

    def classify(call):
        # Every run sends probes, and the engine records each as lab-only (netscan/engine.py).
        plan(call.request)
        return {"TX"}, {"lab-only"}

    def subjects(call):
        recon()
        return (plan(call.request).subject,)

    run.classify = classify
    run.subjects = subjects
    run.admit = lambda: recon().admit()
    follow.classify = lambda call: ({"READ"}, set())
    stop.classify = lambda call: ({"STOP"}, set())
    return {"hosts.run": run, "hosts.runFollow": follow, "hosts.runStop": stop}
