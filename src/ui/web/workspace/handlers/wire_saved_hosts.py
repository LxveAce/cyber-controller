"""Read stored host evidence through the application's authenticated reports."""

from dataclasses import asdict
from datetime import datetime

from flask import abort, current_app
from werkzeug.exceptions import ServiceUnavailable

from src.core.recon.model import SCAN_ID_RE, Scan, scan_from_json
from src.core.recon.targets import TargetSet, parse_targets
from src.core.redaction import Known, redact
from src.core.toolkit.inventory_rules import InventoryRules, Rule
from src.core.toolkit.scan_clock import ScanClock, ScanMilestone
from src.core.toolkit.scan_facts import ScanFacts
from src.core.toolkit.scan_ledger import ExpectedService, ScanLedger
from src.core.toolkit.scan_report import InventoryReport


def _read(endpoint, *args):
    view = current_app.view_functions.get(endpoint)
    if view is None:
        abort(503)
    response = current_app.make_response(view(*args))
    if response.status_code != 200 or not response.is_json:
        abort(response.status_code if 400 <= response.status_code < 500 else 503)
    return response.get_json()


def _saved(row):
    return (row["saved"] and SCAN_ID_RE.fullmatch(row["id"])
            and row["state"] in {"done", "failed", "interrupted", "cancelled"})


def _record(key):
    record = _read("recon_get", key)
    row = record["scan"]
    if row["id"] != key or not _saved(row):
        abort(409)
    return scan_from_json(row), record


def _facts(scan: Scan):
    try:
        requested = parse_targets(" ".join(scan.targets))
    except ValueError:
        # Imported reports can lack a target list. Never infer it from responding hosts.
        requested = TargetSet((), 0, False)
    for host in scan.hosts:
        for port in host.ports:
            if port.service:
                port.service.name = redact(port.service.name, Known()).text
                port.service.version = redact(port.service.version, Known()).text
    origin = "imported" if scan.engine == "import" else "observed"
    return ScanFacts.from_scan(scan, requested, origin=origin)


def _timestamp(value):
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def _timeline(scan, facts):
    start = _timestamp(scan.started_at)
    end = _timestamp(scan.finished_at)
    timeline = dict(start=start and start.isoformat(), finish=end and end.isoformat(),
                    elapsed=scan.elapsed_s, resets=None)
    if not start or not end or start.tzinfo is None or end.tzinfo is None:
        return timeline
    try:
        events = (ScanMilestone("started", start.timestamp()),
                  ScanMilestone("finished", end.timestamp()))
    except (ValueError, OSError, OverflowError):
        return timeline
    clock = ScanClock.replay(facts.requested, events, scan_id=scan.id,
                             classification=facts.classification)
    timeline["resets"] = clock.clock_resets
    if scan.elapsed_s is None and not clock.clock_resets:
        timeline["elapsed"] = clock.facts.elapsed_s
    return timeline


def _compare(facts, previous):
    rules = []
    expected = []
    skipped = 0
    for host in previous.hosts:
        for port in host.ports:
            if port.state != "open" or not port.service:
                continue
            try:
                rule = Rule(f"service-{len(rules) + 1}", "expected_service", host.key,
                            port.protocol, port.number, (port.service,))
            except ValueError:
                skipped += 1
                continue
            rules.append(rule)
            expected.append(ExpectedService(host.key, port.protocol, port.number, port.service))
    ledger = ScanLedger()
    ledger.add_facts(facts.scan_id, facts)
    findings = InventoryRules(tuple(rules)).check(facts)
    return dict(baseline=previous.scan_id, skipped=skipped,
                findings=[dict(asdict(finding), protocol=rule.protocol, port=rule.port)
                          for finding, rule in zip(findings, rules)],
                report=InventoryReport.compare(ledger, tuple(expected)).to_dict())


def _classify(call):
    key = call.request["runId"]
    if key == "" or SCAN_ID_RE.fullmatch(key):
        return {"READ"}, set()
    return set(), set()


def _open(call):
    key = call.request["runId"]
    saved = {row["id"]: row for row in _read("recon_list")["scans"] if _saved(row)}
    if key and key not in saved:
        abort(404)
    index = _read("recon_inventory")
    labels = {}

    def host_label(identity):
        if identity not in labels:
            masked = redact(identity, Known())
            detail = "(withheld)" if masked.removed else masked.text
            labels[identity] = f"Host {len(labels) + 1} {detail}"
        return labels[identity]

    inventory = []
    for host in index["hosts"]:
        ids = [entry for entry in host["scans"] if entry in saved]
        if ids:
            inventory.append(dict(key=host_label(host["key"]), scans=ids))
    runs = [dict(id=row["id"], state=row["state"], engine=redact(row["engine"], Known()).text)
            for row in saved.values()]
    result = dict(kind="saved-hosts", selection=key, runs=runs, inventory=inventory,
                  unreadable=[item for item in index["unreadable"] if item in saved],
                  run=None, raw=None, baseline=None)
    if not saved:
        return result

    key = key or runs[0]["id"]
    position = list(saved).index(key)
    result["run"] = runs[position]
    output = _read("recon_output", key)
    if not output["done"]:
        abort(409)
    masked = redact(output["text"], Known())
    result["raw"] = dict(text=masked.text, withheld=masked.removed,
                         next=output["next"], done=output["done"])
    try:
        scan, record = _record(key)
    except ServiceUnavailable:
        if key not in index["unreadable"]:
            raise
        result["notice"] = "The host record is unreadable. Choose another saved run."
        return result
    result.update(sightingsLost=record["sightings_not_kept"],
                  sightingsUnreadable=record["sightings_unreadable"],
                  warnings=[redact(note, Known()).text for note in scan.warnings])
    scan.warnings = result["warnings"]
    try:
        facts = _facts(scan)
    except ValueError:
        result["notice"] = "Some saved fields are invalid. Only the recorded output is shown."
        return result

    result.update(hosts=facts.to_json()["hosts"], timeline=_timeline(scan, facts),
                  serviceCount=sum(port.state == "open" for host in facts.hosts
                                   for port in host.ports))
    for host in result["hosts"]:
        host["key"] = host_label(host["key"])
    older = next((row["id"] for row in list(saved.values())[position + 1:]
                  if row["state"] == "done" and scan.targets
                  and row["targets"] == scan.targets and row["engine"] == scan.engine
                  and row["id"] not in index["unreadable"]), None)
    if older:
        previous, _ = _record(older)
        try:
            result.update(_compare(facts, _facts(previous)))
            for finding in result["findings"]:
                finding["host"] = host_label(finding["host"])
        except ValueError:
            result["notice"] = "The earlier record could not be compared."
    return result


def bind(services):
    _open.classify = _classify
    return {"hosts.saved": _open}
