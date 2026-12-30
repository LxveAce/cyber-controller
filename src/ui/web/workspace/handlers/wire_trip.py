"""Match saved board observations to the recording's own position history."""

from collections import defaultdict

from flask import abort, current_app, request, session

from src.core.field.codec import epoch
from src.core.field.geo import TrackPoint
from src.core.field.observation import Observation
from src.core.field.streams import OBSERVATIONS, TRACK
from src.core.toolkit import fix_quality

_MAX_AGE = 5
_MAX_ACCURACY = 25
_MAX_GAP = 30
_LIMIT = 4096


def _classify(call):
    event = request.get_json()
    key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if key != call.document_id or event["revision"] != call.document.revision:
        abort(409, "The recording list changed. Reopen Drive.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != snapshot.get("revision"):
        abort(409, "The command list changed. Reopen Drive.")
    if call.request["record"] not in call.document.objects:
        abort(403, "Choose a recording in this document.")
    return {"READ"}, set()


def _fix(raw, index):
    if raw.get("quality") == "none" or raw.get("withheld"):
        return fix_quality.TimedFix(epoch(raw.get("time_utc")), "track", None, None,
                                    str(index), "none")
    point = TrackPoint.from_json(raw)
    # Drive saves accepted coordinate pairs without a satellite quality field.
    quality = "none" if (point.lat, point.lon) == (0, 0) else raw.get("quality", "2d")
    return fix_quality.TimedFix(point.time_utc, "track", point.lat, point.lon,
                                str(index), quality, point.accuracy_m, raw.get("sure", True))


def _track(page):
    fixes = []
    segments = {}
    breaks = set()
    damaged = page.dropped
    segment = 1
    for index, raw in enumerate(page.rows, 1):
        try:
            fix = _fix(raw, index)
        except (TypeError, ValueError):
            damaged += 1
            continue
        if fixes:
            previous = fixes[-1]
            delta = fix.time_s - previous.time_s
            if (raw.get("gap_before") or raw.get("gapBefore") or delta > _MAX_GAP
                    or raw.get("receiver") != page.rows[index - 2].get("receiver")):
                breaks.add(previous.origin)
            if (delta < 0 or previous.origin in breaks or not previous.sure
                    or previous.quality == "none" or previous.accuracy_m is None
                    or previous.accuracy_m > _MAX_ACCURACY):
                segment += 1
        segments[fix.origin] = segment
        fixes.append(fix)
    # The store cannot locate a torn line in this page. It might supersede any fix.
    return tuple(fixes) if not damaged else (), segments, breaks, damaged


def _reconstruct(front, saved):
    observations = front.page(saved.id, OBSERVATIONS, 0, _LIMIT + 1)
    track = front.page(saved.id, TRACK, 0, _LIMIT + 1)
    fixes, segments, breaks, damaged_track = _track(track)
    streams = defaultdict(list)
    damaged = observations.dropped
    withheld = 0
    for index, raw in enumerate(observations.rows, 1):
        if index > _LIMIT:
            break
        try:
            obs = Observation.from_json(raw)
        except ValueError:
            damaged += 1
            continue
        if obs.source.family != "board" or obs.session_id not in (None, saved.id) or raw.get("withheld"):
            withheld += 1
            continue
        streams[obs.source.id].append((index, obs))

    clock_reset = any(a.time_s > b.time_s for a, b in zip(fixes, fixes[1:]))
    rows = []
    for board, stream in enumerate(streams.values(), 1):
        # Representative recordings store unplaced rows before selected endpoints.
        if saved.row_policy == "representative" and not clock_reset:
            stream.sort(key=lambda pair: pair[1].heard_at)
        samples = tuple(fix_quality.SurveySample(obs.heard_at, "track") for _, obs in stream)
        matches = fix_quality.join_samples(samples, fixes, offset_s=0, max_age_s=_MAX_AGE,
                                           max_accuracy_m=_MAX_ACCURACY, max_gap_s=_MAX_GAP)
        for (index, obs), match in zip(stream, matches, strict=True):
            fix = match.fix
            reason = match.reason
            if damaged_track:
                reason = "damaged_track"
            elif fix and match.age_s and fix.origin in breaks:
                reason = "gap"
            elif len(track.rows) > _LIMIT and fix is fixes[-1]:
                reason = "track_limit"
            placed = reason == "placed"
            rows.append(dict(row=index, board=board, kind=obs.kind, heard=obs.heard_at,
                             reason=reason, age=match.age_s, accuracy=fix.accuracy_m if fix else None,
                             segment=segments[fix.origin] if placed else None,
                             lat=match.lat if placed else None, lon=match.lon if placed else None))
    rows.sort(key=lambda row: row["row"])
    placed = sum(row["reason"] == "placed" for row in rows)
    truncated = len(observations.rows) > _LIMIT or len(track.rows) > _LIMIT
    missing = (0 if len(observations.rows) > _LIMIT else
               max(0, saved.counts.get("rows", 0) - observations.next_cursor))
    dropped = saved.counts.get("dropped", 0)
    interrupted = saved.state == "incomplete" or any(p.state != "complete" for p in saved.parts)
    partial = any((interrupted, truncated, dropped, damaged, damaged_track, withheld, missing,
                   len(set(segments.values())) > 1, placed < len(rows)))
    return dict(kind="savedPositions", record=saved.id, rows=rows, boards=len(streams),
                placed=placed, unplaced=len(rows) - placed, gaps=len(breaks), partial=partial,
                recordingInterrupted=interrupted, dropped=dropped, damaged=damaged, missing=missing,
                damagedTrack=damaged_track, withheld=withheld, truncated=truncated,
                maxAge=_MAX_AGE, maxAccuracy=_MAX_ACCURACY)


def bind(services):
    def positions(call):
        front = services.field.service("survey")
        if front is None:
            abort(503, "Drive storage is unavailable.")
        try:
            saved = front.session(call.request["record"])
            if saved.state not in ("stopped", "incomplete"):
                abort(409, "Choose a saved recording.")
            return _reconstruct(front, saved)
        except (OSError, ValueError, RecursionError):
            abort(409, "Cannot read the saved recording. Reopen Drive.")

    positions.classify = _classify
    return {"drive.positions": positions}
