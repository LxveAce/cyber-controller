"""How the run of a tool ended is one of five records. Whether its write had begun is read from
the lines it printed, by what is known of that version and command.
"""
from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from src.core.firmware.backend import Backend, Commit, Stages, Verdict, by_exit_code
from src.core.firmware.toolrun import (
    CutShort,
    Ended,
    NotSeenGone,
    NotStarted,
    StoppedBeforeStart,
    commit_of,
    observed_in,
)
from src.core.flash_core import _plain
from tests.golden.flash.proofs import table

PORT = "PORT-OF-A-TEST"

SENDS = Stages(before=(r"Connecting\.+", r"Chip is \w+"), writing=(r"Block \d+ sent",),
               stopped_before=("No port .+", "Wrong chip"))
WIPES = Stages(before=(r"Connecting\.+",), writing=("Wiping",), stopped_before=("No port .+",))
STAGES = {"send": SENDS, "wipe": WIPES}
SEND = ("demo", "--port", PORT, "send", "app.bin")

#: Each kind of end of a tool that was started.
RAN = {
    "ended": lambda said: Ended(1, said),
    "ended with 0": lambda said: Ended(0, said),
    "cancelled": lambda said: CutShort("cancelled", said, gone=True),
    "output held": lambda said: CutShort("output held", said, gone=True),
    "silent, not seen gone": lambda said: CutShort("silent", said, gone=False),
    "app error": lambda said: CutShort("app error", said, gone=False),
    "not seen gone": lambda said: NotSeenGone(1, said),
}
BY_ITSELF = ("ended", "ended with 0")
ALL_READ = (*BY_ITSELF, "cancelled", "output held")


@pytest.mark.parametrize("end", [NotStarted("The program demo could not be started."),
                                 StoppedBeforeStart()], ids=["not started", "stopped"])
@pytest.mark.parametrize("stages", [None, STAGES], ids=["no table", "a table"])
def test_a_tool_that_was_not_started_began_no_write(end, stages):
    assert commit_of(end, stages, SEND) is Commit.NOT_BEGUN
    assert observed_in(end, stages, SEND) == "nothing_told"


@pytest.mark.parametrize("ran", RAN)
@pytest.mark.parametrize("said", [
    ("Block 1 sent",),
    ("Connecting...", "Block 1 sent", "Block 2 sent"),
    ("What is this?", "Block 1 sent"),
    ("Block 1 sent", "No port P1"),
    ("No port P1", "Block 1 sent"),
])
def test_a_line_of_the_write_shows_in_every_kind_of_end_that_it_began(ran, said):
    end = RAN[ran](said)

    assert commit_of(end, STAGES, SEND) is Commit.BEGUN
    assert observed_in(end, STAGES, SEND) == "nothing_told"


@pytest.mark.parametrize("ran", RAN)
@pytest.mark.parametrize("said", [
    ("No port P1",),
    ("Connecting...", "Chip is demo2", "Wrong chip"),
    ("", "Connecting...", "  ", "No port P1"),
    ("No port P1", "What is this?"),
])
def test_only_a_tool_that_ended_by_itself_and_said_so_stopped_before_its_write(ran, said):
    commit = commit_of(RAN[ran](said), STAGES, SEND)

    assert commit is (Commit.NOT_BEGUN if ran in BY_ITSELF else Commit.NOT_TOLD)


@pytest.mark.parametrize("ran", RAN)
@pytest.mark.parametrize("said", [
    (),
    ("Connecting...",),
    ("What is this?",),
    ("What is this?", "No port P1"),
    ("Connecting...", "What is this?", "No port P1"),
    ("A line with No port P1 in it",),
    ("Block 1 sent and more",),
])
def test_what_the_table_does_not_show_is_not_told(ran, said):
    assert commit_of(RAN[ran](said), STAGES, SEND) is Commit.NOT_TOLD


@pytest.mark.parametrize("ran", RAN)
@pytest.mark.parametrize("said", [("Connecting...",), ("What is this?",), ("No port P1",)])
def test_no_write_was_seen_only_where_all_the_output_was_read(ran, said):
    assert observed_in(RAN[ran](said), STAGES, SEND) == (
        "no_write_seen" if ran in ALL_READ else "nothing_told")


@pytest.mark.parametrize("ran", RAN)
def test_a_version_with_no_table_borrows_none(ran):
    made_up = Backend("demo", "Demo", stages={"4.7.0": STAGES})
    wrote, stopped = RAN[ran](("Block 1 sent",)), RAN[ran](("No port P1",))

    assert commit_of(wrote, made_up.stages.get("4.7.0"), SEND) is Commit.BEGUN
    for end in (wrote, stopped):
        assert commit_of(end, made_up.stages.get("4.8.0"), SEND) is Commit.NOT_TOLD
        assert observed_in(end, made_up.stages.get("4.8.0"), SEND) == "nothing_told"


@pytest.mark.parametrize("command, said, commit", [
    (("demo", "wipe"), "Wiping", Commit.BEGUN),
    (("demo", "send"), "Wiping", Commit.NOT_TOLD),
    (("demo", "wipe"), "Block 1 sent", Commit.NOT_TOLD),
    (("demo", "read"), "Block 1 sent", Commit.NOT_TOLD),
    (("demo", "read"), "No port P1", Commit.NOT_TOLD),
    (("demo", "sender", "--send", "C:/send"), "Block 1 sent", Commit.NOT_TOLD),
])
def test_a_line_is_read_by_the_command_that_was_run(command, said, commit):
    end = Ended(1, (said,))

    assert commit_of(end, STAGES, command) is commit
    assert observed_in(end, STAGES, ("demo", "read")) == "nothing_told"


@pytest.mark.parametrize("command, commit", [
    (("demo", "usb", "send"), Commit.BEGUN),
    (("demo", "send", "--fast", "usb"), Commit.BEGUN),
    (("demo", "send"), Commit.NOT_TOLD),
    (("demo", "usb"), Commit.NOT_TOLD),
    (("demo", "usb send"), Commit.NOT_TOLD),
    (("demo", "send", "wipe"), Commit.NOT_TOLD),
    (("demo", "send", "wipe", "usb"), Commit.BEGUN),
])
def test_of_two_commands_the_one_with_more_words_holds(command, commit):
    stages = {"send": WIPES, "wipe": SENDS, "usb send": SENDS, "": SENDS}

    assert commit_of(Ended(1, ("Block 1 sent",)), stages, command) is commit


def test_a_line_is_read_in_its_first_512_signs():
    stages = {"send": Stages(writing=("a{512}",))}

    assert commit_of(Ended(0, ("a" * 600,)), stages, SEND) is Commit.BEGUN
    assert commit_of(Ended(0, ("a" * 511,)), stages, SEND) is Commit.NOT_TOLD


def test_a_line_that_is_blank_only_as_far_as_it_is_read_is_not_skipped():
    said = (" " * 512 + "What is this?", "No port P1")

    assert commit_of(Ended(1, said), STAGES, SEND) is Commit.NOT_TOLD


def test_a_record_of_an_end_cannot_be_changed():
    for end in (NotStarted("Why."), StoppedBeforeStart(), *(ran(()) for ran in RAN.values())):
        assert not hasattr(end, "__dict__")
        with pytest.raises((FrozenInstanceError, TypeError)):
            end.code = 0


def test_a_code_of_0_alone_shows_no_write():
    assert by_exit_code(Ended(0, ("Done",))) == Verdict(ok=True, wrote=False)


def replayed(root: Path) -> list[tuple[str, Commit, str]]:
    """What ``commit_of`` gives for each recording under *root* by the tables beside it, and what
    the recording shows."""
    versions = {
        (tool.tool, number): {
            command: Stages(**{
                group: tuple(line.pattern for line in getattr(version, group)
                             if command in line.on)
                for group in ("before", "writing", "stopped_before")})
            for command in version.commands}
        for tool in table.tables(root).values() for number, version in tool.versions.items()}
    found = []
    for run in table.recordings(root):
        lines = run.lines[1:] if run.lines and run.lines[0].startswith("$ ") else run.lines
        said = tuple(map(_plain, lines))
        if isinstance(run.end, str):
            end = CutShort(run.end, said, run.gone)
        else:
            end = (Ended if run.gone else NotSeenGone)(run.end, said)
        found.append((run.made_by, commit_of(end, versions[run.tool, run.version], run.argv),
                      run.shows))
    return found


def test_the_recordings_of_the_real_tools_read_as_they_show():
    assert [row for row in replayed(table.ROOT) if row[1] is not Commit(row[2])] == []


def test_the_recordings_of_a_made_up_tool_read_as_they_show(tmp_path, monkeypatch):
    run = "src/core/tool_process.py:run"
    monkeypatch.setitem(table.WRAPPERS, "demo", (run,))

    def save(path, value):
        file = tmp_path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({"shape": 1, "tool": "demo", **value}), encoding="utf-8")

    def line(pattern, example, on, name):
        save(f"sources/demo/1.2.0/{name}.json", {
            "version": "1.2.0", "repository": "example/demo", "tag": "v1.2.0",
            "commit": "a" * 40, "path": "demo.py", "first": 5, "last": 8, "sha256": "b" * 64,
            "prints": example})
        return {"pattern": pattern, "example": example, "on": on, "source": {
            "excerpt": f"sources/demo/1.2.0/{name}.json", "fixed": example,
            "reading": {command: "Read." for command in ("send", "wipe")}}}

    both = ["send", "wipe"]
    save("proofs/demo.json", {"versions": {"1.2.0": {
        "commands": both, "wrappers": {run: "It puts names in place of paths."},
        "before": [line(r"Connecting\.+", "Connecting...", both, "connects")],
        "writing": [line(r"Block \d+ sent", "Block 1 sent", ["send"], "sends"),
                    line("Wiping", "Wiping", ["wipe"], "wipes")],
        "stopped_before": [line("No port .+", "No port P1", both, "no-port")]}}})
    recordings = {
        "sent": ("send", 0, True, "begun", ["$ demo send", "Connecting...", "Block 1 sent"]),
        "cut in the write": ("send", "cancelled", False, "begun", ["Block 1 sent"]),
        "not seen gone": ("wipe", 0, False, "begun", ["Wiping"]),
        "no port": ("send", 1, True, "not begun", ["$ demo send", "Connecting...", "No port P1"]),
        "in colour": ("wipe", 1, True, "not begun", ["\x1b[31mNo port P1\x1b[0m"]),
        "cut before the write": ("send", "silent", True, "not told", ["Connecting..."]),
        "a line of its own": ("send", 1, True, "not told", ["What is this?", "No port P1"]),
        "the end not seen": ("send", 1, False, "not told", ["No port P1"]),
    }
    for name, (command, end, gone, shows, lines) in recordings.items():
        save(f"said/demo/1.2.0/{name.replace(' ', '-')}.json", {
            "version": "1.2.0", "platform": "test", "made_by": name, "command": command,
            "argv": ["demo", command, "P1"], "board": "none", "end": end, "gone": gone,
            "shows": shows, "lines": lines})

    found = replayed(tmp_path)

    assert {name for name, _, _ in found} == set(recordings)
    assert [row for row in found if row[1] is not Commit(row[2])] == []
