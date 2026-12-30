"""Local, operator-only packet capture and handoff to the read-only Packets viewer."""

from base64 import b64encode
from dataclasses import replace

from flask import abort

from src.core import live_capture, safety
from src.core.toolkit.display_query import QueryError
from src.core.toolkit.field_registry import DispatchKey
from src.core.toolkit.packet_session import _registry

from ..kit.query import compile_query
from . import wire_frames

NOTICE = "Receive-only capture records network traffic, which may include other people's data."
DESTINATION = "Files rotate in the app's captures/live folder. Saved runs stay until removed."

COLUMNS = (
    ("frame.number", "Frame", "number"), ("frame.time", "Time (s)", "string"),
    ("source", "Source", "string"), ("destination", "Destination", "string"),
    ("frame.protocols", "Protocols", "string"), ("frame.len", "Wire bytes", "number"),
    ("frame.cap_len", "Saved bytes", "number"), ("frame.link_type", "Link", "number"),
)
FIELDS = [dict(id=name, label=label, type=kind, cardinality="one", nullable=True, unit=None)
          for name, label, kind in COLUMNS]


def _row(registry, number, frame):
    try:
        tree = registry.decode(DispatchKey("link", frame.link_type), frame.data)
        values, _, protocols = wire_frames._typed_values(tree)
    except ValueError:
        values, protocols = {}, "Undecoded"

    def address(key):
        for layer in ("ipv4", "ipv6", "eth"):
            if found := values.get(layer + "." + key):
                return found[0]
        return None

    seconds, nanos = divmod(frame.timestamp_ns, 1_000_000_000)
    return {"frame.number": number, "frame.time": f"{seconds}.{nanos:09d}",
            "source": address("src"), "destination": address("dst"),
            "frame.protocols": protocols or "Unknown", "frame.len": frame.original_length,
            "frame.cap_len": len(frame.data), "frame.link_type": frame.link_type}


def report(status, expression=""):
    result = dict(kind="liveCapture", fields=FIELDS, rows=[], expression=expression)
    if status is None:
        return dict(result, state="idle")
    preview = status.pop("preview")
    try:
        test = compile_query(expression, FIELDS)
    except QueryError as error:
        return dict(result, **status, diagnostic=str(error))
    registry = _registry()
    for number, frame in reversed(preview):
        row = _row(registry, number, frame)
        if test(row):
            result["rows"].append(row)
    return dict(result, **status)


def bind(services):
    open_capture = wire_frames.bind(services)["packets.open"]

    def service():
        capture = services.field.service("live_capture")
        if capture is None:
            abort(503, description="The local capture service is unavailable.")
        return capture

    def notice():
        if safety.needs_first_run_disclaimer(services.field.load_settings()):
            return "Accept the app's authorized-use notice before recording."
        return ""

    def interfaces(call):
        capture = service()
        reason = ""
        try:
            choices = [dict(id=item.id, label=item.label) for item in capture.source.interfaces()]
            reason = notice() if choices else "No local capture interface is available."
        except live_capture.Unavailable as error:
            choices, reason = [], str(error)
        return dict(kind="captureInterfaces", interfaces=choices, reason=reason,
                    notice=NOTICE, destination=DESTINATION)

    def plan(call):
        if (call.request["acknowledged"] is not True or call.request["notice"] != NOTICE
                or call.request["destination"] != DESTINATION or notice()):
            abort(403, description="Acknowledge authorized use and the recording notice first.")
        try:
            expression = live_capture.capture_filter(call.request["filter"])
        except live_capture.Unavailable as error:
            abort(400, description=str(error))
        try:
            choices = service().source.interfaces()
        except live_capture.Unavailable as error:
            abort(503, description=str(error))
        for item in choices:
            if item.id == call.request["interface"] and item.label == call.request["label"]:
                return item, expression
        abort(409, description="Refresh interfaces and choose a listed interface.")

    def snapshot(call, status, expression=""):
        return dict(report(status, expression), saved=service().history(call.user),
                    runLimit=live_capture.RUN_LIMIT)

    def start(call):
        adapter, expression = plan(call)
        if call.subjects != (adapter.id,):
            abort(409, description="The interface changed. Review it again.")
        capture = service()
        with services.field.starting() as admitted:
            if not admitted:
                abort(503, description="The app is closing.")
            try:
                run = capture.start(call.user, adapter, expression, stopped=call.stopped)
            except live_capture.Busy as error:
                abort(409, description=str(error))
        return snapshot(call, run.status())

    def stop(call):
        try:
            return snapshot(call, service().stop(call.user, call.request["runId"]))
        except live_capture.Unavailable as error:
            abort(409, description=str(error))

    def follow(call):
        return snapshot(call, service().status(call.user), call.request["expression"])

    def removal_subjects(call):
        try:
            return (service().subject(call.user, call.request["runId"]),)
        except (live_capture.Unavailable, ValueError, OSError, RecursionError):
            abort(409, description="Choose an unchanged saved recording.")

    def remove(call):
        capture = service()
        try:
            capture.remove(call.user, call.request["runId"], call.subjects[0])
        except live_capture.Unavailable as error:
            abort(409, description=str(error))
        except (OSError, ValueError, RecursionError):
            return {"error": "Removal incomplete. Check the recording in captures/live."}
        return snapshot(call, capture.status(call.user))

    def view(call):
        try:
            data = service().file(call.user, call.request["runId"], call.request["file"])
        except (live_capture.Unavailable, OSError, ValueError, RecursionError):
            abort(409, description="Choose an unchanged file from a saved recording.")
        # Reuse the viewer's bounded, document-owned transfer, including its expiry and quotas.
        ref = ""
        for offset in range(0, len(data), wire_frames.CHUNK):
            chunk = data[offset:offset + wire_frames.CHUNK]
            request = dict(fileRef=ref, data=b64encode(chunk).decode(), offset=offset,
                           final=offset + len(chunk) == len(data), row=1, byteOffset=0,
                           selectionId=-1)
            result = open_capture(replace(call, command={"id": "packets.open"}, request=request))
            if result.get("error"):
                break
            ref = result["fileRef"]
        result.pop("selectionId", None)
        return result

    start.subjects = lambda call: (plan(call)[0].id,)
    start.classify = lambda call: ({"WRITES"}, set())
    remove.subjects = removal_subjects
    remove.classify = lambda call: ({"ERASES"}, set())
    stop.classify = lambda call: ({"STOP"}, set())
    follow.classify = view.classify = lambda call: ({"READ"}, set())
    return {"capture-packets.interfaces": interfaces, "capture-packets.record": start,
            "capture-packets.halt": stop, "capture-packets.follow": follow,
            "capture-packets.remove": remove, "packets.liveOpen": view}
