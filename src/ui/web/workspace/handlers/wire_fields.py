"""Page the decoded fields of an open capture and show one frame's fields with their bytes."""

import math
from re import fullmatch

from flask import abort, request, session

from src.core.toolkit.field_registry import Opaque

from ..kit.query import evaluate
from .wire_frames import KINDS, WINDOW, decoded

PAGE = 500


def classify(call):
    # The expression is parsed only by the display query over the authorized table.
    cursor = call.request["cursor"]
    if cursor and not fullmatch(r"[1-9][0-9]{0,4}\.[a-f0-9]{64}", cursor):
        return set(), set()
    return {"READ"}, set()


def _tree(tree):
    """Fields and byte spans in tree order. Each child's path extends its parent's path."""
    paths, spans = [], []

    def visit(node, path):
        spans.append(dict(path=path, start=node.span.offset, end=node.span.end))
        if isinstance(node, Opaque):
            paths.append(dict(path=path, label="Undecoded data", type="bytes",
                              value=node.reason, expanded=False))
            return
        paths.append(dict(path=path, label=node.protocol, type="protocol", expanded=True))
        for i, field in enumerate(node.fields):
            value = field.value
            if isinstance(value, bytes):
                value = value.hex()
            elif type(value) is float and not math.isfinite(value):
                value = str(value)
            name = f"{node.protocol}.{field.name}"
            paths.append(dict(path=[*path, i], label=name, type=KINDS[type(field.value)],
                              value=value))
            spans.append(dict(path=[*path, i], start=field.span.offset, end=field.span.end))
        for j, child in enumerate(node.children, len(node.fields)):
            visit(child, [*path, j])

    visit(tree, [0])
    return paths, [span for span in spans if span["end"] > span["start"]]


def bind(services):
    def fields(call):
        if call.access.role != "operator" or not call.access.capabilities["local"]:
            abort(403)
        # The live READ dispatcher supplies the current revision, even for an older selection.
        if request.get_json()["revision"] != call.document.revision:
            abort(409, description="The capture changed. Open it again from Packets.")
        ref = session["workspace"][call.document_id][2].get("file")
        found = ref and services.captures and services.captures.find(call.user, ref)
        table = call.document.table
        if not found or table is None:
            abort(403)
        capture = found[1]
        if capture.table(ref).revision != table.revision:
            abort(409, description="The capture changed. Open it again from Packets.")

        req = call.request
        reply = dict(kind="fields", readOnly=True, fileRef=ref, expression=req["expression"],
                     cursor=req["cursor"])
        number = req["frame"]
        if not number:
            body = dict(tableRef=call.document_id, schemaVersion=table.schema_version,
                        expression=req["expression"], sort=[], cursor=req["cursor"] or None,
                        limit=PAGE, revision=table.revision)
            return dict(reply, query=evaluate(body, table).get_json())

        if not 1 <= number <= len(capture.frames):
            abort(409)
        frame = capture.frames[number - 1]
        paths, spans = _tree(decoded(frame, capture.registry))
        shown = frame.captured[:WINDOW]
        return dict(reply, frame=number, captured=frame.captured_length,
                    original=frame.original_length, bytesHex=shown.hex(),
                    bytesWithheld=frame.captured_length - len(shown),
                    paths=paths, byteSpans=[s for s in spans if s["end"] <= len(shown)])

    fields.classify = classify
    return {"packets.fields": fields}
