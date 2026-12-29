"""A job that writes, erases or reads a board comes to one of four outcomes. Its words and its last
event say no more than was seen of the run.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from dataclasses import FrozenInstanceError, replace
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple, get_args

import pytest

from src.core import flash_core, flash_engine, tool_process
from src.core.firmware import pipeline
from src.core.firmware.backend import Commit, Stages, Verdict, by_exit_code
from src.core.firmware.outcome import Failed, Outcome, Performed, Refused, Unknown, Written
from src.core.firmware.pipeline import JobKind, Result, _conclude
from src.core.firmware.toolrun import (
    CutBy,
    CutShort,
    Ended,
    NotSeenGone,
    NotStarted,
    StoppedBeforeStart,
    ToolEnd,
    commit_of,
)
from src.core.tool_process import RawLine

ROOT = Path(__file__).resolve().parent.parent
RECORD = json.loads((ROOT / "tests/golden/flash/endings/esptool.json").read_text(encoding="utf-8"))

JOBS = get_args(JobKind)
WRITES = tuple(job for job in JOBS if job != "backup")
CUTS = get_args(CutBy)

NOT_DONE = {"flash": "Nothing was written.", "flash-file": "Nothing was written.",
            "restore": "Nothing was written.", "erase": "Nothing was erased.",
            "backup": "No backup was made."}
FAILED = {"flash": "Flash failed.", "flash-file": "Flash failed.", "restore": "Restore failed.",
          "erase": "Erase failed.", "backup": "Backup failed."}
NEW_FIRMWARE = ("The tool had begun to write and was not seen to finish. The board may hold part "
                "of the new firmware.")
NOT_FINISHED = {
    "flash": NEW_FIRMWARE,
    "flash-file": NEW_FIRMWARE,
    "restore": ("The tool had begun to write and was not seen to finish. The board may hold part "
                "of the backup."),
    "erase": ("The tool had begun to erase and was not seen to finish. Part of what was on the "
              "board may be gone."),
}
NEW_FIRMWARE_HELD = ("The tool had begun to write. It ended, but something it started kept its "
                     "output open, so its result is not known. The board may hold part of the new "
                     "firmware.")
#: The same where the tool ended by itself, something it started kept its output open, and all of
#: it was seen gone.
OUTPUT_HELD = {
    "flash": NEW_FIRMWARE_HELD,
    "flash-file": NEW_FIRMWARE_HELD,
    "restore": ("The tool had begun to write. It ended, but something it started kept its output "
                "open, so its result is not known. The board may hold part of the backup."),
    "erase": ("The tool had begun to erase. It ended, but something it started kept its output "
              "open, so its result is not known. Part of what was on the board may be gone."),
    "backup": ("No backup was made. The tool ended, but something it started kept its output "
               "open."),
}
MAY_WRITE = ("The tool had begun to write. The app could not see it end, and it may still be "
             "writing. Leave the board connected.")
#: The same where the tool, or something it started, was not seen gone.
MAY_GO_ON = {
    "flash": MAY_WRITE,
    "flash-file": MAY_WRITE,
    "restore": MAY_WRITE,
    "erase": ("The tool had begun to erase. The app could not see it end, and it may still be "
              "erasing. Leave the board connected."),
}
CHANGED = ("A file for this write changed while the tool ran. What is on the board may not be what "
           "the app checked.")
NOT_CONFIRMED = "The app could not confirm that the files for this write stayed the same."
SENTENCES = {
    ("stopped", "no_write_seen"): ("The tool was stopped. No write was observed; whether the board "
                                   "changed is not known."),
    ("stopped", "nothing_told"): "The tool was stopped. Whether the board changed is not known.",
    ("ended", "no_write_seen"): ("The tool ended without a result. No write was observed; whether "
                                 "the board changed is not known."),
    ("ended", "nothing_told"): ("The tool ended without a result. Whether the board changed is not "
                                "known."),
    ("not gone", "no_write_seen"): ("The app could not see the tool end, and it may still hold the "
                                    "port. No write was observed so far; whether the board changed "
                                    "is not known."),
    ("not gone", "nothing_told"): ("The app could not see the tool end, and it may still hold the "
                                   "port. Whether the board changed is not known."),
}

STAGES = {"send": Stages(before=("Connecting",), writing=(r"Block \d+ sent",),
                         stopped_before=("No port",))}
SEND = ("demo", "send", "app.bin")
#: What the tool said, by what its lines tell where it ended by itself and was seen gone.
SAID = {
    Commit.BEGUN: ("Connecting", "Block 1 sent"),
    Commit.NOT_BEGUN: ("Connecting", "No port"),
    Commit.NOT_TOLD: ("Connecting", "What is this?"),
}
NOT_SEEN_TO_BEGIN = (SAID[Commit.NOT_BEGUN], SAID[Commit.NOT_TOLD])
WORDS = "The tool said why."
BAD = Verdict(False, message=WORDS)
#: What an end holds of a tool that nobody read to its end.
UNREAD = RawLine("", False)


def lines(said, *, read: bool = True) -> dict:
    """The lines of an end, each to its line end, and all of them where they were *read*."""
    printed = tuple(RawLine(line, True) for line in said)
    return {"said": tuple(said), "printed": printed if read else (*printed, UNREAD)}


def ended(code: int, said, changed=(), unsure=False) -> Ended:
    return Ended(code, changed=changed, unsure=unsure, **lines(said))


def cut_short(by: CutBy, said, gone: bool, changed=(), unsure=False) -> CutShort:
    return CutShort(by, gone=gone, changed=changed, unsure=unsure,
                    **lines(said, read=by != "app error"))


def not_seen_gone(code: int, said, changed=(), unsure=False) -> NotSeenGone:
    return NotSeenGone(code, changed=changed, unsure=unsure, **lines(said))


def concluded(job: JobKind, end: ToolEnd | Performed, verdict: Verdict | None = None,
              stages: dict | None = STAGES) -> tuple[Outcome, tuple[str, ...]]:
    """The outcome of *end*, and what the lines of the run get. Only a tool that ended by itself
    and was seen gone is judged, so asking for a *verdict* on another end fails."""
    def judged(of: Ended) -> Verdict:
        assert of is end and verdict is not None, f"a verdict was asked for {of}"
        return verdict

    return _conclude(job, end, ended=judged, stages=stages, command=SEND)


@pytest.mark.parametrize("job", JOBS)
def test_a_tool_that_never_started_did_nothing(job):
    assert concluded(job, NotStarted("The program demo could not be started.")) == (
        Refused(f"{NOT_DONE[job]} The program demo could not be started.", why=""), ())
    assert concluded(job, StoppedBeforeStart()) == (
        Refused(f"Cancelled. {NOT_DONE[job]}", why="cancelled"), ())


@pytest.mark.parametrize("verified", [True, False])
@pytest.mark.parametrize("message", ["", WORDS])
@pytest.mark.parametrize("commit", Commit)
@pytest.mark.parametrize("code", [0, 1])
@pytest.mark.parametrize("job", WRITES)
def test_a_good_verdict_is_a_write_where_nothing_speaks_against_it(
        job, code, commit, message, verified):
    """The lines that say that nothing began win. Without a line of the write a good end shows
    none, unless the tool compared the board with its file."""
    end, good = ended(code, SAID[commit]), Verdict(True, verified, message)
    told = (message,) if message else ()

    assert commit_of(end, STAGES, SEND) is commit
    assert concluded(job, end, good) == (
        (Refused(NOT_DONE[job], why=""), told) if commit is Commit.NOT_BEGUN
        else (Written(verified, message), ()) if commit is Commit.BEGUN or verified
        else (Unknown(SENTENCES["ended", "no_write_seen"], observed="no_write_seen"), told))


@pytest.mark.parametrize("stages", [
    None, {}, {"read": STAGES["send"]}, {"send": Stages(before=("Connecting",))},
], ids=["no table", "an empty one", "another command", "no line of a write"])
@pytest.mark.parametrize("commit", Commit)
@pytest.mark.parametrize("job", WRITES)
def test_a_good_verdict_stands_where_no_table_names_a_line_of_the_write(job, commit, stages):
    assert concluded(job, ended(0, SAID[commit]), Verdict(True, message=WORDS), stages) == (
        Written(False, WORDS), ())


@pytest.mark.parametrize("commit", Commit)
@pytest.mark.parametrize("job", WRITES)
def test_a_good_verdict_that_says_it_wrote_needs_no_line_of_the_write(job, commit):
    assert concluded(job, ended(0, SAID[commit]), Verdict(True, wrote=True)) == (
        Written(False), ())


@pytest.mark.parametrize("said, expected", [
    (("Connecting", "Block 1 sent"), Written(False)),
    ((), Unknown(SENTENCES["ended", "nothing_told"])),
])
@pytest.mark.parametrize("job", WRITES)
def test_a_last_line_that_was_cut_off_changes_no_good_end(job, said, expected):
    end = ended(0, said)
    cut = replace(end, printed=(*end.printed, RawLine("Do", False)))

    assert concluded(job, cut, Verdict(True)) == (expected, ())
    assert concluded(job, cut, Verdict(True, True)) == (Written(True), ())
    assert concluded(job, cut, Verdict(True), stages=None) == (Written(False), ())


@pytest.mark.parametrize("code", [0, 1])
@pytest.mark.parametrize("job", WRITES)
def test_a_bad_verdict_failed_only_where_the_lines_or_the_verdict_show_a_write(job, code):
    begun, not_begun, not_told = (ended(code, SAID[commit]) for commit in (
        Commit.BEGUN, Commit.NOT_BEGUN, Commit.NOT_TOLD))

    assert concluded(job, begun, BAD) == (Failed(f"{FAILED[job]} {WORDS}"), ())
    assert concluded(job, not_begun, BAD) == (Refused(f"{NOT_DONE[job]} {WORDS}", why=""), ())
    assert concluded(job, not_told, BAD) == (
        Unknown(SENTENCES["ended", "no_write_seen"], observed="no_write_seen"), (WORDS,))
    for end in (begun, not_begun, not_told):
        assert concluded(job, end, BAD, stages=None) == (
            Unknown(SENTENCES["ended", "nothing_told"]), (WORDS,))


@pytest.mark.parametrize("stages", [STAGES, None], ids=["a table", "no table"])
@pytest.mark.parametrize("commit", Commit)
@pytest.mark.parametrize("job", WRITES)
def test_a_verdict_that_says_it_wrote_comes_before_the_lines(job, commit, stages):
    end = ended(0, SAID[commit])

    assert concluded(job, end, replace(BAD, wrote=True), stages) == (
        Failed(f"{FAILED[job]} {WORDS}"), ())


@pytest.mark.parametrize("job", WRITES)
def test_a_bad_verdict_with_no_words_adds_none(job):
    bad = Verdict(False)

    assert concluded(job, ended(1, SAID[Commit.BEGUN]), bad) == (Failed(FAILED[job]), ())
    assert concluded(job, ended(1, SAID[Commit.NOT_BEGUN]), bad) == (
        Refused(NOT_DONE[job], why=""), ())
    assert concluded(job, ended(1, SAID[Commit.NOT_TOLD]), bad) == (
        Unknown(SENTENCES["ended", "no_write_seen"], observed="no_write_seen"), ())


@pytest.mark.parametrize("gone", [True, False])
@pytest.mark.parametrize("by", CUTS)
@pytest.mark.parametrize("job", WRITES)
def test_a_run_cut_short_failed_only_where_it_had_begun(job, by, gone):
    stopped = "" if by == "app error" else by
    how, begun = ("not gone", MAY_GO_ON) if not gone else (
        ("ended", OUTPUT_HELD) if by == "output held" else ("stopped", NOT_FINISHED))
    observed = "no_write_seen" if by != "app error" else "nothing_told"

    assert concluded(job, cut_short(by, SAID[Commit.BEGUN], gone)) == (
        Failed(begun[job], stopped), ())
    for said in NOT_SEEN_TO_BEGIN:
        end = cut_short(by, said, gone)
        assert commit_of(end, STAGES, SEND) is Commit.NOT_TOLD
        assert concluded(job, end) == (
            Unknown(SENTENCES[how, observed], stopped, observed), ())
        assert concluded(job, end, stages=None) == (
            Unknown(SENTENCES[how, "nothing_told"], stopped), ())


@pytest.mark.parametrize("code", [0, 1])
@pytest.mark.parametrize("job", WRITES)
def test_a_tool_not_seen_gone_failed_only_where_it_had_begun(job, code):
    assert concluded(job, not_seen_gone(code, SAID[Commit.BEGUN])) == (
        Failed(MAY_GO_ON[job], "not gone"), ())
    for said in NOT_SEEN_TO_BEGIN:
        end = not_seen_gone(code, said)
        assert commit_of(end, STAGES, SEND) is Commit.NOT_TOLD
        assert concluded(job, end) == (
            Unknown(SENTENCES["not gone", "no_write_seen"], "not gone", "no_write_seen"), ())
        assert concluded(job, end, stages=None) == (
            Unknown(SENTENCES["not gone", "nothing_told"], "not gone"), ())


@pytest.mark.parametrize("job", WRITES)
def test_a_door_inside_the_app_says_itself_how_its_write_ended(job):
    assert concluded(job, Performed(True, Commit.BEGUN, verified=True, message=WORDS)) == (
        Written(True, WORDS), ())
    for opened in (True, False):
        assert concluded(job, Performed(False, Commit.NOT_BEGUN, opened, message=WORDS)) == (
            Refused(WORDS, why="", opened=opened), ())
    assert concluded(job, Performed(False, Commit.BEGUN, opened=True, message=WORDS)) == (
        Failed(WORDS), ())


@pytest.mark.parametrize("job", WRITES)
def test_a_door_with_no_words_for_a_bad_end_still_says_what_it_was(job):
    for opened in (True, False):
        assert concluded(job, Performed(False, Commit.NOT_BEGUN, opened)) == (
            Refused(NOT_DONE[job], why="", opened=opened), ())
    assert concluded(job, Performed(False, Commit.BEGUN)) == (Failed(FAILED[job]), ())


@pytest.mark.parametrize("job", WRITES)
@pytest.mark.parametrize("found, words", [
    ({"changed": ("app",)}, CHANGED), ({"changed": ("folder",)}, CHANGED),
    ({"unsure": True}, NOT_CONFIRMED), ({"changed": ("app",), "unsure": True}, CHANGED),
], ids=["changed", "a file more", "not looked at", "both"])
def test_what_became_of_the_files_is_in_the_outcome_only_where_something_was_written(
        job, found, words):
    begun, not_begun, not_told = (ended(0, SAID[commit], **found) for commit in (
        Commit.BEGUN, Commit.NOT_BEGUN, Commit.NOT_TOLD))

    assert concluded(job, begun, Verdict(True, message=WORDS)) == (Failed(words), (WORDS,))
    assert concluded(job, not_told, Verdict(True, True, WORDS)) == (Failed(words), (WORDS,))
    assert concluded(job, begun, Verdict(True)) == (Failed(words), ())
    assert concluded(job, begun, BAD) == (Failed(f"{FAILED[job]} {WORDS} {words}"), ())
    assert concluded(job, cut_short("silent", SAID[Commit.BEGUN], True, **found)) == (
        Failed(f"{NOT_FINISHED[job]} {words}", "silent"), ())
    assert concluded(job, not_seen_gone(0, SAID[Commit.BEGUN], **found)) == (
        Failed(f"{MAY_GO_ON[job]} {words}", "not gone"), ())
    assert concluded(job, not_begun, BAD) == (
        Refused(f"{NOT_DONE[job]} {WORDS}", why=""), (words,))
    assert concluded(job, not_begun, Verdict(True)) == (Refused(NOT_DONE[job], why=""), (words,))
    assert concluded(job, not_told, BAD) == (
        Unknown(SENTENCES["ended", "no_write_seen"], observed="no_write_seen"), (WORDS, words))
    assert concluded(job, cut_short("silent", (), True, **found)) == (
        Unknown(SENTENCES["stopped", "no_write_seen"], "silent", "no_write_seen"), (words,))
    assert concluded(job, not_seen_gone(0, (), **found)) == (
        Unknown(SENTENCES["not gone", "no_write_seen"], "not gone", "no_write_seen"), (words,))


@pytest.mark.parametrize("commit", Commit)
def test_a_backup_is_made_or_not_whatever_the_lines_tell_of_a_write(commit, monkeypatch):
    for name in ("commit_of", "observed_in"):
        monkeypatch.setattr(pipeline, name, lambda *asked: pytest.fail("a backup has no commit"))
    said = SAID[commit]
    not_gone = tool_process.NOT_SEEN_GONE

    for changed in ((), ("app",)):
        for verified in (True, False):
            assert concluded("backup", ended(1, said, changed),
                             Verdict(True, verified, WORDS)) == (Written(verified, WORDS), ())
        assert concluded("backup", ended(0, said, changed), BAD) == (
            Failed(f"Backup failed. {WORDS}"), ())
        assert concluded("backup", not_seen_gone(0, said, changed)) == (
            Failed(f"No backup was made. {not_gone}", "not gone"), ())
        for by in CUTS:
            words = {"cancelled": "Cancelled. No backup was made.",
                     "output held": OUTPUT_HELD["backup"]}.get(
                by, "No backup was made. The app stopped the tool before it was done.")
            stopped = "" if by == "app error" else by
            assert concluded("backup", cut_short(by, said, True, changed)) == (
                Failed(words, stopped), ())
            if by != "cancelled":
                words = "No backup was made."
            assert concluded("backup", cut_short(by, said, False, changed)) == (
                Failed(f"{words} {not_gone}", stopped), ())


def test_a_door_that_made_no_backup_failed_whether_or_not_it_began():
    assert concluded("backup", Performed(True, Commit.BEGUN, verified=True, message=WORDS)) == (
        Written(True, WORDS), ())
    for began, opened in product((Commit.BEGUN, Commit.NOT_BEGUN), (True, False)):
        assert concluded("backup", Performed(False, began, opened, message=WORDS)) == (
            Failed(f"Backup failed. {WORDS}"), ())


def every_end() -> Iterator[tuple[ToolEnd | Performed, Verdict | None]]:
    """Each kind of end with each thing it can hold, and each verdict there can be on it."""
    yield NotStarted("The program demo could not be started."), None
    yield StoppedBeforeStart(), None
    for ok, verified, wrote, message in product((True, False), (True, False), (True, False),
                                                ("", WORDS)):
        for code, said, changed in product((0, 1), (*SAID.values(), ()), ((), ("app",))):
            yield ended(code, said, changed), Verdict(ok, verified, message, wrote)
    for said, changed in product(SAID.values(), ((), ("app",))):
        for by, gone in product(CUTS, (True, False)):
            yield cut_short(by, said, gone, changed), None
        for code in (0, 1):
            yield not_seen_gone(code, said, changed), None
    for opened, message in product((True, False), ("", WORDS)):
        yield Performed(True, Commit.BEGUN, opened, True, message), None
        yield Performed(False, Commit.BEGUN, opened, False, message), None
        yield Performed(False, Commit.NOT_BEGUN, opened, False, message), None


@pytest.mark.parametrize("stages", [STAGES, None], ids=["a table", "no table"])
@pytest.mark.parametrize("job", JOBS)
def test_what_holds_for_every_end(job, stages):
    seen = Counter()
    for end, verdict in every_end():
        outcome, _ = concluded(job, end, verdict, stages)
        event = Result(job, outcome).as_event()
        wrote = event.get("started" if job == "erase" else "wrote", "no word on a write")
        seen[type(outcome)] += 1

        if isinstance(end, NotStarted | StoppedBeforeStart):
            assert isinstance(outcome, Refused), end
            assert outcome.reason not in SENTENCES.values(), end
        if isinstance(end, CutShort):
            assert not isinstance(outcome, Refused), end
        assert event["message"] or isinstance(outcome, Written), end
        # "could not see" and "not seen to finish"
        assert not ("ended" in event["message"] and "not see" in event["message"]), end
        if isinstance(end, NotSeenGone) or isinstance(end, CutShort) and not end.gone:
            assert "could not see" in event["message"], end
            assert not re.search(r"\b(ended|stopped|finished)\b", event["message"]), end
        if isinstance(outcome, Written) and job != "backup" and stages and not (
                isinstance(end, Performed) or verdict.verified or verdict.wrote):
            assert commit_of(end, stages, SEND) is Commit.BEGUN, end
        if job == "backup":
            assert not isinstance(outcome, Unknown), end
            assert wrote == "no word on a write"
        else:
            assert wrote is {Refused: False, Written: True, Failed: True,
                             Unknown: None}[type(outcome)], end
    assert set(seen) == {Refused, Written, Failed} | ({Unknown} if job != "backup" else set())


def test_a_result_is_never_true_or_false():
    for outcome in (Refused("No.", ""), Written(True), Failed("No."),
                    Unknown(SENTENCES["ended", "nothing_told"])):
        with pytest.raises(TypeError, match="four outcomes"):
            bool(Result("flash", outcome))


@pytest.mark.parametrize("record, field", [
    (Refused("No.", ""), "reason"), (Written(True), "message"), (Failed("No."), "message"),
    (Unknown(SENTENCES["ended", "nothing_told"]), "message"),
    (Performed(True, Commit.BEGUN), "ok"), (Result("flash", Written(True)), "outcome"),
], ids=lambda value: value if isinstance(value, str) else type(value).__name__)
def test_no_record_can_be_changed(record, field):
    assert not hasattr(record, "__dict__")
    with pytest.raises(FrozenInstanceError):
        setattr(record, field, getattr(record, field))


@pytest.mark.parametrize("how, observed", SENTENCES)
def test_an_unknown_takes_the_sentences_of_what_was_observed_and_no_other(how, observed):
    message = SENTENCES[how, observed]
    other = "nothing_told" if observed == "no_write_seen" else "no_write_seen"

    assert Unknown(message, observed=observed).message == message
    for wrong in ({"message": message, "observed": other},
                  {"message": message.rstrip("."), "observed": observed},
                  {"message": f"{message} Try again.", "observed": observed},
                  {"message": "Cancelled.", "observed": observed},
                  {"message": message, "observed": "written"}):
        with pytest.raises(ValueError):
            Unknown(**wrong)


def test_an_unknown_was_told_nothing_unless_it_says_so():
    assert Unknown(SENTENCES["ended", "nothing_told"]).observed == "nothing_told"
    with pytest.raises(ValueError):
        Unknown("Cancelled.")


def test_a_door_knows_whether_it_began_and_a_good_end_has_begun():
    for ok, began in ((True, Commit.NOT_TOLD), (False, Commit.NOT_TOLD), (True, Commit.NOT_BEGUN)):
        with pytest.raises(ValueError):
            Performed(ok, began)


EVERY_JOB = {"percent", "message", "done", "success", "busy", "not_read", "chip", "stopped",
             "opened", "observed"}
KEYS = {
    "flash": EVERY_JOB | {"wrote", "verified", "choose_from", "mode", "try_mode", "release",
                          "kept_copy", "not_asked", "wait_until"},
    "restore": EVERY_JOB | {"wrote", "verified"},
    "flash-file": EVERY_JOB | {"wrote", "verified"},
    "erase": EVERY_JOB | {"started"},
    "backup": EVERY_JOB | {"name", "size", "sha256", "size_detected"},
}
OUTCOMES = {
    "refused": Refused("Nothing was written.", "busy", chip="esp32", opened=True, try_mode="app",
                       choose_from=(SimpleNamespace(name="a.bin", label="Board A", chip="esp32"),
                                    SimpleNamespace(name="b.bin", label="Board B", chip="esp32"))),
    "written": Written(True, "Done."),
    "failed": Failed("Failed.", "silent"),
    "unknown": Unknown(SENTENCES["stopped", "no_write_seen"], "timed out", "no_write_seen"),
}


def result(job: JobKind, outcome: Outcome, **known) -> dict:
    """The event of a job of which everything there is to know is known."""
    return Result(job, outcome, **{
        "chip": "esp32s3", "not_read": "not read", "mode": "full", "made": "board.bin",
        "size": 4194304, "size_detected": True, "sha256": "a" * 64, "release": "v1.2",
        "kept_copy": "2030-01-02T03:04:05Z", "not_asked": "offline",
        "wait_until": "2030-01-02T04:00:00Z", **known}).as_event()


@pytest.mark.parametrize("outcome", OUTCOMES.values(), ids=OUTCOMES)
@pytest.mark.parametrize("job", JOBS)
def test_the_last_event_has_the_fields_of_its_job(job, outcome):
    assert result(job, outcome).keys() == KEYS[job]
    assert Result(job, outcome).as_event().keys() == KEYS[job]
    assert result(job, outcome, backup_name="before.bin").keys() == (
        KEYS[job] | ({"backup_name"} if job == "flash" else set()))


def test_a_flash_that_was_refused_says_all_there_is_to_choose():
    assert result("flash", OUTCOMES["refused"], chip="") == {
        "percent": 0, "message": "Nothing was written.", "done": True, "success": False,
        "busy": True, "not_read": "not read", "chip": "esp32", "stopped": "", "opened": True,
        "observed": "", "wrote": False, "verified": False, "mode": "full", "try_mode": "app",
        "choose_from": [{"name": "a.bin", "label": "Board A"},
                        {"name": "b.bin", "label": "Board B"}],
        "release": "", "kept_copy": "", "not_asked": "offline",
        "wait_until": "2030-01-02T04:00:00Z"}
    assert result("flash", OUTCOMES["refused"])["chip"] == "esp32s3"


def test_a_flash_that_wrote_names_the_release_of_what_it_wrote():
    assert result("flash", OUTCOMES["written"], backup_name="before.bin") == {
        "percent": 100, "message": "Done.", "done": True, "success": True, "busy": False,
        "not_read": "not read", "chip": "esp32s3", "stopped": "", "opened": False, "observed": "",
        "wrote": True, "verified": True, "mode": "full", "try_mode": "", "choose_from": [],
        "release": "v1.2", "kept_copy": "2030-01-02T03:04:05Z", "not_asked": "offline",
        "wait_until": "2030-01-02T04:00:00Z", "backup_name": "before.bin"}
    for outcome, release in (("refused", ""), ("failed", "v1.2"), ("unknown", "")):
        event = result("flash", OUTCOMES[outcome])
        assert (event["release"], bool(event["kept_copy"])) == (release, bool(release)), outcome
        assert event["not_asked"] == "offline"


def test_a_backup_says_what_was_made_and_nothing_of_a_write():
    assert result("backup", Written(False), backup_name="before.bin") == {
        "percent": 100, "message": "", "done": True, "success": True, "busy": False,
        "not_read": "not read", "chip": "esp32s3", "stopped": "", "opened": False, "observed": "",
        "name": "board.bin", "size": 4194304, "sha256": "a" * 64, "size_detected": True}


@pytest.mark.parametrize("job", [job for job in WRITES if job != "flash"])
@pytest.mark.parametrize("outcome, wrote, verified", [
    ("refused", False, False), ("written", True, True), ("failed", True, False),
    ("unknown", None, False)])
def test_a_write_is_true_false_or_not_known(job, outcome, wrote, verified):
    event = result(job, OUTCOMES[outcome])

    if job == "erase":
        assert event["started"] is wrote
    else:
        assert (event["wrote"], event["verified"]) == (wrote, verified)
    assert event["observed"] == ("no_write_seen" if outcome == "unknown" else "")
    assert event["stopped"] == {"failed": "silent", "unknown": "timed out"}.get(outcome, "")


def test_only_a_flash_has_words_for_a_good_end_without_any():
    assert {job: Result(job, Written(True)).as_event()["message"] for job in JOBS} == {
        **dict.fromkeys(JOBS, ""), "flash": "Flash complete"}
    for outcome in (Refused("", ""), Failed("")):
        assert Result("flash", outcome).as_event()["message"] == ""


def test_a_backup_calls_its_size_an_estimate_only_where_that_is_known():
    for detected in (True, False):
        assert result("backup", Written(False), size_detected=detected)["size_detected"] is detected
    assert Result("backup", Written(False)).as_event()["size_detected"] is None


STOPPED = (flash_core.TOOL_STOPPED_SILENT, flash_core.TOOL_STOPPED_CANCELLED,
           flash_core.TOOL_STOPPED_TIMED_OUT, flash_core.TOOL_STOPPED_OUTPUT_HELD,
           flash_core.TOOL_STOPPED_NOT_GONE)


@pytest.mark.parametrize("why, stopped", [
    *((word, word) for word in STOPPED), ("busy", ""), ("", ""), ("app error", "")])
def test_a_refusal_was_stopped_only_by_one_of_the_words_for_a_stop(why, stopped):
    event = Result("flash", Refused("Nothing was written.", why)).as_event()

    assert (event["stopped"], event["busy"]) == (stopped, why == "busy")


def test_the_words_the_older_path_says_too_are_the_same():
    assert pipeline._NOT_DONE == {
        job: flash_engine._NOT_DONE["flash" if job == "flash-file" else job] for job in JOBS}
    assert pipeline._STOPPED == set(STOPPED)


#: The recorded endings by the end their tool came to. The last two hold what this table does not
#: decide: what comes after the read of a backup, and what ends a job outside the run of a tool.
ENDINGS = {
    "not started": ["not-started"],
    "stopped before the start": ["stopped-before-start"],
    "ended well": ["ended-0", "ended-0-no-hash", "ends-in-download-mode"],
    "ended badly": ["ended-2", "ended-2-writing", "needs-more-flash"],
    "cut short": [f"{cut}{begun}{gone}" for cut in ("silent", "cancelled", "output-held")
                  for begun in ("", "-writing") for gone in ("", "-not-gone")],
    "app error": ["raises"],
    "not seen gone": ["ended-0-not-gone", "ended-2-not-gone", "ended-2-writing-not-gone"],
    "after the read": ["size-not-read", "short-file", "record-not-written"],
    "no tool": ["another-board", "port-busy", "stopped-before-mark", "image-changed", "no-digest",
                "pre-backup-cancelled", "pre-backup-silent", "raises-outside"],
}
ROWS = {"not started": 5, "stopped before the start": 5, "ended well": 11, "ended badly": 11,
        "cut short": 54, "app error": 5, "not seen gone": 14, "after the read": 3, "no tool": 24}

#: A table made up for the lines the record's stand-in prints. It proves nothing of esptool: that
#: either line comes after a write was sent is not shown here.
MADE_UP = {"write": Stages(writing=(r"Writing at 0x.+", r"Erasing flash.+"))}
VERDICTS = {
    **dict.fromkeys(ENDINGS["ended well"] + ENDINGS["after the read"],
                    lambda end: Verdict(True, "Hash of data verified." in end.said)),
    **dict.fromkeys(["ended-2", "ended-2-writing"], lambda end: Verdict(
        False, message="esptool said: No serial data received.")),
    "needs-more-flash": lambda end: Verdict(False, wrote=True, message=(
        "The firmware was written, but it needs 8MB of flash and this board has 4MB, so it will "
        "not boot. Flash a build made for a 4MB board.")),
}


class Row(NamedTuple):
    job: str
    ending: str
    place: str
    run: dict | None
    gave: dict
    last_said: str


def recorded() -> list[Row]:
    rows = []
    for job, endings in RECORD["jobs"].items():
        for ending, row in endings.items():
            (place,) = [place for place, named in ENDINGS.items() if ending in named]
            rows.append(Row("flash-file" if job == "own-file" else job, ending, place, row["run"],
                            row["gave"], (row["last_said"] or [0, ""])[1]))
    return rows


def end_of(row: Row) -> ToolEnd:
    said, gone, end = row.run["lines"], row.run["gone"], row.run["end"]
    if row.place == "not started":
        return NotStarted("The program esptool could not be started.")
    if row.place == "stopped before the start":
        return StoppedBeforeStart()
    if row.place == "app error":
        return cut_short("app error", said, gone)
    if row.place == "cut short":
        return cut_short(end, said, gone)
    return ended(end, said) if gone else not_seen_gone(end, said)


def event_of(row: Row) -> dict:
    outcome, _ = _conclude(row.job, end_of(row), stages=MADE_UP, command=("esptool", "write"),
                           ended=VERDICTS.get(row.ending, pytest.fail))
    return Result(row.job, outcome).as_event()


def message_today(row: Row) -> str:
    """The message of the event as the route makes it. Only a flash has words for an end that has
    none: its last line where that says it failed."""
    if row.gave["message"] or row.job != "flash":
        return row.gave["message"]
    return "Flash complete" if row.gave["ok"] else row.last_said


def test_every_recorded_row_has_one_place():
    assert Counter(row.place for row in recorded()) == ROWS
    assert sum(ROWS.values()) == 132


JUDGED = [row for row in recorded() if row.place != "no tool"]

#: Each flag that is another one than in the record, by its ending, as it was and as it is.
#: "wrote" stands for the "started" of an erase. A row named with its job goes before its ending.
DIFFERENT: dict[str, dict[str, tuple]] = {
    # The run was cut short and no line told of a write. That none came shows nothing.
    "silent": {"wrote": (False, None)},
    "cancelled": {"wrote": (False, None)},
    "output-held": {"wrote": (False, None), "stopped": ("silent", "output held")},
    "output-held-not-gone": {"stopped": ("silent", "output held")},
    "output-held-writing": {"stopped": ("silent", "output held")},
    "output-held-writing-not-gone": {"stopped": ("silent", "output held")},
    # A line told of a write.
    "ended-0-not-gone": {"wrote": (None, True)},
    "ended-2-writing-not-gone": {"wrote": (None, True)},
    # A bad code shows no write, and that no line told of one shows nothing. The record says of
    # every erase that failed that it was started.
    "ended-2": {"wrote": (False, None)},
    "erase/ended-2": {"wrote": (True, None)},
    "erase/raises": {"wrote": (True, None)},
    # The read ended well. That its file is no backup is found after it.
    "short-file": {"ok": (False, True)},
    "record-not-written": {"ok": (False, True)},
}


def flags(row: Row) -> dict[str, tuple]:
    """What differs in *row* between the record and the event, without the message."""
    event = event_of(row)
    here = {"ok": "success"}
    return {"wrote" if key == "started" else key: (today, event[here.get(key, key)])
            for key, today in row.gave.items()
            if key != "message" and event[here.get(key, key)] != today}


@pytest.mark.parametrize("row", JUDGED, ids=lambda row: f"{row.job}/{row.ending}")
def test_a_recorded_run_reads_as_it_did_but_for_the_listed_flags(row):
    differs = DIFFERENT.get(f"{row.job}/{row.ending}", DIFFERENT.get(row.ending, {}))
    listed = {key: values for key, values in differs.items()
              if key in row.gave or (key == "wrote" and "started" in row.gave)}

    assert flags(row) == listed
    assert {"success" if key == "ok" else key for key in row.gave} <= event_of(row).keys()


def test_so_many_rows_have_another_flag():
    found = Counter((key, *values) for row in JUDGED for key, values in flags(row).items())

    assert found == {("wrote", False, None): 15, ("wrote", None, True): 8,
                     ("wrote", True, None): 2, ("stopped", "silent", "output held"): 18,
                     ("ok", False, True): 2}
    assert sum(1 for row in JUDGED if row.place != "after the read" and flags(row)) == 39


@pytest.mark.parametrize("row", [row for row in JUDGED if row.ending.startswith("output-held")],
                         ids=lambda row: f"{row.job}/{row.ending}")
def test_a_recorded_run_with_its_output_held_open_says_what_was_seen_of_its_tool(row):
    gone = row.run["gone"]
    if row.job == "backup":
        words = (OUTPUT_HELD["backup"] if gone else
                 f"No backup was made. {tool_process.NOT_SEEN_GONE}")
    elif "-writing" in row.ending:
        words = (OUTPUT_HELD if gone else MAY_GO_ON)[row.job]
    else:
        words = SENTENCES["ended" if gone else "not gone", "no_write_seen"]

    assert event_of(row)["message"] == words


#: The rows whose message is the same word for word.
SAME_WORDS = {
    *((row.job, row.ending) for row in JUDGED
      if row.place in ("not started", "stopped before the start", "ended well")),
    ("backup", "ended-2"), ("erase", "ended-2-writing"), ("restore", "ended-2-writing"),
    ("flash-file", "ended-2-writing"),
    ("backup", "ended-0-not-gone"), ("backup", "ended-2-not-gone"),
}


def test_the_rows_that_keep_their_words_are_the_listed_ones():
    kept = {(row.job, row.ending) for row in JUDGED
            if event_of(row)["message"] == message_today(row)}

    assert kept == SAME_WORDS


def loaded_by(module: str) -> set[str]:
    """The modules of the app that a fresh interpreter has once it imported *module*."""
    run = subprocess.run(
        [sys.executable, "-c", f"import sys, {module}\n"
         "print(*(name for name in sys.modules if name.partition('.')[0] == 'src'))"],
        cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    return set(run.stdout.split())


def test_the_outcomes_need_nothing_of_the_app_but_the_commit():
    outcome = "src.core.firmware.outcome"

    assert loaded_by(outcome) - loaded_by("src.core.firmware.backend") == {outcome}


def test_the_pipeline_does_not_need_the_engine_that_will_import_it():
    assert "src.core.flash_engine" not in loaded_by("src.core.firmware.pipeline")


def test_a_run_is_not_judged_by_a_default():
    """What a caller forgot to say would have a run that did nothing told as a write."""
    given = {"ended": by_exit_code, "stages": None, "command": ()}

    assert _conclude("flash", Ended(0, ()), **given) == (Written(False), ())
    for name in given:
        with pytest.raises(TypeError, match=name):
            _conclude("flash", Ended(0, ()), **{k: v for k, v in given.items() if k != name})
