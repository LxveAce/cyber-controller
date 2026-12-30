"""Read local update evidence or ask the running service for the public release list."""

import re
from dataclasses import dataclass
from typing import Annotated

from src.ui.web.upkeep import Reading, Upkeep

from ..kit.commands import SHARES, Key, Need, Panel, Reply, Run, Shown, Subject
from ..kit.web_context import Service

MENU = ("Tools", "Settings", "Updates")
LOCAL = (Need("local", "Use this computer in local-only mode."),)
SERVICE: Service[Upkeep] = Service("cc_upkeep", "update service")
upkeep = Panel("updates", "upkeep", "Releases and local build", above="wire-versions",
               note="No device required. Checking releases contacts GitHub. It never installs anything. "
                    "If a reply is lost, refresh local status before trying again.")
Pair = Annotated[Key, re.compile(r"[0-9a-f]{32}\.[0-9a-f]{32}"), Shown(hidden=True)]


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Watch:
    operation: Pair | None


@dataclass(frozen=True)
class Accepted:
    status: Annotated[str, Shown(label="")]
    run: Annotated[Run | None, Shown(hidden=True)]


def _subject(call, request):
    return (Subject("release-check", call.services.get(SERVICE).runtime_id()),)


def _review(call, request):
    return ("Ask GitHub for this app's public release list. This shares your network address. "
            "No project files or credentials are sent. Nothing is downloaded, installed or restarted.")


def _check(call) -> Accepted:
    runtime_id = call.subjects[0].removeprefix("release-check:")
    admitted = call.services.get(SERVICE).check(runtime_id)
    outcome = admitted.outcome
    if outcome.reason == "cooldown":
        seconds = outcome.retry_after_seconds
        return Accepted("Try again in 1 second." if seconds == 1 else f"Try again in {seconds} seconds.", None)
    if outcome.reason == "closed":
        return Accepted("The update service has closed.", None)
    status = {
        "started": "Check queued.",
        "coalesced": "Following a check already running.",
        "recent": "GitHub answered less than a minute ago. Showing that answer. Nothing was sent.",
    }[outcome.reason]
    pair = f"{admitted.view.runtime_id}.{admitted.view.operation_id}"
    return Accepted(status, Run(pair, status, follow=read.offer(operation=pair)))


@upkeep.action("upkeep.check", SHARES, label="Check releases", menu=MENU, needs=LOCAL,
               context=("document",), subjects=_subject, review=_review)
def check(call, request: Empty) -> Accepted:
    return _check(call)


@upkeep.action("updates.check", SHARES, label="Check now", menu=MENU, needs=LOCAL,
               context=("document",), subjects=_subject, review=_review)
def check_now(call, request: Empty) -> Accepted:
    return _check(call)


@upkeep.query("upkeep.read", label="Refresh local status", menu=MENU, context=("document",), load="open")
def read(call, request: Watch) -> Reply[Reading]:
    local = call.access.role == "operator" and call.access.capabilities.get("local") is True
    data = call.services.get(SERVICE).read(request.operation, local=local)
    if data.check.active or data.check.retry_seconds:
        return Reply(data, again=1, expires=5)
    if local and data.build.state != "unsupported":
        return Reply(data, again=10, expires=30)
    return Reply(data)
