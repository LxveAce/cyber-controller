"""Review server offers and carry confirmed choices to the existing install routes."""

import json
import re
from dataclasses import dataclass
from typing import Annotated

from flask import current_app

from src.core import update_select, updater
from src.core.redaction import Known, redact
from src.ui.web import update_install_api

from ..kit.commands import (
    ADMIN,
    SHARES,
    WRITES,
    Key,
    Named,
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
DESKTOP = ("webview", "qtwebengine")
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
class Versions:
    running: Annotated[Key, Named("from"), VERSION, Shown(hidden=True)]
    to: Annotated[Key, VERSION, Shown(hidden=True)]


@dataclass(frozen=True)
class Release:
    address: Annotated[str, Shown(view="release-link")]


@dataclass(frozen=True)
class Change:
    message: Annotated[str, Shown(label="")]


@dataclass(frozen=True)
class Closing:
    message: Annotated[str, Shown(label="")]
    work: Annotated[list[str], Shown(label="Waiting for", empty="")]
    error: Annotated[str, Shown(label="", tone="warning")]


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
    download: Offer | None
    restart: Offer | None
    kept: Annotated[str, Shown(label="")]
    rollback: Offer | None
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
    if check is None:
        return None, ""
    invalid = "Unrecognized update check. Check for releases again."
    if not isinstance(check, dict) or check.get("current") != version["version"]:
        return None, invalid
    tag = check.get("latest_tag", "")
    behind = check.get("behind", 0)
    if type(behind) is not int or not isinstance(tag, str) or (tag and not TAG.fullmatch(tag)):
        return None, invalid
    if check.get("status") == "OFFLINE" and check.get("ok") is False:
        if not tag and behind == 0 and check.get("latest_url", "") == "":
            return None, ""
    if check.get("ok") is True and "behind" in check and "latest_tag" in check:
        if check.get("status") == "UP_TO_DATE" and behind == 0:
            return None, ""
        if check.get("status") == "NEWER" and 0 < behind < 2**53 and tag:
            try:
                if updater.behind_count(version["version"], [tag]):
                    return tag, ""
            except ValueError:
                return None, invalid
    return None, invalid


def _masked(text):
    return redact(text, Known.here()).text if text else ""


@dataclass(frozen=True)
class Snapshot:
    running: str
    offered: str | None
    check_error: str
    data: dict

    @property
    def address(self):
        return updater.release_page_url(self.data["release_page"] if self.offered else None)

    def actions(self):
        data = self.data
        phase = data["phase"]
        actions = {release.id: release.offer(tag=self.offered or "releases")}
        if data["last_update_not_applied"]:
            actions[dismiss.id] = dismiss.offer(tag=self.running)

        reason = data["not_in_place"] if not data["in_place"] else ""
        if phase in update_install_api.MOVING:
            reason = "Wait for the current change to finish."
        actions[download.id] = download.offer(
            tag=self.offered, blocked=reason or self.check_error or ("" if self.offered else "Check for a newer release first."))
        if phase == "handed_over":
            actions[restart.id] = restart.offer(tag=data["tag"], label="Ask again to close")
        else:
            blocked = (data["not_in_place"] or "") if phase == "staged" else "Download and check an update first."
            actions[restart.id] = restart.offer(tag=data["tag"], blocked=blocked)

        back = data["go_back"]
        if phase == "going_back":
            actions[rollback.id] = rollback.offer(running=self.running, to=data["tag"], label="Ask again to close")
        elif back:
            actions[rollback.id] = rollback.offer(running=back["from"], to=back["to"],
                                                  label=f"Go back to version {back['to']}")
        return actions

    def subject(self, command, request):
        offer = self.actions().get(command)
        fixed = ({"from": request.running, "to": request.to}
                 if isinstance(request, Versions) else {"tag": request.tag})
        if not offer or offer.blocked or offer.fixed != fixed:
            raise Refused("stale", CHANGED)
        facts = [("running", self.running), ("phase", self.data["phase"]), *offer.fixed.items()]
        if command == restart.id:
            facts.append(("replaces", self.data["replaces"]))
        if command == release.id:
            facts.append(("address", self.address))
        if command == dismiss.id:
            facts.append(("notice", self.data["not_applied"]))
        return Subject("update", command, tuple(facts))


def _snapshot():
    version = _read("api_version", "/api/version")
    running = version.get("version")
    if not isinstance(running, str) or not VERSION.fullmatch(running):
        raise Refused("unavailable", "Check the running version and try again.")
    tag, error = _offer(version)
    return Snapshot(running, tag, error, _read("update_install_state", PATH))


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
    desktop = actions if call.access.host in DESKTOP else {}
    reason = data["not_in_place"] or ""
    if local and call.access.host not in DESKTOP and not reason:
        reason = "Install, restart and go back from the app's own window."
    progress = data["progress"]
    said = data["said"]
    if said:
        said = _masked(said) if local else REMOTE
        if local and data["phase"] == "failed" and data["tag"] and TAG.fullmatch(data["tag"]):
            name = update_select.expected_asset_name(data["tag"], "windows-x64")
            if name not in said:
                said = f"{name}: {said}"
    result = State(
        running=snapshot.running, build=data["build"], offered=snapshot.check_error or snapshot.offered,
        release=actions.get(release.id), phase=data["phase"], said=said or "",
        progress=f"{progress['done']} of {progress['total']} bytes." if progress else "",
        not_in_place=reason, replaces=data["replaces"],
        download=desktop.get(download.id), restart=desktop.get(restart.id), rollback=desktop.get(rollback.id),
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


def _download_review(call, request):
    return (f"Download {request.tag} from GitHub. "
            "This only downloads and checks it. The restart is a separate step.")


@install.action("updates.download", WRITES, ADMIN, SHARES, label="Download and check update",
                menu=MENU, needs=LOCAL, hosts=DESKTOP, context=("document",),
                subjects=_subjects, review=_download_review)
def download(call, request: Target) -> Change:
    _reviewed(call, request)
    result = _post("update_install_start", "", {"confirm": "install-update", "tag": request.tag}, 202)
    if result.get("phase") not in ("downloading", "staged", "failed") or result.get("tag") != request.tag:
        raise Uncertain(UNKNOWN)
    if not isinstance(result.get("said"), str) or not result["said"]:
        raise Uncertain(UNKNOWN)
    return Change(f"Download requested for {request.tag}.")


def _restart_review(call, request):
    snapshot = _reviewed(call, request)
    if snapshot.data["phase"] == "handed_over":
        return f"{request.tag} was handed over. Ask again to close version {snapshot.running} when safe?"
    return (f"Replace version {snapshot.running} with {request.tag}? {snapshot.data['replaces']} "
            "Settings stay as they are. The app closes when no work would be cut, and starts again. "
            "Whether it was put in place is known only at the next start.")


def _back_review(call, request):
    if _reviewed(call, request).data["phase"] == "going_back":
        return f"Version {request.to} was handed over. Ask again to close version {request.running} when safe?"
    return (f"Go back to version {request.to}? It takes the place of version {request.running}, "
            f"the one running now, and version {request.running} is kept beside it in its turn. "
            "Settings stay as they are. The app closes when no work would be cut, and starts again.")


def _closing(result, phase, target):
    tag = result.get("tag")
    close = result.get("close")
    if (result.get("phase") != phase or not isinstance(tag, str) or not TAG.fullmatch(tag)
            or not isinstance(close, dict) or not isinstance(close.get("work"), list)
            or not isinstance(close.get("error"), str) or type(close.get("may_close")) is not bool):
        raise Uncertain(UNKNOWN)
    work = []
    for row in close["work"]:
        if not isinstance(row, dict) or not all(isinstance(row.get(field), str) for field in
                                                 ("kind", "relation", "target", "phase", "consequence")):
            raise Uncertain(UNKNOWN)
        work.append(_masked(f"{row['kind']} {row['relation']} {row['target']} ({row['phase']}). "
                            f"{row['consequence']}"))
    message = f"{tag} was handed over."
    if tag != target:
        message = f"{tag} was handed over instead of the reviewed {target}."
    if work:
        message += " The app will close when this work is safe to leave."
    message += " Whether it was put in place is known only at the next start."
    return Closing(message, work, _masked(close["error"]))


@install.action("updates.restart", WRITES, ADMIN, label="Restart when safe", menu=MENU,
                needs=LOCAL, hosts=DESKTOP, context=("document",), subjects=_subjects, review=_restart_review)
def restart(call, request: Target) -> Closing:
    _reviewed(call, request)
    result = _post("update_install_restart", "/restart", {"confirm": "restart-to-install"})
    return _closing(result, "handed_over", request.tag)


@install.action("updates.rollback", WRITES, ADMIN, label="Go back to the kept version", menu=MENU,
                needs=LOCAL, hosts=DESKTOP, context=("document",), subjects=_subjects, review=_back_review)
def rollback(call, request: Versions) -> Closing:
    _reviewed(call, request)
    result = _post("update_install_go_back", "/go-back",
                   {"confirm": "go-back", "from": request.running, "to": request.to})
    return _closing(result, "going_back", request.to)
