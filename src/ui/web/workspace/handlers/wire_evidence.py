"""Read saved reports separately from the notices they contributed to."""

import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from flask import abort, current_app, g, request, session

from src.core import local_paths
from src.core.alerts.categories import load_categories, maker_evidence
from src.core.alerts.classify import classify_ble, classify_wifi
from src.core.alerts.evidence_log import read_jsonl
from src.core.drive.recorder import drive_evidence
from src.core.field import files
from src.core.field.alert import Alert
from src.core.field.observation import Observation
from src.core.toolkit.event_review import build_event_review
from src.core.toolkit.reference_index import ReferenceEntry, ReferenceIndex

from ..kit.registry import _unique_keys

_LIMIT = 1000
_INCIDENTS = {
    "eviltwin": "Possible network conflict",
    "deauth": "Disconnect frames",
    "burst": "Bluetooth advertisement burst",
}
_FRAMES = ("Disconnect frames observed", "Conflicting access point observed",
           "Pwnagotchi frame signature", "Pwnagotchi beacon marker", "Drone frame reported",
           "Remote ID vendor frame", "Decoded Remote ID broadcast")


def _classify(call):
    event = request.get_json()
    key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if key != call.document_id or event["revision"] != call.document.revision:
        abort(409, "The document changed. Reopen Evidence.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != snapshot.get("revision"):
        abort(409, "The command list changed. Reopen Evidence.")
    if not call.request["record"] or call.request["order"] not in ("recent", "signal", "priority"):
        abort(400, "Choose a listed order.")
    if call.command["id"] == "evidence.exportHistory":
        if not re.fullmatch("[0-9a-f]{64}", call.request["proof"]):
            abort(400, "Review the evidence before exporting.")
        return {"SHARES", "WRITES"}, set()
    return {"READ"}, set()


def _references(store, saved, gaps):
    """Only index a catalogue listed in this recording, with its original digest."""
    entries = []
    for source in saved.files:
        if source.name != "references.json":
            continue
        try:
            if source.bytes > 256 * 1024:
                raise ValueError
            data = store.read_file(saved.id, "originals", source.name)
            if len(data) != source.bytes or sha256(data).hexdigest() != source.sha256:
                raise ValueError
            records = json.loads(data, object_pairs_hook=_unique_keys)
            if not isinstance(records, list) or len(records) > 250:
                raise ValueError
        except (OSError, ValueError, RecursionError):
            gaps["brokenReferences"] += 1
            continue
        for item in records:
            try:
                if not isinstance(item, dict):
                    raise ValueError
                if item.get("evidence_date") is not None:
                    item["evidence_date"] = date.fromisoformat(item["evidence_date"])
                if "prerequisites" in item:
                    if not isinstance(item["prerequisites"], list):
                        raise ValueError
                    item["prerequisites"] = tuple(item["prerequisites"])
                entries.append(ReferenceEntry(**item))
            except (TypeError, ValueError):
                gaps["brokenReferences"] += 1
    if not entries:
        return []
    matches = ReferenceIndex(entries).search("", as_of=datetime.now(UTC).date(), max_age_days=365)
    return [dict(kind=m.entry.kind, support=m.entry.support, issues=list(m.issues),
                 date=m.entry.evidence_date.isoformat() if m.entry.evidence_date else None)
            for m in matches]


def _reports(store, saved, gaps):
    log = drive_evidence(store, saved.id)
    if not log._size():
        return []
    reports = []
    # entries() skips damaged lines silently. Count them and honor withholding before decoding.
    with log.path.open("rb") as stream:
        for index in range(_LIMIT + 1):
            line = stream.readline(65539)
            if not line:
                break
            if index == _LIMIT or len(line) > 65538:
                gaps["truncated"].append("reports")
                break
            try:
                if not line.endswith(b"\n"):
                    raise ValueError
                raw = line.decode("utf-8")
                row = json.loads(raw, object_pairs_hook=_unique_keys)
                if not isinstance(row, dict):
                    raise ValueError
                if row.get("withheld") or row.get("session_id") != saved.id:
                    gaps["withheld"] += 1
                    continue
                alert, = read_jsonl(raw)
                reports.append(alert)
            except (ValueError, RecursionError):
                gaps["damaged"] += 1
    return reports


def _stream(store, saved, stream, record, gaps):
    page = store.read(saved.id, stream, 0, _LIMIT + 1)
    gaps["damaged"] += page.dropped
    if len(page.rows) > _LIMIT:
        gaps["truncated"].append(stream)
    for row in page.rows[:_LIMIT]:
        if row.get("withheld") or row.get("session_id") not in (None, saved.id):
            gaps["withheld"] += 1
            continue
        try:
            yield record.from_json(row)
        except ValueError:
            gaps["damaged"] += 1


def _observation(obs, categories):
    wifi = obs.kind == "wifi"
    matches = classify_wifi(obs) if wifi else classify_ble(obs)
    hit = matches[0] if matches else None
    maker = maker_evidence(obs.address if wifi or obs.address_type == "public" else None)
    clue = maker.outcome
    if maker.registration:
        clue += " · " + maker.registration.source + " · " + maker.registration.organization
    ambiguous = maker.outcome == "ambiguous" or bool(
        hit and maker.category and maker.category != hit.category)
    assessment = "Ambiguous" if ambiguous else "Possible match" if hit else "Unknown"
    reason = hit.evidence if hit else "No supported classification"
    if maker.registration and reason.startswith(maker.registration.source):
        reason = "Maker registration only · Device and activity unverified"
    if obs.kind == "ble" and obs.advertisement_hex is None:
        assessment += " · Partial report"
    return dict(kind="Network" if wifi else "Bluetooth", radio=obs.kind,
                category=hit.label if hit else "Unknown", grade=hit.confidence if hit else "none",
                reason=reason, assessment=assessment, maker=clue, channel=obs.channel,
                frequency=obs.frequency_mhz, signal=obs.rssi, estimated=obs.rssi_estimated,
                sources=[obs.source.family], time=obs.heard_at, count=1,
                priority=categories[hit.category]["priority"] if hit else 0,
                flagged=bool(hit))


def _alert(alert, categories, networks, kind, event=None):
    incident = alert.incident or alert.category
    label = _INCIDENTS.get(incident, categories[alert.category]["label"])
    reason = "Saved classification · Cause and intent unknown"
    if event:
        kind = event.source + " report"
        reason = "External detector · " + event.clock
    elif alert.transport == "drone-mesh" and kind == "Report":
        kind = "Drone detector report"
        reason = "Detector board · host receipt · Identity and position self-reported"
    elif alert.transport == "wifi" and any(s.startswith(_FRAMES) for s in alert.evidence):
        kind += " · Frame"
        reason = "Reported frame · Sender, cause and intent unknown"
        if any(s.endswith("; no payload") for s in alert.evidence):
            reason += " · Payload unavailable"
    if alert.key == "flood:" + alert.category:
        kind = "Category summary"
        reason = "New devices in one minute"
        if alert.count == 16:
            reason += " · Notices muted for five minutes"
    if alert.category == "lorawan" and re.fullmatch("[0-9A-Fa-f]{6}", alert.key):
        network = networks.setdefault(alert.key.upper(), len(networks) + 1)
        reason = f"Network {network} · Estimated from reported LoRaWAN allocation"
        if any("ambiguous allocation" in s for s in alert.evidence):
            reason += " · Ambiguous"
    if "Possible co-travel; identity and intent unknown" in alert.evidence:
        reason = "Possible co-travel · Identity and intent unknown"
    return dict(kind=kind, radio=alert.transport, category=label, grade=alert.confidence,
                reason=reason, signal=alert.rssi_peak, sources=[s.family for s in alert.sources],
                time=alert.time_utc if event else alert.last_seen, first=alert.first_seen, count=alert.count,
                priority=alert.priority, flagged=alert.confidence != "none", state=alert.state)


def _survey_warning(state):
    return bool(state["lost"] or state["unread"]
                or any(row["state"] in ("refused", "lost") for row in state["inputs"]))


def _review(services, call):
    criteria = {key: call.request[key] for key in ("record", "flagged", "order")}
    record = criteria["record"]
    library = services.document(call.user, "library", {})
    if library is None:
        abort(403)
    store = services.field.service("drive_store")
    if store is None:
        abort(503, "Local storage unavailable.")
    allowed = set(library.objects)
    saved = {s.id: s for s in store.list() if s.id in allowed and s.state in ("stopped", "incomplete")}
    if record == "latest":
        record = next(iter(saved), "")
    if record not in saved and record not in ("recent", "survey", ""):
        abort(403, "Choose an available recording.")
    gaps = dict(damaged=0, withheld=0, brokenReferences=0, truncated=[], dropped=None, candidateDrops=None,
                missedWrites=None, historyDropped=None, delayed=None, suppressed=None,
                storageWarning=False, interrupted=False, unknownReports=0)
    reports, notices, rows, references = [], [], [], []
    categories = {item["key"]: item for item in load_categories()}
    if record in saved:
        recording = saved[record]
        gaps.update(dropped=recording.counts.get("dropped"),
                    candidateDrops=recording.counts.get("alert_dropped"),
                    delayed=recording.counts.get("alert_delayed"),
                    suppressed=recording.counts.get("alert_suppressed"),
                    interrupted=recording.state == "incomplete" or any(
                        p.state != "complete" for p in recording.parts),
                    storageWarning=any(w.code == "storage" for w in recording.warnings))
        reports = _reports(store, recording, gaps)
        revisions = _stream(store, recording, "alerts", Alert, gaps)
        notices = list({a.id: a for a in revisions}.values())
        for obs in _stream(store, recording, "observations", Observation, gaps):
            rows.append(_observation(obs, categories))
        references = _references(store, recording, gaps)
    elif record == "recent":
        watch = services.field.service("alert_watch")
        if watch is None:
            abort(503, "Drive history unavailable.")
        page = watch.feed()
        state = watch.status()
        gaps.update(candidateDrops=state["dropped"], historyDropped=page.dropped,
                    delayed=state["delayed"], suppressed=state["suppressed"],
                    missedWrites=state["evidence_missed"])
        notices = [Alert.from_json(row) for row in page.rows]
    elif record == "survey":
        survey = services.field.service("recon")
        if survey is None:
            abort(503, "Survey history unavailable.")
        state = survey.state()
        gaps.update(historyDropped=state["history_dropped"], writeErrors=state["log_errors"],
                    surveyWarning=_survey_warning(state))
        notices = [Alert.from_json(row) for row in state["history"]]

    networks = {}
    detectors = [a for a in reports if a.transport == "dragon" and a.category in categories]
    review = build_event_review(dragon_alerts=detectors)
    events = iter(review.search())
    gaps["events"] = [list(gap) for gap in review.gaps]
    gaps["silenced"] = sum(a.state == "silenced" and not a.key.startswith("flood:") for a in notices)
    for group, title in ((reports, "Report"), (notices, "Notice")):
        for alert in group:
            if alert.category not in categories:
                gaps["unknownReports"] += 1
                continue
            event = next(events) if group is reports and alert.transport == "dragon" else None
            rows.append(_alert(alert, categories, networks, title, event))
    total = len(rows)
    if criteria["flagged"]:
        rows = [row for row in rows if row["flagged"]]
    order = {"recent": "time", "signal": "signal", "priority": "priority"}[criteria["order"]]
    rows.sort(key=lambda r: (r[order] is not None, r[order], r["time"]), reverse=True)
    return dict(kind="evidenceHistory", selection=criteria, recording=record,
                recordings=list(saved), total=total, shown=len(rows), gaps=gaps,
                withheldFields=["names", "addresses", "locations", "source IDs", "report text"],
                history=dict(rows=rows, references=references))


def _export_bytes(result):
    fields = ("kind", "radio", "category", "grade", "signal", "estimated", "sources",
              "time", "first", "count", "priority", "flagged", "state", "assessment")
    rows = [{key: row[key] for key in fields if key in row} for row in result["history"]["rows"]]
    payload = dict(version=1, rows=rows, total=result["total"], gaps=result["gaps"],
                   flaggedOnly=result["selection"]["flagged"], order=result["selection"]["order"],
                   withheld=result["withheldFields"] + ["recording IDs", "maker clues", "references"],
                   uncertainty="Identity, cause and intent are unverified.")
    return (json.dumps(payload, sort_keys=True, allow_nan=False) + "\n").encode()


def _proof(result):
    selected = {k: v for k, v in result.items() if k != "recordings"}
    return sha256(json.dumps(selected, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _folder(store):
    folder = store.root / "evidence-exports"
    if (not local_paths.is_local_path(str(folder), folder=True)
            or any(p.is_symlink() or p.is_junction() for p in (store.root, folder))
            or (folder.exists() and not folder.is_dir())):
        abort(409, "Choose local Drive storage without links.")
    return folder


@dataclass(frozen=True)
class _Export:
    target: Path
    data: bytes
    count: int
    subjects: tuple[str, ...]


def bind(services):
    def history(call):
        result = _review(services, call)
        result["proof"] = _proof(result) if result["shown"] else None
        return result

    def subjects(call):
        result = history(call)
        if result["proof"] != call.request["proof"]:
            abort(409, "The evidence changed. Review the current entries before exporting.")
        store = services.field.service("drive_store")
        folder = _folder(store)
        data = _export_bytes(result)
        target = folder / ("evidence-" + sha256(data).hexdigest()[:20] + ".json")
        if target.is_symlink() or target.is_junction() or target.exists():
            abort(409, "This export already exists. No file was replaced.")
        identities = (result["recording"], result["proof"], sha256(str(target).encode()).hexdigest(),
                      sha256(data).hexdigest())
        g.evidence_export = _Export(target, data, result["shown"], identities)
        return identities

    def review(call):
        plan = g.evidence_export
        return (f"Save {plan.count} entries from {call.subjects[0]} as private JSON in Drive storage, "
                f"evidence-exports/{plan.target.name}.\n"
                "Includes times, categories, source types, signal levels, counts and gaps. "
                "Names, addresses, locations, IDs and report text are omitted. No upload.")

    def save(call):
        plan = g.evidence_export
        target = plan.target
        if call.subjects != plan.subjects or _folder(services.field.service("drive_store")) != target.parent:
            abort(409, "The export changed. Review the evidence again.")
        stage = target.with_name(uuid4().hex + ".part")
        try:
            files.atomic_write_private(stage, plan.data)
            try:
                files.promote(stage, target)
            except FileExistsError:
                files.remove_file(stage, reason="Discard the unpublished evidence export")
                raise
        except FileExistsError:
            abort(409, "The destination is occupied. Review the export again.")
        return dict(kind="evidenceExport", file=target.name, folder=target.parent.name,
                    rows=plan.count, bytes=len(plan.data), sha256=sha256(plan.data).hexdigest())

    history.classify = save.classify = _classify
    save.subjects = subjects
    save.review = review
    return {"evidence.history": history, "evidence.exportHistory": save}
