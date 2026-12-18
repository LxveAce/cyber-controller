"""Decode independent recorded blocks without opening a receiver or a program."""

import base64
import json
import re
from dataclasses import asdict

from flask import abort, current_app, request, session

from src.core.sdr.decoders import DECODERS
from src.core.toolkit import broadcast_text, pulse_trace, sensor_readings

from ..kit.registry import MAX_INTEGER, _unique_keys


def _classify(call):
    # Live READs tolerate changing revisions. A saved selection must match its snapshot.
    event = request.get_json()
    key = request.headers.get("X-Workspace-Document", session.get("workspace_last"))
    if key != call.document_id or event["revision"] != call.document.revision:
        abort(409, description="The document changed. Reopen Decoders.")
    snapshot = current_app.view_functions["workspace.commands"]().get_json()
    if event["registryRevision"] != snapshot.get("revision"):
        abort(409, description="The command list changed. Reopen Decoders.")
    blocks = call.request["blocks"]
    if not blocks.strip() or blocks.rstrip().count("\n") >= 128 or not blocks.isascii():
        abort(400, description="Paste up to 128 lines of recorded ASCII data.")
    return {"READ"}, set()


def _sensor(block):
    if (block.keys() - {"decoder", "pulses", "resolution_us", "incomplete_tail"}
            or not isinstance(block.get("pulses"), list)):
        return {"reason": "Supply signed pulse durations in microseconds."}
    pulses = pulse_trace.ir_durations(
        block["pulses"], resolution_us=block.get("resolution_us", 1),
        incomplete_tail=block.get("incomplete_tail", False),
    )
    return asdict(sensor_readings.decode_pulses(pulses))


def _broadcast(block):
    rate = block.get("rate_hz")
    if (block.keys() != {"decoder", "rate_hz", "pcm8"} or type(rate) is not int
            or not 0 < rate <= MAX_INTEGER or not isinstance(block["pcm8"], str)):
        return {"reason": "Supply the multiplex sample rate in Hz and base64 signed 8-bit PCM."}
    samples = base64.b64decode(block["pcm8"], validate=True)
    result = broadcast_text.decode_multiplex(memoryview(samples).cast("b"), rate)
    row = dict(asdict(result), rate_hz=rate, samples=len(samples),
               status=result.status, rejected_groups=result.error_count)
    if result.status == "unavailable":
        row["reason"] = "No valid RDS group. Check the rate and supply a complete FM multiplex block."
    return row


def _record(line):
    block = json.loads(line, object_pairs_hook=_unique_keys)
    if not isinstance(block, dict):
        raise ValueError
    for marker in ("lost", "withheld"):
        if block.keys() == {marker} and type(block[marker]) is int and 0 < block[marker] <= MAX_INTEGER:
            return block
    name = block.get("decoder")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,48}", name):
        return {"reason": "Specify a decoder name."}
    if name == "Nexus-TH":
        result = _sensor(block)
    elif name == "RDS":
        result = _broadcast(block)
    elif name in DECODERS:
        result = {"reason": "This receiver decoder is unavailable for saved blocks. Installation unchecked."}
    else:
        result = {"reason": "No decoder for this format. Choose Nexus-TH or RDS."}
    return {"decoder": name, **result}


def _decode(call):
    rows = []
    for number, line in enumerate(call.request["blocks"].split("\n"), 1):
        if not line.strip():
            continue
        try:
            row = _record(line)
        except (ValueError, OverflowError, RecursionError):
            row = {"reason": "Invalid block. Check the JSON, pulse timings or base64 data."}
        rows.append({"line": number, **row})
    return {"kind": "savedSignals", "records": {
        "blocks": rows,
        "rejected": sum("reason" in row for row in rows),
        "decoded": sum("reading" in row or row.get("status") == "available" for row in rows),
    }}


def bind(services):
    _decode.classify = _classify
    return {"decoders.decodeBlocks": _decode}
