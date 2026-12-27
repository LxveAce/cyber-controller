"""Release checks and observations of the running copy for Settings > Updates."""

from dataclasses import dataclass
from typing import Annotated

from src import version
from src.core.installed_change import InstalledChange
from src.core.update_checker import (
    AVAILABLE,
    CheckWindow,
    OperationRequest,
    OperationView,
    UpdateChecker,
)
from src.ui.web.workspace.kit.commands import Offer, Refused, Shown

_FAILURES = {
    "offline": "GitHub could not be reached.",
    "timeout": "GitHub did not answer in time.",
    "rate_limited": "GitHub asks for a wait.",
    "http_error": "GitHub refused the request.",
    "too_large": "The release list was too large to read.",
    "payload": "The release list could not be read.",
}
_CAUTIONS = {
    "draft": "The check could not confirm publication.",
    "prerelease": "The check could not confirm stable release status.",
}
_RUNNING = "Checking releases. You can keep working."
_RETIRED = "The update service stopped before an answer."
_UNAVAILABLE = "The update service is unavailable."


@dataclass(frozen=True)
class Answer:
    when: Annotated[str, Shown(label="Checked")]
    status: Annotated[str, Shown(label="")]
    tag: Annotated[str | None, Shown(label="Release", empty="No tag")]
    behind: Annotated[int | None, Shown(label="Behind", empty="Unknown")]
    caution: Annotated[str, Shown(label="", tone="warning")]


@dataclass(frozen=True)
class Check:
    status: Annotated[str, Shown(label="")]
    active: Annotated[str, Shown(label="")]
    asked: Annotated[Answer | None, Shown(label="Check result", empty="No result yet.")]
    last_good: Annotated[Answer | None, Shown(label="Last success", empty="No successful check this session.")]
    retry_seconds: Annotated[int, Shown(label="Ask again in", unit="s")]
    retry: Offer | None
    latest: Offer | None


@dataclass(frozen=True)
class Build:
    running: Annotated[str, Shown(label="Running")]
    state: Annotated[str, Shown(hidden=True)]
    observed: Annotated[str, Shown(label="Checked")]
    description: Annotated[str, Shown(label="")]


@dataclass(frozen=True)
class Reading:
    check: Annotated[Check, Shown(label="")]
    build: Annotated[Build, Shown(label="Local build")]


def _answer(view: OperationView | None) -> Answer | None:
    if view is None or view.result is None:
        return None
    result = view.result
    if result.error_code:
        return Answer(result.checked_at, _FAILURES[result.error_code], None, None, "")
    status = "A newer release is listed." if result.state == AVAILABLE else "No newer release is listed."
    tag = result.latest_tag
    if tag is not None:
        try:
            version.parse_release_tag(tag)
        except ValueError:
            tag = "Unrecognized release tag."
    return Answer(result.checked_at, status, tag, result.behind, _CAUTIONS.get(result.refused_by, ""))


class Upkeep:
    def __init__(self, checker: UpdateChecker | None, close_hold):
        self._checker = checker
        self._close_hold = close_hold
        self._watch = InstalledChange.capture()

    def runtime_id(self) -> str:
        if self._checker is None or not self._checker.window(None, None).ready:
            raise Refused("unavailable", _UNAVAILABLE)
        return self._checker.runtime_id

    def check(self, runtime_id: str) -> OperationRequest:
        if self.runtime_id() != runtime_id:
            raise Refused("stale", "The update service changed. Review the check again.")
        return self._checker.request_operation()

    def _build(self, local: bool) -> Build:
        if not local:
            return Build(version.__version__, "", "", "Review local changes on the operator's computer.")
        observation = self._watch.sample()
        words = [observation.reason]
        if self._watch.kind == "source":
            words.append("Only the version file is watched.")
        elif self._watch.kind == "onedir":
            words.append("Only the program file is watched, not the files beside it.")
        if observation.state == "changed":
            if self._close_hold.has_window:
                words.append("To use it, open Settings > Preferences, choose Review exit, then start the app again.")
            else:
                words.append("Stop the app where you started it, then start it again.")
            words.append("What the new file holds has not been checked.")
        return Build(version.__version__, observation.state, observation.observed, " ".join(words))

    def read(self, operation: str | None, *, local: bool) -> Reading:
        from src.ui.web.workspace.handlers.update_upkeep import check, read

        build = self._build(local)
        pair = operation.split(".") if operation else (None, None)
        window = (self._checker.window(*pair) if self._checker is not None
                  else CheckWindow("", None, None, None, None, 0, False))
        view = window.selected if operation else window.terminal
        status = "" if window.ready else _UNAVAILABLE
        active = _RUNNING if window.active else ""
        retry = latest = None
        seconds = window.retry_seconds
        if operation and view is None:
            status = "That check is no longer available. Show the latest result."
            if local:
                latest = read.select(operation=None, label="Show latest")
        elif view and view.phase == "retired":
            status = _RETIRED
        elif (view and view.result and view.result.error_code and local
              and window.ready and not window.active):
            blocked = "Ask again in 1 second." if seconds == 1 else f"Ask again in {seconds} seconds."
            retry = check.offer(label="Retry check", blocked=blocked if seconds else "")
        return Reading(Check(status, active, _answer(view), _answer(window.answered),
                             seconds, retry, latest), build)
