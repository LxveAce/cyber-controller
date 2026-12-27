"""Review server offers and carry confirmed choices to the existing install routes."""

import json
import re
from dataclasses import dataclass
from typing import Annotated

from flask import current_app

from src.core import updater
from src.core.redaction import Known, redact

from ..kit.commands import (
    SHARES,
    WRITES,
    Key,
    Need,
    Offer,
    Panel,
    Refused,
    Reply,
    Shown,
    Subject,
    Uncertain,
)
from ..kit.dispatch import fixed_view

MENU = ("Tools", "Settings", "Updates")
LOCAL = (Need("local", "Use this computer in local-only mode."),)
CHANGED = "The update changed. Nothing was done. Review it again."
UNKNOWN = "Change unconfirmed. Refresh before you try again."
REMOTE = "Open Updates on the computer running the app for the reason."
PATH = "/api/updates/install"
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,119}")
VERSION = re.compile(r"(?=.{1,120}$)[vV]?[0-9][A-Za-z0-9._+-]*")
install = Panel("updates", "install", "Install or go back", above="wire-versions",
                note="Refresh after checking releases. If a reply is lost: " + UNKNOWN)


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Target:
    tag: Annotated[Key, TAG, Shown(hidden=True)]


@dataclass(frozen=True)
class Release:
    address: Annotated[str, Shown(view="release-link")]


@dataclass(frozen=True)
class Change:
    message: Annotated[str, Shown(label="")]


@dataclass(frozen=True)
class State:
    running: str
    build: str
    offered: Annotated[str | None, Shown(label="Offer", empty="No newer release offered.")]
    release: Offer | None
    phase: str
    said: Annotated[str, Shown(label="")]
    progress: Annotated[str, Shown(label="")]
    not_in_place: Annotated[str, Shown(label="")]
    replaces: Annotated[str, Shown(label="")]
    kept: Annotated[str, Shown(label="")]
    not_applied: Annotated[str, Shown(label="", tone="warning")]
    dismiss: Offer | None


def _read(endpoint, path):
    response = fixed_view(current_app, endpoint, path)
    data = response.get_json(silent=True)
    if response.status_code != 200 or not isinstance(data, dict):
        raise Refused("unavailable", "Update installation status unavailable.")
    return data


def _offer(version):
    check = version.get("update")
    if not check:
        return None
    tag = check.get("latest_tag")
    behind = check.get("behind")
    current = version["version"]
    if (check.get("status") == "NEWER" and check.get("ok") is True and check.get("current") == current
            and type(behind) is int and 0 < behind < 2**53 and isinstance(tag, str) and TAG.fullmatch(tag)):
        try:
            if updater.behind_count(current, [tag]):
                return tag
        except ValueError:
            return None
    return None


def _masked(text):
    return redact(text, Known.here()).text if text else ""


@dataclass(frozen=True)
class Snapshot:
    running: str
    offered: str | None
    data: dict

    @property
    def address(self):
        return updater.release_page_url(self.data["release_page"] if self.offered else None)

    def actions(self):
        return {
            release.id: release.offer(tag=self.offered or "releases"),
            dismiss.id: dismiss.offer(tag=self.running) if self.data["last_update_not_applied"] else None,
        }

    def subject(self, command, request):
        offer = self.actions().get(command)
        if not offer or offer.blocked or offer.fixed != {"tag": request.tag}:
            raise Refused("stale", CHANGED)
        facts = [("running", self.running), ("phase", self.data["phase"]), *offer.fixed.items()]
        if command == release.id:
            facts.append(("address", self.address))
        if command == dismiss.id:
            facts.append(("notice", self.data["not_applied"]))
        return Subject("update", command, tuple(facts))


def _snapshot():
    version = _read("api_version", "/api/version")
    return Snapshot(version["version"], _offer(version), _read("update_install_state", PATH))


def _subjects(call, request):
    return (_snapshot().subject(call.command["id"], request),)


def _reviewed(call, request):
    snapshot = _snapshot()
    if (snapshot.subject(call.command["id"], request).encode(),) != call.subjects:
        raise Refused("stale", CHANGED)
    return snapshot


@install.query("updates.installState", label="Refresh", menu=MENU, context=("document",), load="open")
def state(call, request: Empty) -> Reply[State]:
    snapshot = _snapshot()
    data = snapshot.data
    local = call.access.role == "operator" and call.access.capabilities.get("local") is True
    actions = snapshot.actions() if local else {}
    progress = data["progress"]
    said = data["said"]
    if said:
        said = _masked(said) if local else REMOTE
    result = State(
        running=snapshot.running, build=data["build"], offered=snapshot.offered,
        release=actions.get(release.id), phase=data["phase"], said=said or "",
        progress=f"{progress['done']} of {progress['total']} bytes." if progress else "",
        not_in_place=data["not_in_place"] or "", replaces=data["replaces"],
        kept=data["kept"]["said"] if data["kept"] else "",
        not_applied=data["not_applied"] or "", dismiss=actions.get(dismiss.id),
    )
    if result.phase == "downloading":
        return Reply(result, again=1, expires=5)
    return Reply(result)


def _release_review(call, request):
    return f"GitHub sees your visit when you open this link. {_reviewed(call, request).address}"


@install.action("updates.release", SHARES, label="What's new on GitHub", menu=MENU, needs=LOCAL,
                context=("document",), subjects=_subjects, review=_release_review)
def release(call, request: Target) -> Release:
    return Release(_reviewed(call, request).address)


def _post(endpoint, suffix, body, expected=200):
    try:
        response = fixed_view(current_app, endpoint, PATH + suffix, body=json.dumps(body).encode())
        data = response.get_json(silent=True)
    except Exception as error:
        raise Uncertain(UNKNOWN) from error
    if isinstance(data, dict):
        if response.status_code == expected:
            return data
        if response.status_code >= 400 and isinstance(data.get("message"), str) and data["message"]:
            raise Refused("conflict", _masked(data["message"]))
    raise Uncertain(UNKNOWN)


@install.action("updates.dismissNotice", WRITES, label="Dismiss this notice", menu=MENU, needs=LOCAL,
                context=("document",), subjects=_subjects,
                review=lambda call, request: "Only the notice goes. No file is removed.")
def dismiss(call, request: Target) -> Change:
    _reviewed(call, request)
    result = _post("update_install_notice", "/notice", {})
    if result.get("last_update_not_applied", False) is not None or result.get("not_applied", False) is not None:
        raise Uncertain(UNKNOWN)
    return Change("Notice dismissed.")
