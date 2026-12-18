"""Check pasted metadata in the local Offline data document."""

import json
from io import BytesIO, StringIO

from flask import abort, current_app, request, session

from src.core.sigmf_metadata import summarize_sigmf_metadata
from src.core.toolkit import memory_check, pulse_trace, tag_records, tunnel_file
from src.ui.web import offline_metadata_api

from ..kit.registry import MAX_INTEGER, _unique_keys


def _classify(call):
    # Live reads can follow a changing document. Pasted reports belong to one snapshot.
    event = request.get_json()
    key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if key != call.document_id or event["revision"] != call.document.revision:
        abort(409, description="The document changed. Reopen Offline data.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != snapshot.get("revision"):
        abort(409, description="The command list changed. Reopen Offline data.")
    return {"READ"}, set()


def _object(text):
    data = json.loads(text, object_pairs_hook=_unique_keys)
    if not isinstance(data, dict):
        raise ValueError
    return data


def _tag(text):
    data = _object(text)
    if not isinstance(data.get("technology"), str) or not isinstance(data.get("reader"), str):
        raise ValueError
    if data["technology"] not in ("nfc", "lf") or data["reader"] not in ("pm0", "proxmark3"):
        return dict(status="unsupported", message="Use an NFC or LF report from pm0 or proxmark3.")
    if data.get("ndef") is not None:
        if not isinstance(data["ndef"], str):
            raise ValueError
        data["ndef"] = bytes.fromhex(data["ndef"])
    report = tag_records.normalize_report(data)
    fields = {"Technology": report.technology, "Reader": report.reader,
              "Compatibility verified": report.compatibility_verified,
              "NDEF status": report.ndef_status, "Records": len(report.records)}
    if report.masked_id:
        fields["Identifier"] = "[withheld]"
    if report.records:
        fields["Record types"] = [record.kind for record in report.records]
        fields["Record contents"] = "[withheld]"
    if report.ndef_status in ("malformed", "oversize"):
        return dict(status="partial", summary=fields, message="Tag recognized. Check the NDEF length and encoding.")
    return dict(status="summarized", summary=fields)


def _tunnel(text):
    try:
        report = tunnel_file.parse_tunnel_file(StringIO(text))
    except tunnel_file.TunnelFileError as error:
        status = "unsupported" if str(error).startswith("unsupported") else "invalid"
        return dict(status=status, message=f"Tunnel session has an error ({error}).")
    fields = {"Recorder": report.model, "Received": report.receive_total,
              "Dropped": report.dropped, "Write faults": report.write_faults,
              "Close state": report.close_state, "Clean": report.clean}
    return dict(status="summarized" if report.clean else "partial",
                summary=offline_metadata_api._display_safe(fields))


def _memory(text):
    data = _object(text)
    if data.keys() != {"base", "size", "ranges"} or not isinstance(data["ranges"], list):
        raise ValueError
    base, size = data["base"], data["size"]
    if (type(base) is not int or type(size) is not int or base < 0 or size <= 0
            or base + size > MAX_INTEGER or not data["ranges"]):
        raise ValueError
    # Only check address metadata. The image rehearsal would simulate writes.
    previous = base
    covered = 0
    for item in data["ranges"]:
        if not isinstance(item, dict) or item.keys() != {"start", "end"}:
            raise ValueError
        span = memory_check.Span(item["start"], item["end"])
        if (type(span.start) is not int or type(span.end) is not int
                or not previous <= span.start < span.end <= base + size):
            raise ValueError
        covered += span.end - span.start
        previous = span.end
    return dict(status="summarized", summary={"Window (bytes)": size, "Ranges": len(data["ranges"]),
                                              "Covered (bytes)": covered})


def _pulses(text):
    data = _object(text)
    if (data.keys() - {"durations_us", "resolution_us", "incomplete_tail"}
            or not isinstance(data.get("durations_us"), list) or not data["durations_us"]
            or "resolution_us" not in data):
        raise ValueError
    trace = pulse_trace.ir_durations(**data)
    last = trace[-1]
    return dict(status="summarized" if last.complete else "partial", summary={
        "Intervals": len(trace), "Duration (us)": last.start_us + last.duration_us,
        "Uncertainty (us)": last.uncertainty_us, "Tail complete": last.complete,
    })


def _signal(text, media):
    data = text.encode("utf-8")
    _, body, _ = offline_metadata_api.summarize_response(
        content_type=media, content_length=len(data), read_body=BytesIO(data).read,
        summarize=summarize_sigmf_metadata,
    )
    result = json.loads(body)
    summary = result.get("summary")
    if media == "application/octet-stream":
        if not summary:
            return dict(status=result["status"], message="Check the SigMF core descriptors.",
                        diagnostics=[d["code"] for d in result["diagnostics"]],
                        diagnostics_truncated=result["diagnostics_truncated"])
        fields = {
            "Version": summary["version"], "Data type": summary["datatype"]["raw"],
            "Channels": summary["num_channels"],
            "Sample rate (Hz)": summary["recognized_global"].get("core:sample_rate"),
            "Captures": summary["captures"]["count"], "Annotations": summary["annotations"]["count"],
            "Capture list truncated": summary["captures"]["truncated"],
            "Annotation list truncated": summary["annotations"]["truncated"],
        }
        if summary["inert_references"] or summary["uninterpreted_global"] or summary["extensions_opaque"]:
            fields["Additional metadata"] = "[withheld]"
        return dict(status=result["status"], summary=fields)
    if summary and "Data nibble" in summary:
        summary["Data nibble"] = "[withheld]"
    return result


_READERS = {
    "tag": (_tag, "Check the tag fields and use hexadecimal pairs for NDEF."),
    "tunnel": (_tunnel, "Check the tunnel JSON lines."),
    "memory": (_memory, "Use ordered, non-overlapping ranges inside the memory window."),
    "pulses": (_pulses, "Check the resolution and alternate positive and negative durations."),
    "sigmf": (lambda text: _signal(text, "application/octet-stream"), "Check the SigMF JSON."),
    "ble": (lambda text: _signal(text, "application/vnd.cc.ble"), "Check the advertisement bytes."),
    "subghz": (lambda text: _signal(text, "application/vnd.cc.subghz"), "Check the pulse durations."),
}


def _read(call):
    name, text = call.request["format"], call.request["input"]
    if name not in _READERS:
        return dict(kind="offlineMetadata", status="unsupported", message="Choose a listed metadata format.")
    reader, hint = _READERS[name]
    try:
        if not text.strip() or len(text.encode("utf-8")) > offline_metadata_api.MAX_INSPECTION_BYTES:
            abort(400, description="Paste up to 45 KiB of metadata.")
        result = reader(text)
    except (ValueError, OverflowError, RecursionError):
        result = dict(status="invalid", message=hint)
    return dict(kind="offlineMetadata", format=name, **result)


def bind(services):
    _read.classify = _classify
    return {"offline.metadata": _read}
