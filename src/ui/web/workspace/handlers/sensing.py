"""Native room evidence and the selected RuView server, through their shared views."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Annotated
from urllib.parse import urlsplit

from flask import current_app

from ..kit.commands import (
    STOP,
    WRITES,
    Key,
    Limit,
    Named,
    Panel,
    Refused,
    Secret,
    Subject,
    Text,
    Uncertain,
)
from ..kit.dispatch import fixed_view

panel = Panel("sensing", "sensing", "Sensing", drawn="page")
MENU = ("Tools", "Scan", "Sensing")
DOC = ("document",)
OPERATOR = ("operator",)
Digest = Annotated[Key, re.compile("[a-f0-9]{64}")]


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Selected:
    selection: Digest


@dataclass(frozen=True)
class Profile(Selected):
    name: Annotated[Text, Limit(1, 60)]


@dataclass(frozen=True)
class Save(Selected):
    name: Annotated[Text | None, Limit(1, 60)]
    url: Annotated[Text, Limit(0, 2048)]
    token: Annotated[Secret, Limit(0, 512)]


@dataclass(frozen=True)
class Begin(Selected):
    node_id: Annotated[int, Named("node_id"), Limit(0, 255)]


@dataclass(frozen=True)
class Finish(Selected):
    capture: Digest


@dataclass(frozen=True)
class Start(Selected):
    name: Annotated[Text, Limit(1, 64)]
    exact: bool
    ending: Annotated[Text | None, Limit(6, 6)]

    def proposed(self) -> str | None:
        if self.exact:
            return self.name.strip()
        if self.ending:
            return f"{self.name.strip()}_{self.ending}"
        return None


@dataclass(frozen=True)
class Node:
    node_id: Annotated[str | None, Named("node_id")] = None
    presence: bool | None = None
    motion: float | None = None
    confidence: float | None = None
    tier: str | None = None
    occupied: bool | None = None
    fresh: bool | None = None
    freshness: float | None = None
    verdicts: int | None = None


@dataclass(frozen=True)
class Summary:
    total: int | None = None
    fresh: int | None = None
    occupied: int | None = None
    any_occupied: Annotated[bool | None, Named("any_occupied")] = None


@dataclass(frozen=True)
class Rejected:
    port: str | None = None
    said_at: Annotated[float | None, Named("said_at")] = None
    words: str | None = None


@dataclass(frozen=True)
class Room:
    supported: bool
    nodes: list[Node]
    summary: Summary
    not_taken: Annotated[list[Rejected], Named("not_taken")]
    not_taken_dropped: Annotated[int, Named("not_taken_dropped")]


@dataclass(frozen=True)
class Config:
    selection: str
    url: str
    token_set: Annotated[bool, Named("token_set")]
    profiles: list[str]
    active: str


@dataclass(frozen=True)
class Saved:
    run_only: Annotated[bool, Named("run_only")]
    problem: str | None = None


@dataclass(frozen=True)
class Problem:
    kind: str
    message: str


@dataclass(frozen=True)
class Status:
    source: str | None = None
    source_state: Annotated[str | None, Named("source_state")] = None
    waiting_for_frames: Annotated[bool | None, Named("waiting_for_frames")] = None
    last_frame_age_ms: Annotated[int | None, Named("last_frame_age_ms")] = None


@dataclass(frozen=True)
class Info:
    version: str | None = None
    source: str | None = None


@dataclass(frozen=True)
class Latest:
    state: str
    source: str | None = None
    tick: int | None = None
    timestamp: float | None = None
    age_ms: Annotated[float | None, Named("age_ms")] = None
    node_count: Annotated[int | None, Named("node_count")] = None
    motion_level: Annotated[str | None, Named("motion_level")] = None
    presence: bool | None = None
    confidence: float | None = None
    mean_rssi: Annotated[float | None, Named("mean_rssi")] = None
    variance: float | None = None
    motion_band_power: Annotated[float | None, Named("motion_band_power")] = None
    breathing_band_power: Annotated[float | None, Named("breathing_band_power")] = None
    dominant_freq_hz: Annotated[float | None, Named("dominant_freq_hz")] = None
    posture: str | None = None
    signal_quality_score: Annotated[float | None, Named("signal_quality_score")] = None
    quality_verdict: Annotated[str | None, Named("quality_verdict")] = None


@dataclass(frozen=True)
class ServerNode:
    node_id: Annotated[int | None, Named("node_id")] = None
    status: str | None = None
    last_seen_ms: Annotated[int | None, Named("last_seen_ms")] = None
    csi_status: Annotated[str | None, Named("csi_status")] = None
    csi_last_seen_ms: Annotated[int | None, Named("csi_last_seen_ms")] = None
    rssi_dbm: Annotated[float | None, Named("rssi_dbm")] = None
    motion_level: Annotated[str | None, Named("motion_level")] = None
    person_count: Annotated[int | None, Named("person_count")] = None
    person_count_valid: Annotated[bool | None, Named("person_count_valid")] = None
    position_configured: Annotated[bool | None, Named("position_configured")] = None


@dataclass(frozen=True)
class Vitals:
    withheld: bool
    breathing_rate_bpm: Annotated[float | None, Named("breathing_rate_bpm")] = None
    heart_rate_bpm: Annotated[float | None, Named("heart_rate_bpm")] = None
    breathing_confidence: Annotated[float | None, Named("breathing_confidence")] = None
    heartbeat_confidence: Annotated[float | None, Named("heartbeat_confidence")] = None
    signal_quality: Annotated[float | None, Named("signal_quality")] = None
    authority: str | None = None
    abstention_reason: Annotated[str | None, Named("abstention_reason")] = None
    source: str | None = None


@dataclass(frozen=True)
class Point:
    name: str | None = None
    x: float | None = None
    y: float | None = None
    confidence: float | None = None


@dataclass(frozen=True)
class Person:
    id: int | None = None
    pose: str | None = None
    zone: str | None = None
    confidence: float | None = None
    keypoints: list[Point] | None = None


@dataclass(frozen=True)
class Pose:
    partial: bool
    persons: list[Person]
    source: str | None = None
    timestamp: float | None = None
    total_persons: Annotated[int | None, Named("total_persons")] = None


@dataclass(frozen=True)
class Training:
    active: bool | None = None
    phase: str | None = None
    epoch: int | None = None
    total_epochs: Annotated[int | None, Named("total_epochs")] = None
    train_loss: Annotated[float | None, Named("train_loss")] = None
    best_epoch: Annotated[int | None, Named("best_epoch")] = None
    data_source: Annotated[str | None, Named("data_source")] = None
    degraded: bool | None = None


@dataclass(frozen=True)
class Adaptive:
    loaded: bool
    trained_frames: Annotated[int | None, Named("trained_frames")] = None
    accuracy: float | None = None
    version: int | None = None


@dataclass(frozen=True)
class Recording:
    id: str
    started_here: Annotated[bool, Named("started_here")]
    watermark: str | None = None


@dataclass(frozen=True)
class Reading:
    selection: str
    configured: bool
    reachable: bool
    read_at: Annotated[float | None, Named("read_at")] = None
    problem: Problem | None = None
    status: Status | None = None
    info: Info | None = None
    latest: Latest | None = None
    nodes: list[ServerNode] | None = None
    vitals: Vitals | None = None
    pose: Pose | None = None
    training: Training | None = None
    adaptive: Adaptive | None = None
    recording: Recording | None = None


@dataclass(frozen=True)
class Operation:
    name: str
    kind: str
    status: str


@dataclass(frozen=True)
class Operations:
    selection: str
    operations: list[Operation]


@dataclass(frozen=True)
class Model:
    id: str
    modified_epoch: Annotated[int | None, Named("modified_epoch")] = None
    size_bytes: Annotated[int | None, Named("size_bytes")] = None


@dataclass(frozen=True)
class Adapter:
    name: str


@dataclass(frozen=True)
class Catalog:
    selection: str
    models_partial: Annotated[bool, Named("models_partial")]
    profiles_partial: Annotated[bool, Named("profiles_partial")]
    active_known: Annotated[bool, Named("active_known")]
    active: str | None = None
    models: list[Model] | None = None
    profiles: list[Adapter] | None = None


@dataclass(frozen=True)
class Calibration:
    selection: str
    status: str
    frame_count: Annotated[int | None, Named("frame_count")] = None
    min_frames: Annotated[int | None, Named("min_frames")] = None
    source_node_ids: Annotated[list[int] | None, Named("source_node_ids")] = None
    capture: str | None = None
    elapsed_s: Annotated[float | None, Named("elapsed_s")] = None
    min_duration_s: Annotated[float | None, Named("min_duration_s")] = None


@dataclass(frozen=True)
class Acknowledgement:
    acknowledged: bool | None = None
    problem: str | None = None


@dataclass(frozen=True)
class File:
    id: str
    frames: int | None = None
    size_bytes: Annotated[int | None, Named("size_bytes")] = None
    modified_epoch: Annotated[int | None, Named("modified_epoch")] = None


@dataclass(frozen=True)
class Files:
    selection: str
    recordings: list[File] | None = None
    left_out: Annotated[int | None, Named("left_out")] = None
    problem: Problem | None = None


@dataclass(frozen=True)
class Attempt:
    name: str
    requested_at: Annotated[int, Named("requested_at")]
    outcome: str | None = None


@dataclass(frozen=True)
class History:
    selection: str
    requests: list[Attempt]
    limit: int
    remaining: int
    last_refusal: Annotated[Attempt | None, Named("last_refusal")] = None


@dataclass(frozen=True)
class RecorderReply:
    outcome: str
    requested_id: Annotated[str | None, Named("requested_id")] = None
    reported_id: Annotated[str | None, Named("reported_id")] = None
    watermark: str | None = None
    note: str | None = None
    problem: str | None = None


def _view(endpoint, path, *, body=None, query=""):
    payload = b"" if body is None else json.dumps(body).encode()
    response = fixed_view(current_app, endpoint, path, body=payload, query=query)
    data = response.get_json(silent=True)
    if not isinstance(data, dict):
        raise Uncertain()
    if response.status_code in (401, 403):
        raise Refused("denied", "Sign in again.")
    if body is None and response.status_code != 200:
        raise Refused("conflict", data.get("error") or "Could not read the server.")
    return data


def _config() -> Config:
    data = _view("api_ruview_config", "/api/ruview/config")
    active = data.get("active", "")
    selection = hashlib.sha256(json.dumps([active, data["url"]]).encode()).hexdigest()
    return Config(selection, data["url"], data["token_set"], data.get("profiles", []), active)


def _selected(key):
    current = _config()
    if current.selection != key:
        raise Refused("stale", "The RuView server changed. Refresh and check the profile.")
    return current


def _read(endpoint, path, **kwargs):
    key = _config().selection
    data = _view("api_ruview_" + endpoint, "/api/ruview/" + path, **kwargs)
    _selected(key)
    return key, data


def _post(request, endpoint, path, **body):
    _selected(request.selection)
    return _view("api_ruview_" + endpoint, "/api/ruview/" + path, body=body)


def _part(record, data):
    return None if data is None else record(**data)


def _rows(record, values):
    return None if values is None else [record(**row) for row in values]


@panel.query("sensing.view", label="Sense", menu=("View", "Scan", "Sensing"), context=DOC)
def view(call, request: Empty) -> Room:
    data = _view("api_sensing", "/api/sensing")
    hub = current_app.config.get("cc_hub")
    supported = data["supported"] and getattr(hub, "sensing", None) is not None
    return Room(supported, _rows(Node, data["nodes"]), Summary(**data["summary"]),
                _rows(Rejected, data["not_taken"]), data["not_taken_dropped"])


@panel.query("sensing.config", label="Read server settings", menu=MENU, roles=OPERATOR, context=DOC)
def config(call, request: Empty) -> Config:
    return _config()


@panel.query("sensing.reading", label="Refresh readings", menu=MENU, context=DOC)
def reading(call, request: Empty) -> Reading:
    key, data = _read("state", "state")
    pose = data.get("pose")
    if pose:
        for person in pose["persons"]:
            person["keypoints"] = _rows(Point, person["keypoints"])
        pose["persons"] = _rows(Person, pose["persons"])
    return Reading(
        key, data["configured"], data["reachable"], data["read_at"],
        _part(Problem, data["problem"]), _part(Status, data["status"]),
        _part(Info, data["info"]), _part(Latest, data["latest"]),
        _rows(ServerNode, data["nodes"]), _part(Vitals, data["vitals"]),
        _part(Pose, pose), _part(Training, data.get("training")),
        _part(Adaptive, data.get("adaptive")), _part(Recording, data["recording"]),
    )


@panel.query("sensing.operations", label="Check server operations", menu=MENU, context=DOC)
def operations(call, request: Empty) -> Operations:
    key, data = _read("capabilities", "capabilities")
    return Operations(key, _rows(Operation, data["operations"]))


@panel.query("sensing.catalog", label="Refresh catalog", menu=MENU, context=DOC)
def catalog(call, request: Empty) -> Catalog:
    key, data = _read("catalog", "catalog")
    return Catalog(key, data["models_partial"], data["profiles_partial"], data["active_known"],
                   data["active"], _rows(Model, data["models"]), _rows(Adapter, data["profiles"]))


@panel.query("sensing.check", label="Check calibration", menu=MENU, context=DOC)
def check(call, request: Empty) -> Calibration:
    key, data = _read("calibration_status", "calibration/status")
    return Calibration(key, **data)


@panel.query("sensing.list", label="Refresh list", menu=MENU, context=DOC)
def files(call, request: Empty) -> Files:
    key, data = _read("recordings", "recordings")
    return Files(key, _rows(File, data["recordings"]), data.get("left_out"),
                 _part(Problem, data["problem"]))


@panel.query("sensing.history", label="Refresh local history", menu=MENU, context=DOC,
             roles=OPERATOR)
def history(call, request: Empty) -> History:
    key, data = _read("recordings", "recordings", query="local=1")
    requests = [Attempt(row["name"], row["requested_at"], row.get("outcome"))
                for row in data["requests"]]
    return History(key, requests, data["limit"], data["remaining"],
                   _part(Attempt, data["last_refusal"]))


def _writes(call, request):
    return {WRITES}, set()


def _subjects(call, request):
    config = _selected(request.selection)
    profile, address = config.active, config.url
    if isinstance(request, Save):
        address = request.url.strip()
        profile = request.name or (config.active if address else "")
        # An invalid address may contain credentials. Never put them in a review or audit.
        try:
            parts = urlsplit(address)
        except ValueError:
            raise Refused("invalid", "Check the server address.", field="url") from None
        if parts.username is not None or parts.password is not None:
            raise Refused("invalid", "Leave the user name and password out of the address. "
                          "A token goes in the token field.", field="url")
        if parts.path not in ("", "/") or parts.query or parts.fragment:
            raise Refused("invalid", "Give only the server's address, with nothing after the port.",
                          field="url")
        token = request.token.strip()
        if token and not set(token) <= set("•*·") and token in profile:
            raise Refused("invalid", "Choose a different profile name.", field="name")
    elif isinstance(request, Profile):
        profile, address = request.name, ""
    return (Subject("ruview", config.selection, (("profile", profile), ("url", address))),)


def _review(call, request):
    config = _selected(request.selection)
    if isinstance(request, Profile):
        return f"Switch to {request.name}. This does not stop the previous server's recording."
    if isinstance(request, Save):
        if not request.url.strip():
            if request.name:
                return "A named profile needs a server address."
            return "Clear the current address and token. Saved profiles remain."
        name = request.name or config.active or "current server"
        return (f"Save {name} at {request.url.strip()}. This can replace a saved profile. "
                "A masked token stays only at the same address. A blank token clears it.")
    server = f"{config.active or 'Current server'} at {config.url}"
    if isinstance(request, Begin):
        return f"{server}. Start calibration on node {request.node_id}. Keep the room empty."
    if isinstance(request, Finish):
        return f"{server}. Finish this capture and update calibration."
    name = request.proposed() or f"{request.name} with an automatic ending (possibly unchecked)"
    return (f"{server}. Start recording {name}. A concurrent start with the same name "
            "can overwrite a file even after the list check. Get permission before recording.")


def _saved(data):
    if "error" in data:
        raise Refused("invalid", data["error"])
    return Saved(data.get("run_only", False), data.get("problem"))


@panel.action("sensing.use", WRITES, label="Use profile", menu=MENU, context=DOC,
              classify=_writes, subjects=_subjects, review=_review)
def use(call, request: Profile) -> Saved:
    return _saved(_post(request, "profile_select", "profile/select", name=request.name))


@panel.action("sensing.save", WRITES, label="Save", menu=MENU, context=DOC, fixed=True,
              classify=_writes, subjects=_subjects, review=_review)
def save(call, request: Save) -> Saved:
    return _saved(_post(request, "config_save", "config", name=request.name,
                        url=request.url, token=request.token))


@panel.action("sensing.begin", WRITES, label="Start calibration", menu=MENU, context=DOC,
              subjects=_subjects, review=_review)
def begin(call, request: Begin) -> Acknowledgement:
    _selected(request.selection)
    data = _view("api_ruview_state", "/api/ruview/state")
    if not any(node["node_id"] == request.node_id for node in data["nodes"] or []):
        raise Refused("stale", "Check the reported nodes before starting calibration.")
    data = _post(request, "calibration_start", "calibration/start", node_id=request.node_id)
    return Acknowledgement(data["acknowledged"], data.get("error"))


@panel.action("sensing.finish", WRITES, label="Finish calibration", menu=MENU, context=DOC,
              subjects=_subjects, review=_review)
def finish(call, request: Finish) -> Acknowledgement:
    data = _post(request, "calibration_stop", "calibration/stop", capture=request.capture)
    return Acknowledgement(data["acknowledged"], data.get("error"))


def _outcome(data, success, requested=None):
    error = data.get("error")
    outcome = "refused"
    if data.get("success") is True:
        outcome = success
    elif "success" not in data and "recording" in data:
        outcome = "unknown"
    elif error == "recording already in progress":
        outcome = "already recording"
    elif error == "no recording in progress":
        outcome = "nothing recording"
    elif "success" in data:
        error = "The server refused the request."
    if error == "Choose a different recording name.":
        requested = None
    return RecorderReply(outcome, requested, data.get("recording_id"), data.get("watermark"),
                         data.get("note"), error)


@panel.action("sensing.start", WRITES, label="Start", menu=("Run", "Scan", "Sensing"),
              context=DOC, classify=_writes, subjects=_subjects, review=_review)
def start(call, request: Start) -> RecorderReply:
    body = {"id": request.name, "exact": request.exact}
    if request.ending is not None:
        body["ending"] = request.ending
    data = _post(request, "recording_start", "recording/start", **body)
    return _outcome(data, "started", request.proposed())


@panel.action("sensing.stop", STOP, label="Stop recording", context=DOC,
              menu_path=("Run", "Scan", "Sensing", "Stop recording · STOP"))
def stop(call, request: Selected) -> RecorderReply:
    return _outcome(_post(request, "recording_stop", "recording/stop"), "stopped")
