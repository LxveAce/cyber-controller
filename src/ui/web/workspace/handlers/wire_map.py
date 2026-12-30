"""Local coverage of a reviewed map selection or a saved Drive recording."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from flask import abort, current_app, request, session

from src.core.field.observation import Observation
from src.core.field.streams import OBSERVATIONS, TRACK
from src.core.geo.place_join import JoinPolicy, join_places
from src.core.geo.place_privacy import _rows
from src.core.toolkit import coverage_grid, fix_quality

from .wire_place_view import _source
from .wire_trip import _track

_LIMIT = 4096
_MAX_ACCURACY = 25
_RESOLUTION = 0.001


@dataclass
class _Coverage:
    record: str
    layers: dict = field(default_factory=lambda: defaultdict(list))
    skipped: Counter = field(default_factory=Counter)
    gaps: int = 0
    dropped: int = 0
    missing: int = 0
    damaged: int = 0
    withheld: int = 0
    interrupted: bool = False
    trail_points: int = 0
    references: int = 0
    credits: tuple = ()

    def add(self, kind, band, visit, stamp, lat, lon, channel, signal, estimated):
        if not channel:
            self.skipped["missing_channel"] += 1
        elif signal is None:
            self.skipped["missing_signal"] += 1
        elif estimated:
            self.skipped["estimated_signal"] += 1
        else:
            self.layers[kind, band].append(coverage_grid.CoverageSample(
                visit, "survey", stamp, lat, lon, channel, "dBm", signal))

    def result(self):
        # Keep absolute grid indices, visit identities and clock buckets off the screen.
        cells = []
        for (kind, band), samples in self.layers.items():
            grid = coverage_grid.build_grid(tuple(samples), resolution_deg=_RESOLUTION)
            for cell in grid.cells:
                cells.append(dict(layer=kind, band=band, channel=cell.channel, scale=cell.scale,
                                  samples=cell.samples, visits=cell.visits,
                                  meanSignal=cell.mean_signal, coveredBuckets=cell.covered_buckets))
        return dict(kind="localCoverage", record=self.record,
                    grid=dict(resolutionDeg=_RESOLUTION, cells=cells),
                    samples=sum(c["samples"] for c in cells), skipped=dict(self.skipped),
                    trailPoints=self.trail_points, references=self.references, gaps=self.gaps,
                    dropped=self.dropped, missing=self.missing, damaged=self.damaged, withheld=self.withheld,
                    recordingInterrupted=self.interrupted, credits=self.credits)


def _saved(front, saved):
    observations = front.page(saved.id, OBSERVATIONS, 0, _LIMIT + 1)
    track = front.page(saved.id, TRACK, 0, _LIMIT + 1)
    if max(len(observations.rows), len(track.rows)) > _LIMIT:
        abort(413, "Choose a shorter recording for coverage.")
    fixes, _, breaks, damaged = _track(track)
    report = _Coverage(saved.id, gaps=len(breaks), trail_points=len(fixes),
                       dropped=saved.counts.get("dropped", 0), damaged=observations.dropped + damaged,
                       missing=max(0, saved.counts.get("rows", 0) - observations.next_cursor),
                       interrupted=saved.state == "incomplete" or any(
                           part.state != "complete" for part in saved.parts))
    report.withheld = sum(bool(row.get("withheld")) for row in track.rows)
    streams = defaultdict(list)
    for raw in observations.rows:
        if raw.get("withheld"):
            report.withheld += 1
            continue
        try:
            obs = Observation.from_json(raw)
        except ValueError:
            report.damaged += 1
            continue
        if obs.session_id not in (None, saved.id):
            report.withheld += 1
        elif obs.source.family == "board":
            streams[obs.source.id].append(obs)
        elif obs.source.family in {"import", "qm_file"} and obs.lat is not None:
            if (obs.lat, obs.lon) == (0, 0):
                report.skipped["no_position"] += 1
                continue
            report.add(obs.kind, obs.band, saved.id, obs.heard_at, obs.lat, obs.lon,
                       obs.channel, obs.rssi, obs.rssi_estimated)
        else:
            report.skipped["no_fix" if obs.lat is None else "unsupported"] += 1

    reset = any(a.time_s > b.time_s for a, b in zip(fixes, fixes[1:]))
    for stream in streams.values():
        if saved.row_policy == "representative" and not reset:
            stream.sort(key=lambda obs: obs.heard_at)
        samples = tuple(fix_quality.SurveySample(obs.heard_at, "track") for obs in stream)
        placements = fix_quality.join_samples(samples, fixes, offset_s=0, max_accuracy_m=_MAX_ACCURACY)
        for obs, match in zip(stream, placements, strict=True):
            if damaged:
                report.skipped["damaged_track"] += 1
            elif match.fix and match.age_s and match.fix.origin in breaks:
                report.skipped["gap"] += 1
            elif match.reason != "placed":
                report.skipped[match.reason] += 1
            else:
                report.add(obs.kind, obs.band, saved.id, obs.heard_at, match.lat, match.lon,
                           obs.channel, obs.rssi, obs.rssi_estimated)
    return report


def _reviewed(host, call):
    _, source = _source(host, call)
    records = _rows(source.records, frozenset(source.excluded), frozenset(source.credits))
    report = _Coverage("reviewed", dropped=source.dropped,
                       credits=tuple(sorted({p.handling.credit for p in records if p.handling.credit})))
    # Filtering away even one fix can make an older one look current.
    complete = not source.dropped and len(records) == len(source.records)
    tracks = defaultdict(list)
    streams = defaultdict(list)
    for p in records:
        if p.position.state == "withheld":
            report.withheld += 1
            complete = False
            continue
        kind = p.seen["kind"]
        if kind == "reference":
            report.references += 1
        if p.position.role != "receiver":
            continue
        key = p.links.session, p.time.basis
        if kind == "track":
            report.trail_points += 1
            report.gaps += int(p.time.gapBefore)
            tracks[key].append(p)
        elif kind in {"wifi", "ble", "bt", "radio"}:
            streams[key].append(p)

    policy = JoinPolicy(offset_s=0, max_accuracy_m=_MAX_ACCURACY)
    for key, stream in streams.items():
        fixes = tracks[key] if complete and key[0] else ()
        joined = join_places(stream, fixes, policy=policy)
        for p, match in zip(stream, joined.rows, strict=True):
            pos = p.position
            if pos.state in {"no_fix", "no_position"} and fixes:
                pos = match.position
            if pos.state != "placed":
                report.skipped[pos.state] += 1
            elif pos.sure is False or pos.quality == "none":
                report.skipped["untrusted"] += 1
            elif pos.accuracyM is not None and pos.accuracyM > _MAX_ACCURACY:
                report.skipped["poor_accuracy"] += 1
            elif (p.time.observedUtcMs is None or pos.geometry.type != "Point"
                  or not key[0] or p.seen.get("unit") not in (None, "dBm")):
                report.skipped["unsupported"] += 1
            else:
                lon, lat = pos.geometry.coordinates
                report.add(p.seen["kind"], p.seen.get("band"), key[0], p.time.observedUtcMs / 1000,
                           lat, lon, p.seen.get("channel"), p.seen.get("signal"), p.seen.get("estimated"))
    return report


def _classify(call):
    event = request.get_json()
    if (call.scope != "map" or call.access.role != "operator"
            or not call.access.capabilities.get("local")):
        abort(403)
    if (request.headers.get("X-Workspace-Document", session.get("workspace_last")) != call.document_id
            or event["revision"] != call.document.revision):
        abort(409, "Reopen Map to review the current recording.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != snapshot["revision"]:
        abort(409, "The command list changed. Reopen Map.")
    if not re.fullmatch(r"(?:reviewed|[0-9]{8}-[0-9]{6}(?:-[0-9]+)?)?", call.request["record"]):
        abort(400)
    return {"READ"}, set()


def bind(services):
    def coverage(call):
        host = current_app.extensions["cc_places"]
        access = host.access(call.document_id)
        if access.user != call.user or access.revision != call.document.revision:
            abort(403)
        record = call.request["record"]
        try:
            if call.document.objects:
                if not record:
                    return dict(kind="coverageSources", records=["reviewed"])
                if record != "reviewed":
                    abort(403)
                report = _reviewed(host, call)
            else:
                front = services.field.service("survey")
                if front is None:
                    abort(503, "Drive storage is unavailable.")
                saved = {s.id: s for s in front.sessions() if s.state in {"stopped", "incomplete"}}
                if not record:
                    return dict(kind="coverageSources", records=list(saved))
                if record not in saved:
                    abort(403)
                revision = front.revision(record)
                report = _saved(front, saved[record])
                if front.session(record) != saved[record] or front.revision(record) != revision:
                    abort(409, "The recording changed. Reopen Map.")
            result = report.result()
            if host.access(call.document_id) != access:
                abort(403)
            return result
        except (ValueError, OSError, RecursionError):
            abort(409, "Cannot read this recording. Reopen Map.")

    coverage.classify = _classify
    return {"map.coverage": coverage}
