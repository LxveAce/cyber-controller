"""Local report preview and approval of the exact bytes inspected on this page."""

import re
from dataclasses import dataclass
from typing import Annotated, Literal

from src.core import diagnostics
from src.ui.web.problem_reports import SEND_TO, Reports

from ..kit.commands import (
    ERASES,
    READ,
    SHARES,
    WRITES,
    Key,
    Need,
    Offer,
    Panel,
    Refused,
    Shown,
    Subject,
    Text,
    Words,
)
from ..kit.web_context import Service

NOTICE = ("Nothing is sent. The app removes names, addresses, keys and positions it recognizes. "
          "It can miss private details. Read the whole report before sharing it.")
panel = Panel("help", "problemreport", "Report a Bug", note=NOTICE, above="launch")
REPORTS = Service[Reports]("cc_problem_reports", "diagnostics service")
LOCAL = (Need("local", "Use local-only mode on this computer."),)
MENU = ("Help", "Support")
HERE = ("document", "help")
CHANGED = "The report changed. Preview it again."


@dataclass(frozen=True)
class Empty:
    pass


@dataclass(frozen=True)
class Guide:
    notice: Annotated[str, Shown(view="problem-report")]


@dataclass(frozen=True)
class Ask:
    note: Annotated[Text | None, Shown(label="What happened? (optional)")]
    logs: Annotated[Literal["none", "this_run", "log_file"] | None,
                    Words({"none": "No log (default)", "this_run": "This run, including serial output",
                           "log_file": "End of log file"})]


@dataclass(frozen=True)
class Pick:
    sha256: Annotated[Key, re.compile("[0-9a-f]{64}"), Shown(hidden=True)]
    checked: bool


@dataclass(frozen=True)
class Preview:
    body: str
    sha256: str
    size: int
    made_at: str
    logs: str
    copy: Offer
    save: Offer | None
    issue: Offer | None


@dataclass(frozen=True)
class Report:
    preview: Annotated[Preview, Shown(view="problem-report")]


@dataclass(frozen=True)
class Ready:
    sha256: str
    size: int
    url: str | None = None


@dataclass(frozen=True)
class Delivery:
    ready: Annotated[Ready, Shown(view="problem-report")]


@dataclass(frozen=True)
class Scope:
    scope: Annotated[Literal["all_ports"], Words({"all_ports": "All serial ports"}),
                     Shown(label="Earlier serial lines")]


@dataclass(frozen=True)
class Changed:
    message: Annotated[str, Shown(label="")]


def _owner(call):
    return call.user, call.document_id, call.revision


@panel.query("help.support", label="Report a Bug", menu=("Help", "Reference"), context=HERE)
def support(call, request: Empty) -> Guide:
    return Guide(NOTICE)


@panel.query("help.report", label="Preview report", menu=MENU, needs=LOCAL, context=HERE,
             classify=lambda call, request: ({READ}, set()))
def preview(call, request: Ask) -> Report:
    note = request.note or ""
    if len(note) > diagnostics.NOTE_MOST:
        raise Refused("invalid", f"The description is longer than {diagnostics.NOTE_MOST:,} "
                      "characters. Shorten it.", field="note")
    _, made = call.services.get(REPORTS).make(note, request.logs or "none", _owner(call))
    operator = call.access.role == "operator"
    pick = dict(sha256=made.sha256, checked=True)
    return Report(Preview(made.text, made.sha256, made.size, f"{made.made_at:%Y-%m-%dT%H:%M:%SZ}",
                          made.logs, copy.offer(**pick), save.offer(**pick) if operator else None,
                          issue.offer(**pick) if operator else None))


def _checked(call, request):
    if not request.checked:
        raise Refused("invalid", "Preview the report and check it for private information first.")
    try:
        made = call.services.get(REPORTS).check(_owner(call), request.sha256)
    except ValueError as error:
        raise Refused("conflict", CHANGED) from error
    if made is None:
        raise Refused("missing", "This report is no longer kept. Make it again.")
    return made


def _subject(call, made):
    facts = (("size", str(made.size)), ("made", made.made_at.isoformat()))
    if call.command["id"] == "help.issue":
        facts += (("destination", SEND_TO),)
    return Subject("report", made.sha256, facts)


def _subjects(call, request):
    return (_subject(call, _checked(call, request)),)


def _approved(call, request):
    made = _checked(call, request)
    if _subject(call, made).encode() not in call.subjects:
        raise Refused("stale", CHANGED)
    return made


def _save_review(call, request):
    made = _approved(call, request)
    return (f"Save the reviewed report from {made.made_at:%Y-%m-%d %H:%M:%S UTC} "
            f"({made.size} bytes) as cyber-controller-bugreport.txt? "
            "It may still contain private information.")


def _issue_review(call, request):
    _approved(call, request)
    return ("Contact GitHub to open a blank public issue form? No report text is included. "
            "Issues are public.\n" + SEND_TO)


@panel.query("help.copy", label="Copy to Clipboard", menu=MENU, needs=LOCAL, context=HERE)
def copy(call, request: Pick) -> Delivery:
    made = _checked(call, request)
    return Delivery(Ready(made.sha256, made.size))


@panel.action("help.save", WRITES, label="Save to File…", menu=MENU, needs=LOCAL,
              context=HERE, subjects=_subjects, review=_save_review)
def save(call, request: Pick) -> Delivery:
    made = _approved(call, request)
    return Delivery(Ready(made.sha256, made.size))


@panel.action("help.issue", SHARES, label="Open GitHub Issue", menu=MENU, needs=LOCAL,
              context=HERE, subjects=_subjects, review=_issue_review)
def issue(call, request: Pick) -> Delivery:
    made = _approved(call, request)
    return Delivery(Ready(made.sha256, made.size, SEND_TO))


def _history(call, request):
    try:
        return (Subject(request.scope, call.services.get(REPORTS).generation()),)
    except LookupError as error:
        raise Refused("unavailable", "Serial history is unavailable.") from error


def _history_review(call, request):
    return ("Exclude all serial lines received by the time this runs on every port from future "
            "reports? You cannot undo this. Existing reports, logs and displays stay unchanged.")


@panel.action("terminal.exclude", ERASES, label="Exclude earlier serial lines", menu=("File",),
              needs=LOCAL, context=("document",), subjects=_history, review=_history_review)
def exclude(call, request: Scope) -> Changed:
    subject, = _history(call, request)
    if subject.encode() not in call.subjects:
        raise Refused("stale", "Serial history changed. Review again.")
    try:
        call.services.get(REPORTS).exclude(request.scope, subject.key)
    except LookupError as error:
        raise Refused("stale", "Serial history changed. Review again.") from error
    return Changed("Future reports will use only new serial lines from all ports.")
