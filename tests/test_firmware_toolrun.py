"""How the run of a tool ended is one of five records. Whether its write had begun is read from
the lines it printed, by what is known of that version and command. Each tool here is this Python
with a short script, and the port is a made-up word.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from src.core import tool_process
from src.core.firmware.backend import Backend, Commit, Stages, Verdict, by_exit_code
from src.core.firmware.toolrun import (
    CutShort,
    Ended,
    NotSeenGone,
    NotStarted,
    StoppedBeforeStart,
    commit_of,
    observed_in,
    run_tool,
)
from src.core.flash_core import _plain
from src.core.tool_process import Command, CommandEcho, PortChanged, RunnerNotice, Touch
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


def child(script: str, *args) -> list[str]:
    return [sys.executable, "-c", script, *map(str, args)]


def by_tool(argv, on_line, *, name="demo", silence=60, **given):
    return run_tool(Command(argv, Touch.COMPUTER), on_line, name=name, silence=silence, **given)


@pytest.fixture(params=[by_tool], ids=["run_tool"])
def start(request):
    """Each way to start a tool. They share one reading of how it ended."""
    return request.param


@pytest.fixture
def witness(tmp_path):
    """A file that a child made by ``leaves`` writes, and the script that writes it."""
    return tmp_path / "a tool was started"


def leaves(witness: Path) -> list[str]:
    return child("import sys; open(sys.argv[1], 'w').close(); print('Connecting...')", witness)


def not_seen_gone(monkeypatch):
    monkeypatch.setattr(tool_process._Tree, "gone", lambda self: False)
    monkeypatch.setattr(tool_process, "GONE_WAIT", 0.1)


WAITS = "import time; time.sleep(60)"
SAYS = "print('Connecting...', flush=True); "


@pytest.mark.parametrize("gone", [True, False], ids=["gone", "not seen gone"])
@pytest.mark.parametrize("ended, whole", [
    *((ended, whole) for ended in (0, 3, "silent", "cancelled", "output held")
      for whole in (None, 60)),
    ("timed out", 0.3)])
def test_each_run_has_one_record_of_how_it_ended(start, monkeypatch, ended, whole, gone):
    if not gone:
        not_seen_gone(monkeypatch)
    monkeypatch.setattr(tool_process, "LEFT_OPEN", 0.2)
    script = {
        "silent": WAITS, "timed out": WAITS, "cancelled": SAYS + WAITS,
        "output held": SAYS + "import subprocess, sys; "
                       f"subprocess.Popen([sys.executable, '-c', {WAITS!r}], stdout=sys.stdout)",
    }.get(ended, SAYS + f"raise SystemExit({ended})")
    stop, heard = threading.Event(), []

    def on_line(line):
        heard.append(line)
        if ended == "cancelled" and type(line) is str:
            stop.set()

    with tool_process.for_work(stop):
        end = start(child(script), on_line, silence=0.3 if ended == "silent" else 60, whole=whole)

    said = () if script == WAITS else ("Connecting...",)
    if isinstance(ended, str):
        assert end == CutShort(ended, said, gone)
    else:
        assert end == (Ended if gone else NotSeenGone)(ended, said)
    assert [line for line in heard if line.startswith("[exit")] == (
        [f"[exit {ended}]"] if gone and isinstance(ended, int) else [])


def test_a_tool_can_end_by_itself_with_the_number_of_a_program_not_found(start):
    assert start(child("raise SystemExit(127)"), print) == Ended(127, ())


@pytest.mark.parametrize("code", [127, -1, -2, -3, -4])
def test_a_number_that_only_equals_an_answer_of_the_runner_is_the_tools(start, monkeypatch, code):
    monkeypatch.setattr(tool_process, "run", lambda command, on_line, **given: code)

    assert start(child("pass"), print) == Ended(code, ())


def test_a_program_that_is_not_there_was_not_started(start, tmp_path):
    heard = []

    end = start([str(tmp_path / "missing.exe")], heard.append)

    assert end == NotStarted("The program demo could not be started.")
    assert type(heard[-1]) is RunnerNotice and heard[-1].startswith("[error] ")


def test_each_line_is_handed_on_without_terminal_codes_and_as_what_it_is(start, tmp_path):
    script = ("import sys; print('\\x1b[32mBlock 1 sent\\x1b[0m'); print('Read', sys.argv[1]); "
              "print('[cancelled] by the chip')")
    heard = []

    end = start(child(script, tmp_path / "app.bin"), heard.append,
                echo=f"$ \x1b[1mdemo\x1b[0m {tmp_path / 'app.bin'}")

    said = ("Block 1 sent", "Read app.bin", "[cancelled] by the chip")
    assert end == Ended(0, said)
    assert [(type(line), line) for line in heard] == [
        (CommandEcho, "$ demo app.bin"), *((str, line) for line in said), (str, "[exit 0]")]


def test_with_no_echo_given_the_arguments_are_shown(start):
    heard = []

    start(child("pass"), heard.append)

    assert heard[0] == f"$ {os.path.basename(sys.executable)} -c pass"


def test_the_tool_gets_the_environment_it_is_given(start):
    script = "import os; print(os.environ['OF_THIS_TEST'])"

    end = start(child(script), print, env={**os.environ, "OF_THIS_TEST": "given"})

    assert end == Ended(0, ("given",))


def test_what_the_app_says_shows_no_write(start):
    end = start(child("pass"), print, echo="Block 1 sent")

    assert end == Ended(0, ())
    assert commit_of(end, STAGES, SEND) is Commit.NOT_TOLD


@pytest.mark.parametrize("at_the_echo", [False, True])
def test_work_asked_to_stop_first_starts_no_tool(start, witness, at_the_echo):
    stop = threading.Event()
    if not at_the_echo:
        stop.set()

    with tool_process.for_work(stop):
        end = start(leaves(witness), lambda line: stop.set())

    assert end == StoppedBeforeStart() and not witness.exists()


@pytest.mark.parametrize("at_the_echo", [False, True])
def test_a_board_that_changed_is_told_by_the_error_itself(start, witness, at_the_echo):
    heard = []

    with tool_process.for_work(None, check=lambda: at_the_echo and not heard):
        with pytest.raises(PortChanged):
            start(leaves(witness), heard.append)

    assert len(heard) == at_the_echo and not witness.exists()


class Page:
    """Keeps each line, and fails at the first that starts with *at*, or at that and all after."""

    def __init__(self, at: str, error: BaseException, *, ever_after: bool = False) -> None:
        self.at, self.error, self.ever_after = at, error, ever_after
        self.heard: list[str] = []
        self.failed = False

    def __call__(self, line: str) -> None:
        self.heard.append(line)
        if self.failed and self.ever_after or not self.failed and line.startswith(self.at):
            self.failed = True
            raise self.error


def errors_told(page: Page) -> list[str]:
    return [line for line in page.heard
            if type(line) is RunnerNotice and line == "[error] The page is gone."]


NOT_FOUND = NotStarted("The program demo could not be started.")
FAILED_FIRST = NotStarted("The app failed before it started demo.")


@pytest.mark.parametrize("ever_after", [False, True])
@pytest.mark.parametrize("at, expected", [
    ("$ ", FAILED_FIRST),
    ("[error] ", NOT_FOUND),
    ("[cancelled] ", StoppedBeforeStart()),
    ("Connecting", CutShort("app error", ("Connecting...",), gone=False)),
    ("[ended] ", CutShort("app error", (), gone=False)),
])
def test_an_error_of_the_page_is_told_once_and_ends_the_tool(
        start, witness, tmp_path, caplog, at, expected, ever_after):
    page = Page(at, RuntimeError("The page is gone."), ever_after=ever_after)
    argv = {"[error] ": [str(tmp_path / "missing.exe")], "[ended] ": child(WAITS),
            "Connecting": child(SAYS + WAITS)}.get(at, leaves(witness))
    stop = threading.Event()
    if at == "[cancelled] ":
        stop.set()

    with tool_process.for_work(stop):
        end = start(argv, page, silence=0.3 if at == "[ended] " else 60)

    assert end == expected and not witness.exists()
    assert len(errors_told(page)) == 1
    assert any(record.exc_info[1] is page.error for record in caplog.records if record.exc_info)


def test_an_error_of_the_page_at_the_exit_line_changes_nothing(start, caplog):
    page = Page("[exit", RuntimeError("The page is gone."))

    assert start(child(SAYS), page) == Ended(0, ("Connecting...",))
    assert page.failed and errors_told(page) == []
    assert caplog.records[-1].exc_info[1] is page.error


@pytest.mark.parametrize("error", [PortChanged(), tool_process.StaleMark("spent")])
def test_an_error_that_would_say_nothing_was_started_does_not_leave_a_run(start, error):
    end = start(child(SAYS + WAITS), Page("Connecting", error))

    assert end == CutShort("app error", ("Connecting...",), gone=False)


def test_an_error_before_the_echo_starts_no_tool(start, witness):
    def check():
        raise RuntimeError("The page is gone.")

    page = Page("never", RuntimeError())
    with tool_process.for_work(None, check=check):
        assert start(leaves(witness), page) == FAILED_FIRST

    assert len(errors_told(page)) == 1 and not witness.exists()


def test_a_command_the_system_cannot_take_is_an_error_of_the_app(start):
    page = Page("never", RuntimeError())

    end = start(child("pass", "a\0b"), page)

    assert end == CutShort("app error", (), gone=False)
    assert page.heard[-1].startswith("[error] ") and type(page.heard[-1]) is RunnerNotice


def test_an_interrupt_is_raised_on(start):
    with pytest.raises(KeyboardInterrupt):
        start(child(SAYS + WAITS), Page("Connecting", KeyboardInterrupt()))


@pytest.mark.parametrize("make", [
    lambda argv, mark: Command(argv, mark),
    lambda argv, mark: argv,
    lambda argv, mark: tuple(argv),
    lambda argv, mark: Command(argv, Touch.COMPUTER)[:],
    lambda argv, mark: None,
], ids=["a marked command", "a list", "a tuple", "a slice of a command", "None"])
def test_run_tool_takes_only_a_command_that_writes_no_board(witness, make):
    mark = tool_process._write_mark("a write of this test", lambda: True)

    with pytest.raises(TypeError):
        run_tool(make(leaves(witness), mark), print, name="demo", silence=60)

    assert not witness.exists() and mark._why_not() == ""


def test_run_tool_starts_one_that_reads_a_board():
    end = run_tool(Command(child(SAYS), Touch.READS_BOARD), print, name="demo", silence=60)

    assert end == Ended(0, ("Connecting...",))
