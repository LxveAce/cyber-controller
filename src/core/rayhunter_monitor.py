"""Read-only client for an already-running Rayhunter daemon (EFF, on the Orbic RC400L). Keep
transport freshness, recording state and analysis warnings separate. Installation,
configuration, recording, deletion and GPS injection belong elsewhere.

EFForg/rayhunter v0.13.0 reports disk_stats, memory_stats, runtime_metadata (version, OS and
architecture) and optional battery_status in system-stats. There is no CPU field.
qmdl-manifest lists entries and a nullable current_entry for active recording, with name,
times, QMDL size, stop reason and GPS mode. In analysis, running is one nullable reanalysis
name. queued and finished are name arrays.

Analysis reports use NDJSON metadata followed by packet or skipped rows. Count Informational,
Low, Medium and High events from rows and flag malformed lines.

"no warnings observed in the available report" is fine; "safe" / "no IMSI catcher" /
identifying an operator is NOT. A running daemon or successful install alone does not
establish useful capture — a missing SIM, stalled traffic, or stopped recording must not look
healthy just because a request succeeded. Unknown values stay unknown (never a fabricated
0/epoch). Device replies are untrusted: every read is bounded (total bytes, per-line bytes,
event count) and schema-checked. Flash/serial and hardware freshness are not established by
this module.
"""

from __future__ import annotations

import hashlib
import html
import ipaddress
import json
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

# Severity levels in ascending order (upstream v0.12 analysis rows). "Informational" is NOT a warning.
LEVELS = ("Informational", "Low", "Medium", "High")
_WARNING_LEVELS = ("Low", "Medium", "High")

# Bound every read so an oversized device reply cannot exhaust memory or hang the UI.
DEFAULT_MAX_REPORT_BYTES = 8 * 1024 * 1024   # 8 MiB per report
DEFAULT_MAX_LINE_BYTES = 256 * 1024          # 256 KiB per NDJSON line
DEFAULT_MAX_EVENTS = 20_000                  # retained events cap

#: The normalized report version this adapter understands (v0.13.0 `REPORT_VERSION`).
SUPPORTED_REPORT_VERSION = 2

#: Where the Orbic can be: a private network, or a link-local one. Python's is_private also
#: takes documentation and reserved blocks, so the networks are named.
_DEVICE_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"))


def address_refusal(admin_ip: object) -> Optional[str]:
    """Why *admin_ip* is not the address of a device on a local network, in words a page can
    show, or None when it is one. The server fetches from this address and hands it to the
    installer with the admin password, so this computer and the internet are refused."""
    from src.core.backends import adb_backend
    if not isinstance(admin_ip, str) or not adb_backend._valid_ipv4(admin_ip):
        return "admin_ip must be an IPv4 address written plainly, such as 192.168.1.1"
    address = ipaddress.IPv4Address(admin_ip)
    if address.is_loopback:
        return f"{admin_ip} is this computer, not the Orbic"
    if address.is_unspecified:
        return f"{admin_ip} is no address"
    if address.is_multicast:
        return f"{admin_ip} names a group of devices, not the Orbic"
    if not any(address in net for net in _DEVICE_NETS):
        return (f"{admin_ip} is not on a local network: the Orbic is reached at a private "
                "address such as 192.168.1.1")
    return None


def parse_analysis_report(
    data: bytes,
    *,
    max_bytes: int = DEFAULT_MAX_REPORT_BYTES,
    max_line_bytes: int = DEFAULT_MAX_LINE_BYTES,
    max_events: int = DEFAULT_MAX_EVENTS,
    pre_truncated: bool = False,
) -> Dict[str, Any]:
    """Parse v0.12.0 report version 2 NDJSON without I/O. ReportMetadata supplies report_version
    and analyzers. AnalysisRow has packet_timestamp, skipped_message_reason and positional
    events. Match events[i] to analyzers[i]. Accept string or legacy object event_type.

    Set complete=False and join reasons in coverage for byte, line or event truncation,
    malformed or oversized lines, unsupported versions and unknown severity. pre_truncated
    signals a short fetch. Count bad lines without raising or inventing events so partial
    input cannot imply zero warnings.
    """
    counts_by_level: Dict[str, int] = {lvl: 0 for lvl in LEVELS}
    events: List[Dict[str, Any]] = []
    metadata: Optional[Dict[str, Any]] = None
    analyzer_names: List[Optional[str]] = []
    malformed = oversized = skipped = total_rows = 0
    losses: set = set()
    if pre_truncated:
        losses.add("truncated-before-parse")

    if len(data) > max_bytes:
        data = data[:max_bytes]
        losses.add("truncated-bytes")

    for raw_line in data.split(b"\n"):
        line = raw_line.strip()
        if not line:
            continue
        if len(line) > max_line_bytes:
            oversized += 1
            losses.add("oversized-line")
            continue
        try:
            obj = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            malformed += 1
            losses.add("malformed-line")
            continue
        if not isinstance(obj, dict):
            malformed += 1
            losses.add("malformed-line")
            continue
        # Count each metadata error separately. Event positions need an analyzer list and a
        # supported report version to be meaningful.
        if metadata is None and _looks_like_metadata(obj):
            metadata = obj
            rv = obj.get("report_version")
            if rv is None:
                losses.add("missing-report-version")
            elif rv != SUPPORTED_REPORT_VERSION:
                losses.add("unsupported-report-version")
            an = obj.get("analyzers")
            if isinstance(an, list):
                analyzer_names = [_analyzer_name(a) for a in an]
            else:
                losses.add("malformed-metadata")   # analyzers absent / not a list -> unusable metadata
            continue
        total_rows += 1
        reason = obj.get("skipped_message_reason")
        was_skipped = isinstance(reason, str) and bool(reason)
        skipped += was_skipped
        if was_skipped and obj.get("events") is None:
            continue
        # Since v0.13.0 an analyzer can warn on a packet that was skipped.
        ts = obj.get("packet_timestamp")   # optional; a missing timestamp stays None, never epoch
        raw_events = obj.get("events")
        if not isinstance(raw_events, list):
            # Empty lists and null slots are valid. Missing or malformed events cannot
            # establish zero warnings.
            losses.add("malformed-row")
            continue
        truncated = False
        for i, ev in enumerate(raw_events):
            if ev is None:
                continue  # No event from this analyzer.
            if not isinstance(ev, dict):
                # Only null may stand in for a missing event. Other non-objects make coverage
                # incomplete.
                losses.add("malformed-event")
                continue
            if len(events) >= max_events:
                losses.add("truncated-events")
                truncated = True
                break
            level = _event_level(ev.get("event_type"))
            if level in counts_by_level:
                counts_by_level[level] += 1
            else:
                # Unknown or malformed severity makes the warning count unreliable.
                losses.add("unknown-severity")
            analyzer = analyzer_names[i] if i < len(analyzer_names) else None
            events.append({
                "level": level,
                "timestamp": ts,
                "analyzer": analyzer,
                "message": ev.get("message") if isinstance(ev.get("message"), str) else None,
            })
        if truncated:
            break

    if metadata is None:
        # Without metadata the version and analyzer identities are unknown.
        losses.add("missing-metadata")

    warnings = sum(counts_by_level[lvl] for lvl in _WARNING_LEVELS)
    complete = not losses
    return {
        "metadata": metadata,
        "report_version": metadata.get("report_version") if isinstance(metadata, dict) else None,
        "analyzers": analyzer_names,
        "counts": {
            "by_level": counts_by_level,
            "warnings": warnings,
            "informational": counts_by_level["Informational"],
            "skipped": skipped,
            "events": len(events),
        },
        "events": events,
        "complete": complete,
        "coverage": "complete" if complete else ",".join(sorted(losses)),
        "malformed_lines": malformed,
        "oversized_lines": oversized,
        "total_rows": total_rows,
    }


def _looks_like_metadata(obj: Dict[str, Any]) -> bool:
    """A ReportMetadata line carries ``analyzers`` / ``report_version`` and NONE of the row fields."""
    keys = set(obj.keys())
    return bool(keys & {"analyzers", "report_version"}) and not (
        keys & {"events", "packet_timestamp", "skipped_message_reason"})


def _event_level(event_type: Any) -> Optional[str]:
    """Read event_type as a v2 string or legacy object (Informational or QualitativeWarning with
    severity). Return None for unknown levels.
    """
    if isinstance(event_type, str):
        return event_type
    if isinstance(event_type, dict):
        if event_type.get("type") == "Informational":
            return "Informational"
        sev = event_type.get("severity")
        return sev if isinstance(sev, str) else None
    return None


def _analyzer_name(a: Any) -> Optional[str]:
    if isinstance(a, str):
        return a
    if isinstance(a, dict):
        name = a.get("name")
        return name if isinstance(name, str) else None
    return None


# adb_backend validates addresses, refuses redirects and limits response sizes. Leave unknown
# values unset on failure.

def build_snapshot(
    system_stats: Optional[Dict[str, Any]],
    manifest: Optional[Dict[str, Any]],
    analysis: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Combine three endpoint results without I/O. Treat missing or non-dict replies as unknown
    so failed requests cannot imply healthy status or trigger .get on invalid input.
    """
    system_stats = system_stats if isinstance(system_stats, dict) else None
    manifest = manifest if isinstance(manifest, dict) else None
    analysis = analysis if isinstance(analysis, dict) else None
    rt = (system_stats or {}).get("runtime_metadata") or {}
    version = rt.get("rayhunter_version") if isinstance(rt, dict) else None

    current = (manifest or {}).get("current_entry") if isinstance(manifest, dict) else None
    recording_name = None
    recording = "unknown"
    if manifest is not None:
        recording = "recording" if current else "stopped"
        if isinstance(current, dict):
            recording_name = current.get("name")

    running_reanalysis = None
    if isinstance(analysis, dict):
        running_reanalysis = analysis.get("running")  # One nullable name.

    return {
        "transport": "ok" if system_stats is not None else "unreachable",
        "version": version,
        "recording": recording,               # recording | stopped | unknown
        "recording_name": recording_name,
        "reanalysis_running": running_reanalysis,
        "battery": (system_stats or {}).get("battery_status") if isinstance(system_stats, dict) else None,
        "disk": (system_stats or {}).get("disk_stats") if isinstance(system_stats, dict) else None,
        "memory": (system_stats or {}).get("memory_stats") if isinstance(system_stats, dict) else None,
        # Only a parsed report can supply warning counts. A snapshot cannot rule out an IMSI
        # catcher.
        "note": "Read-only. A reachable daemon does not prove useful capture; needs a SIM + live traffic.",
    }


def fetch_json(admin_ip: str, path: str, *, timeout: float = 6.0,
               max_bytes: int = DEFAULT_MAX_REPORT_BYTES,
               getter: Optional[Callable] = None) -> Optional[Any]:
    """Fetch a bounded JSON reply from a validated local device and an allowed read path. Never
    follow redirects or forward CC credentials. Return None on any failure, including
    non-200, oversized or malformed replies. Tests may supply getter.
    """
    from src.core.backends import adb_backend
    if address_refusal(admin_ip) is not None:
        return None
    if path not in _ALLOWED_PATHS:
        return None
    get = getter or adb_backend.requests.get
    url = "http://" + admin_ip + ":8080" + path
    try:
        r = get(url, timeout=timeout, allow_redirects=False, stream=True)
        if getattr(r, "status_code", None) != 200:
            _safe_close(r)
            return None
        body = r.raw.read(max_bytes + 1, decode_content=True)
        _safe_close(r)
        if len(body) > max_bytes:
            return None
        obj = json.loads(body.decode("utf-8"))
        # Reject non-object replies from the device.
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001 — any failure is a None snapshot input, never a raise
        _safe_close(locals().get("r"))
        return None


def read_live(admin_ip: str) -> Tuple[Optional[Dict], Optional[Dict], Optional[Dict]]:
    """The device's stats, recording manifest and analysis state, None for each that failed."""
    return (fetch_json(admin_ip, "/api/system-stats"), fetch_json(admin_ip, "/api/qmdl-manifest"),
            fetch_json(admin_ip, "/api/analysis"))


#: Restrict the read-only client to these paths. Never accept arbitrary URLs.
_ALLOWED_PATHS = frozenset({"/api/system-stats", "/api/qmdl-manifest", "/api/analysis"})


def _safe_close(r: Any) -> None:
    try:
        if r is not None:
            r.close()
    except Exception:  # noqa: BLE001
        pass


# Require one path segment listed in the manifest so a report name cannot redirect a read to
# another file.

#: A report name must be a single, safe path segment: alnum / dash / underscore / dot, no ".." run.
_REPORT_NAME_OK = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")

#: Events are heuristic observations. This wording is embedded verbatim in every export.
EXPORT_DISCLAIMER = (
    "These are heuristic observations from Rayhunter's analyzers. They are NOT proof of an IMSI "
    "catcher / cell-site simulator, and do NOT identify an operator. False positives are expected. "
    "A reachable daemon is not proof of useful capture. A live snapshot is not a finalized capture."
)


def _valid_report_name(name: str) -> bool:
    if not name or len(name) > 128 or ".." in name:
        return False
    return all(c in _REPORT_NAME_OK for c in name)


def recordings(manifest: Any) -> List[Tuple[Dict[str, Any], bool]]:
    """The manifest entries whose report can be asked for, newest first, each with whether it is
    still being recorded. The manifest lists the oldest first."""
    if not isinstance(manifest, dict):
        return []
    entries = manifest.get("entries")
    listed = [(entry, False) for entry in reversed(entries)] if isinstance(entries, list) else []
    found: Dict[str, Tuple[Dict[str, Any], bool]] = {}
    for entry, live in [(manifest.get("current_entry"), True), *listed]:
        name = entry.get("name") if isinstance(entry, dict) else None
        if isinstance(name, str) and _valid_report_name(name):
            found.setdefault(name, (entry, live))
    return list(found.values())


def _name_in_manifest(name: str, manifest: Dict[str, Any]) -> bool:
    """Require a manifest entry or current entry. A valid spelling alone must never authorize a
    report fetch.
    """
    return any(entry["name"] == name for entry, _live in recordings(manifest))


def _fetch_bytes(admin_ip: str, path: str, *, timeout: float, max_bytes: int,
                 getter: Optional[Callable]) -> Optional[bytes]:
    from src.core.backends import adb_backend
    if address_refusal(admin_ip) is not None:
        return None
    get = getter or adb_backend.requests.get
    url = "http://" + admin_ip + ":8080" + path
    r = None
    try:
        r = get(url, timeout=timeout, allow_redirects=False, stream=True)
        if getattr(r, "status_code", None) != 200:
            return None
        # Keep the extra byte so the parser detects overflow. Truncating here could hide
        # warnings while making the report look complete.
        return r.raw.read(max_bytes + 1, decode_content=True)
    except Exception:  # noqa: BLE001
        return None
    finally:
        _safe_close(r)


def fetch_report(admin_ip: str, name: str, *, manifest: Optional[Dict[str, Any]] = None,
                 timeout: float = 8.0, max_bytes: int = DEFAULT_MAX_REPORT_BYTES,
                 getter: Optional[Callable] = None) -> Optional[Dict[str, Any]]:
    """Fetch + parse ONE analysis report by name. The name must be a safe single path segment AND (if a
    manifest is given) an actual entry in it. Returns the parsed summary, or None. Never raises."""
    if not _valid_report_name(name):
        return None
    if manifest is not None and not _name_in_manifest(name, manifest):
        return None
    raw = _fetch_bytes(admin_ip, "/api/analysis-report/" + name,
                       timeout=timeout, max_bytes=max_bytes, getter=getter)
    if raw is None:
        return None
    return parse_analysis_report(raw, max_bytes=max_bytes)


#: Why a report can still change, as the loss that then marks its coverage.
RECORDING, REBUILDING = "recording-active", "analysis-active"
CHANGED, UNPROVEN = "analysis-changed", "analysis-unknown"


def _names(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(name, str) for name in value)


def _analysis(admin_ip: str, name: str) -> Tuple[Optional[str], int]:
    """Why the device's analysis state leaves this report unproven, and how often it lists the
    recording as finished. It lists each once from its start or from the recording's end, and once
    more for every new analysis."""
    state = fetch_json(admin_ip, "/api/analysis") or {}
    queued, finished, running = state.get("queued"), state.get("finished"), state.get("running", "")
    if not (_names(queued) and _names(finished)
            and (running is None or (isinstance(running, str) and running))):
        return UNPROVEN, 0
    if name == running or name in queued:
        return REBUILDING, 0
    times = finished.count(name)
    return (None if times else UNPROVEN), times


def read_report(admin_ip: str, name: str, manifest: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """``fetch_report``, incomplete unless it is all of one finished analysis, with the reason under
    ``unsettled``. A new analysis empties the file and fills it again, and the device serves what
    is there, so the state is read on both sides of the report."""
    current = manifest.get("current_entry", "") if isinstance(manifest, dict) else ""
    loss, before = None, 0
    if any(entry["name"] == name and live for entry, live in recordings(manifest)):
        loss = RECORDING
    elif current is not None and not isinstance(current, dict):
        loss = UNPROVEN
    else:
        loss, before = _analysis(admin_ip, name)
    parsed = fetch_report(admin_ip, name, manifest=manifest)
    if parsed is None:
        return None
    if not loss:
        loss, after = _analysis(admin_ip, name)
        if not loss and after != before:
            loss = CHANGED
    parsed["unsettled"] = loss
    if loss:
        known = [] if parsed["complete"] else parsed["coverage"].split(",")
        parsed.update(complete=False, coverage=",".join(sorted([loss, *known])))
    return parsed


def build_report_export(snapshot: Dict[str, Any], parsed: Dict[str, Any], *, cc_version: str,
                        exported_at: str, selected_recording: Optional[str] = None,
                        capture_interval: Optional[str] = None,
                        include_detailed: bool = False) -> Dict[str, Any]:
    """Render escaped, self-contained HTML and JSON from one snapshot. By default omit precise
    GPS, IP and device identifiers and raw event messages that might identify someone. Only
    explicit local include_detailed=True includes raw messages. Mark events heuristic with
    EXPORT_DISCLAIMER and retain partial coverage and unknowns. The JSON SHA-256 supports
    reproducibility without authenticating radio origin. The caller supplies exported_at and
    cc_version for deterministic output.
    """
    counts = parsed.get("counts", {})
    events_out = []
    for ev in parsed.get("events", []):
        row = {
            "level": ev.get("level"),
            "timestamp": ev.get("timestamp"),      # unknown stays None, never epoch
            "analyzer": ev.get("analyzer"),
        }
        if include_detailed:
            row["message"] = ev.get("message")
        else:
            row["message_redacted"] = ev.get("message") is not None
        events_out.append(row)

    meta = parsed.get("metadata") or {}
    payload = {
        "kind": "cyber-controller-rayhunter-export",
        "cc_version": cc_version,
        "rayhunter_version": snapshot.get("version"),
        "exported_at": exported_at,
        "selected_recording": selected_recording,
        "capture_interval": capture_interval,
        "transport": snapshot.get("transport"),
        "recording": snapshot.get("recording"),
        "report_version": meta.get("report_version") if isinstance(meta, dict) else None,
        "analyzers": meta.get("analyzers") if isinstance(meta, dict) else None,
        "counts": counts,
        "coverage": parsed.get("coverage"),
        "complete": parsed.get("complete"),
        "malformed_lines": parsed.get("malformed_lines"),
        "oversized_lines": parsed.get("oversized_lines"),
        "detailed_evidence_included": bool(include_detailed),
        "disclaimer": EXPORT_DISCLAIMER,
        "events": events_out,
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    payload["digest_sha256"] = digest
    return {"json": payload, "digest": digest, "html": _render_export_html(payload)}


def export_report(admin_ip: str, name: str, parsed: Dict[str, Any], manifest: Optional[Dict],
                  *, detailed: bool = False) -> Dict[str, Any]:
    """Export one fetched report beside the device's stats at this moment."""
    from src.version import __version__
    snapshot = build_snapshot(fetch_json(admin_ip, "/api/system-stats"), manifest, None)
    return build_report_export(
        snapshot, parsed, cc_version=__version__, selected_recording=name, include_detailed=detailed,
        exported_at=datetime.now(timezone.utc).isoformat())


def _render_export_html(p: Dict[str, Any]) -> str:
    """Render the export payload to a self-contained HTML doc, ESCAPING every dynamic field (device text
    is untrusted). No external assets, no scripts."""
    def e(v: Any) -> str:
        return html.escape("" if v is None else str(v))

    c = p.get("counts", {}) or {}
    by = c.get("by_level", {}) or {}
    rows = []
    for ev in p.get("events", []):
        msg = ev.get("message") if "message" in ev else ("(redacted)" if ev.get("message_redacted") else "")
        rows.append(
            "<tr><td>" + e(ev.get("level")) + "</td><td>" + e(ev.get("timestamp"))
            + "</td><td>" + e(ev.get("analyzer")) + "</td><td>" + e(msg) + "</td></tr>")
    complete_note = "" if p.get("complete") else (
        "<p class='warn'>Incomplete coverage (" + e(p.get("coverage")) + ") — partial totals, not a full report.</p>")
    return (
        "<!doctype html><meta charset='utf-8'><title>Rayhunter report — " + e(p.get("exported_at"))
        + "</title><style>body{font:14px system-ui;margin:2rem;max-width:60rem}"
        "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:4px 8px;text-align:left}"
        ".warn{color:#a00}.muted{color:#666}</style>"
        "<h1>Rayhunter analysis report</h1>"
        "<p class='muted'>CC " + e(p.get("cc_version")) + " · Rayhunter " + e(p.get("rayhunter_version"))
        + " · exported " + e(p.get("exported_at")) + " · recording " + e(p.get("selected_recording")) + "</p>"
        "<p><b>Warnings:</b> " + e(c.get("warnings")) + " (High " + e(by.get("High")) + ", Medium "
        + e(by.get("Medium")) + ", Low " + e(by.get("Low")) + ") · <b>Informational:</b> "
        + e(c.get("informational")) + " · <b>Skipped:</b> " + e(c.get("skipped")) + "</p>"
        + complete_note
        + "<p class='muted'>" + e(p.get("disclaimer")) + "</p>"
        + "<table><thead><tr><th>Level</th><th>Time</th><th>Analyzer</th><th>Message</th></tr></thead><tbody>"
        + "".join(rows) + "</tbody></table>"
        + "<p class='muted'>digest sha256: " + e(p.get("digest_sha256")) + "</p>")
