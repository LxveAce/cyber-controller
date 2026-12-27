"""How the run of a tool ended is one of five records. Whether its write had begun is read from
the lines it printed, by what is known of that version and command. Each tool here is this Python
with a short script, and the port is a made-up word.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
import threading
import time
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from src.core import admission, tool_process
from src.core.admission import Door, NotAdmitted, Staged
from src.core.firmware import toolrun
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
    run_write,
)
from src.core.tool_process import (
    Command,
    CommandEcho,
    PortChanged,
    RawLine,
    RunnerNotice,
    StaleMark,
    Touch,
)
from src.security.win_acl import Protection, secure_dir
from tests.golden.flash.proofs import table

PORT = "PORT-OF-A-TEST"

SENDS = Stages(before=(r"Connecting\.+", r"Chip is \w+"), writing=(r"Block \d+ sent",),
               stopped_before=("No port .+", "Wrong chip"))
WIPES = Stages(before=(r"Connecting\.+",), writing=("Wiping",), stopped_before=("No port .+",))
STAGES = {"send": SENDS, "wipe": WIPES}
SEND = ("demo", "--port", PORT, "send", "app.bin")

#: What an end holds of a tool that nobody read to its end.
UNREAD = RawLine("", False)


def whole(said) -> dict:
    """The lines of an end that were all read, and each to its line end."""
    return {"said": tuple(said), "printed": tuple(RawLine(line, True) for line in said)}


def ended(code: int, said) -> Ended:
    return Ended(code, **whole(said))


#: Each kind of end of a tool that was started.
RAN = {
    "ended": lambda said: ended(1, said),
    "ended with 0": lambda said: ended(0, said),
    "cancelled": lambda said: CutShort("cancelled", gone=True, **whole(said)),
    "output held": lambda said: CutShort("output held", gone=True, **whole(said)),
    "silent, not seen gone": lambda said: CutShort("silent", gone=False, **whole(said)),
    "not seen gone": lambda said: NotSeenGone(1, **whole(said)),
    "app error": lambda said: CutShort("app error", said, gone=True, printed=(
        *(RawLine(line, True) for line in said), UNREAD)),
}
BY_ITSELF = ("ended", "ended with 0")
ALL_READ = tuple(ran for ran in RAN if ran != "app error")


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
    ("Connecting...", "Wrong chip", "No port P1", ""),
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
    ("No port P1", "What is this?"),
    ("No port P1", "What is this?", "Wrong chip"),
    ("Wrong chip", "Block 1 ", "sent"),
    ("A line with No port P1 in it",),
    ("Block 1 sent and more",),
    ("Wrong chip", "No port P1", "", "Connecting..."),
    ("Connecting...", " No port P1 "),
    ("Connecting... ", "No port P1"),
])
def test_what_the_table_does_not_show_is_not_told(ran, said):
    assert commit_of(RAN[ran](said), STAGES, SEND) is Commit.NOT_TOLD


@pytest.mark.parametrize("ran", RAN)
@pytest.mark.parametrize("said", [("Connecting...",), ("What is this?",), ("No port P1",)])
def test_no_write_was_seen_only_where_all_the_output_was_read(ran, said):
    assert observed_in(RAN[ran](said), STAGES, SEND) == (
        "no_write_seen" if ran in ALL_READ else "nothing_told")


@pytest.mark.parametrize("ran", RAN)
@pytest.mark.parametrize("cut", ["No port P1", "Connecting...", "Chip is d", "", "  "])
@pytest.mark.parametrize("place", [0, 1, 2])
def test_a_line_that_did_not_come_whole_shows_nothing_but_a_write(ran, cut, place):
    """The rest of it may have told of one."""
    end = RAN[ran](("Connecting...", "No port P1"))
    lines = [*end.printed]
    lines.insert(place, RawLine(cut, False))

    end = replace(end, printed=tuple(lines))
    assert commit_of(end, STAGES, SEND) is Commit.NOT_TOLD
    assert observed_in(end, STAGES, SEND) == "nothing_told"

    end = replace(end, printed=(*lines, RawLine("Block 1 sent", False)))
    assert commit_of(end, STAGES, SEND) is Commit.BEGUN


def test_what_is_shown_proves_nothing():
    """A path that was put in short can read like a line of the tool."""
    shown = ("Connecting...", "No port P1")
    printed = (RawLine("Connecting...", True), RawLine("C:/work/No port P1", True))

    assert commit_of(Ended(1, shown, printed=printed), STAGES, SEND) is Commit.NOT_TOLD
    assert commit_of(Ended(1, ("Block 1 sent",), printed=printed), STAGES, SEND) is Commit.NOT_TOLD
    for end in (Ended(1, shown), CutShort("cancelled", shown, True), NotSeenGone(1, shown)):
        assert commit_of(end, STAGES, SEND) is Commit.NOT_TOLD
        assert observed_in(end, STAGES, SEND) == "nothing_told"


def test_a_record_that_is_logged_shows_no_line_as_it_was_printed():
    end = Ended(1, ("app.bin",), printed=(RawLine("C:/Users/Robin/app.bin", True),))

    assert "Robin" not in f"{end!r} {end}"


@pytest.mark.parametrize("ran", RAN)
def test_a_line_of_the_write_is_seen_in_every_place(ran):
    """Also after a stop, where nothing of the write is to come any more."""
    for said in (("Block 1 sent", "Wrong chip"), ("Wrong chip", "Block 1 sent")):
        assert observed_in(RAN[ran](said), STAGES, SEND) == "nothing_told"
        assert commit_of(RAN[ran](said), STAGES, SEND) is Commit.BEGUN


#: A tool that takes a backup, restarts the board into its loader, sends the image and restores the
#: backup. It prints the names of the files on the board as they are.
LOADS = Stages(
    before=(r"\[app\] Installing \S+\.\.\.", r"\[dev\] (?:Backup|Read|Restart into loader) START",
            r"\[dev\] Backup SUCCESS", r"\[dev\] Read .+ SUCCESS"),
    writing=(r"\[dev\] Restore .+ SUCCESS",),
    stopped_before=(r"The image cannot be opened\.", r"\[dev\] Restart into loader ERROR: .+",
                    r"\[dev\] Backup ERROR: .+"),
    after_stop=(r"\[dev\] Install ERROR: .+", r"\[app\] An error has occurred: .+"))
BEGINS = ("[app] Installing image.bin...",)
BACKED_UP = (*BEGINS, "[dev] Backup START", "[dev] Read notes.txt SUCCESS", "[dev] Backup SUCCESS")
LAST_WORDS = ("[dev] Install ERROR: it failed", "[app] An error has occurred: it failed. Exiting.")


@pytest.mark.parametrize("said, commit", [
    ((*BEGINS, "The image cannot be opened.", *LAST_WORDS), Commit.NOT_BEGUN),
    ((*BACKED_UP, "[dev] Restart into loader START",
      "[dev] Restart into loader ERROR: the board did not come back", *LAST_WORDS),
     Commit.NOT_BEGUN),
    ((*BEGINS, "[dev] Backup START", "[dev] Backup ERROR: a file could not be read", *LAST_WORDS),
     Commit.NOT_BEGUN),
    ((*BEGINS, "Another program holds the port", *LAST_WORDS), Commit.NOT_TOLD),
    ((*BACKED_UP, "[dev] Send ERROR: it failed", *LAST_WORDS), Commit.NOT_TOLD),
    ((*BACKED_UP, "[dev] Restart into loader START", *LAST_WORDS), Commit.NOT_TOLD),
    ((*BEGINS, "[dev] Backup START", "[dev] Read a", "The image cannot be opened.", "b SUCCESS",
      "[dev] Backup SUCCESS", "[dev] Restart into loader START", *LAST_WORDS), Commit.NOT_TOLD),
], ids=["the image will not open", "the board never came back", "the backup failed",
        "another program holds the port", "a general error", "the board was lost as it was sent",
        "a name with line ends, then the board was lost"])
def test_a_whole_run_is_read_in_the_order_of_its_lines(said, commit):
    stages = {"install": LOADS}

    assert commit_of(ended(1, said), stages, ("loader", "install")) is commit


def test_a_tool_that_goes_on_after_a_stop_has_not_stopped():
    """The name of a file on the board holds two line ends, and each piece reads like a line the
    table knows. The board was lost as the image was sent."""
    said = (*BEGINS, "[dev] Backup START", "[dev] Read a SUCCESS", "The image cannot be opened.",
            "[dev] Read b SUCCESS", "[dev] Backup SUCCESS", "[dev] Restart into loader START",
            *LAST_WORDS)
    known = LOADS.before + LOADS.stopped_before + LOADS.after_stop

    assert all(any(re.fullmatch(pattern, line) for pattern in known) for line in said)
    assert commit_of(ended(1, said), {"install": LOADS}, ("loader", "install")) is Commit.NOT_TOLD


@pytest.mark.parametrize("said", [
    (*LAST_WORDS, "The image cannot be opened."),
    (*BEGINS, LAST_WORDS[0], "The image cannot be opened.", LAST_WORDS[1]),
    (*BEGINS, *LAST_WORDS),
], ids=["first", "in between", "with no stop"])
def test_a_line_that_comes_after_a_stop_does_not_come_before_one(said):
    end = ended(1, said)

    assert commit_of(end, {"install": LOADS}, ("loader", "install")) is Commit.NOT_TOLD
    assert observed_in(end, {"install": LOADS}, ("loader", "install")) == "no_write_seen"


def test_a_table_that_names_nothing_after_a_stop_takes_nothing_there():
    stages = {"install": replace(LOADS, after_stop=())}
    stopped = (*BEGINS, "The image cannot be opened.")

    assert Stages().after_stop == ()
    assert commit_of(ended(1, stopped), stages, ("loader", "install")) is Commit.NOT_BEGUN
    assert commit_of(ended(1, (*stopped, *LAST_WORDS)), stages, ("loader", "install")) is (
        Commit.NOT_TOLD)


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
    end = ended(1, (said,))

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

    assert commit_of(ended(1, ("Block 1 sent",)), stages, command) is commit


def test_two_commands_with_as_many_words_hold_nothing_for_a_line_of_both():
    end = ended(1, ("No port P1",))

    assert commit_of(end, STAGES, ("demo", "send", "wipe")) is Commit.NOT_TOLD
    assert observed_in(end, STAGES, ("demo", "send", "wipe")) == "nothing_told"


def test_a_line_is_read_in_its_first_512_signs():
    stages = {"send": Stages(writing=("a{512}",))}

    assert commit_of(ended(0, ("a" * 600,)), stages, SEND) is Commit.BEGUN
    assert commit_of(ended(0, ("a" * 511,)), stages, SEND) is Commit.NOT_TOLD


@pytest.mark.parametrize("said", [
    ("Connecting" + "." * 600 + "Block 1 sent", "No port P1"),
    ("No port " + "P" * 600 + " Block 1 sent",),
    ("No port " + "P" * 505,),
    ("No port P1", "Connecting" + "." * 600 + "Block 1 sent"),
], ids=["a line ahead of the stop", "the stop itself", "a stop of 513", "a line after the stop"])
def test_a_line_too_long_to_be_read_whole_does_not_show_that_no_write_came(said):
    end = ended(1, said)

    assert commit_of(end, STAGES, SEND) is Commit.NOT_TOLD
    assert observed_in(end, STAGES, SEND) == "nothing_told"


def test_a_line_of_512_signs_is_read_whole():
    end = ended(1, ("No port " + "P" * 504,))

    assert commit_of(end, STAGES, SEND) is Commit.NOT_BEGUN
    assert observed_in(end, STAGES, SEND) == "no_write_seen"


def test_a_line_that_is_blank_only_as_far_as_it_is_read_is_not_skipped():
    said = (" " * 512 + "What is this?", "No port P1")

    assert commit_of(ended(1, said), STAGES, SEND) is Commit.NOT_TOLD


def test_a_record_of_an_end_cannot_be_changed():
    for end in (NotStarted("Why."), StoppedBeforeStart(), *(ran(()) for ran in RAN.values())):
        assert not hasattr(end, "__dict__")
        with pytest.raises((FrozenInstanceError, TypeError)):
            end.code = 0


def test_a_code_of_0_alone_shows_no_write():
    assert by_exit_code(Ended(0, ("Done",))) == Verdict(ok=True, wrote=False)


def replayed(root: Path, *, simulated=False):
    tables = table.tables(root)
    runs = table.simulations(root) if simulated else table.recordings(root)
    for run in runs:
        version = tables[run.tool].versions[run.version]
        if isinstance(run, table.Simulation):
            argv = run.command.split()
            end = table.ending(run.exit, True, (text for _, text in run.lines))
            name, expected = run.case, run.answer
        else:
            argv = run.argv
            end = table.ending(run.end, run.gone, run.lines)
            name, expected = run.made_by, run.shows
        args = end, version.stages(), argv
        observation = "nothing_told" if expected == "begun" else "no_write_seen"
        key = run.tool, run.version, run.command, name
        assert commit_of(*args) is Commit(expected), key
        assert observed_in(*args) == observation, key
        yield key


def test_each_recording_and_simulation_reads_as_it_shows():
    list(replayed(table.ROOT))
    assert list(replayed(table.ROOT, simulated=True))


@pytest.mark.parametrize("number", ["5.6.0", "5.3.0", "4.7.0"])
def test_a_proven_stop_depends_on_order_and_complete_output(number):
    version = table.load(table.ROOT / "proofs/esptool.json").versions[number]
    write, erase = version.commands
    stages = version.stages()
    first = version.before[0].example
    stop = version.stopped_before[0].example
    tail = version.after_stop[0].example
    writing = next(row.example for row in version.writing if row.on == (write,))
    proven = table.ending(1, True, [first, stop, tail])

    def check(end, expected, observation, patterns=stages, command=write):
        args = end, patterns, command.split()
        assert commit_of(*args) is expected
        assert observed_in(*args) == observation

    check(proven, Commit.NOT_BEGUN, "no_write_seen")
    missing = replace(stages[write], after_stop=stages[write].after_stop[1:])
    check(proven, Commit.NOT_TOLD, "no_write_seen", {write: missing})
    check(proven, Commit.NOT_TOLD, "nothing_told", command=write.swapcase())
    check(proven, Commit.NOT_TOLD, "nothing_told", patterns=None)
    check(replace(proven, stopped_child=True), Commit.NOT_TOLD, "no_write_seen")
    cut = (*proven.printed[:-1], RawLine(tail, False))
    check(replace(proven, printed=cut), Commit.NOT_TOLD, "nothing_told")
    for lines in ([tail, stop, first], [first, stop, first], [first, "?", stop, tail],
                  ["$ unexpected", stop], ["[ended] unexpected", stop], [first, tail]):
        check(table.ending(1, True, lines), Commit.NOT_TOLD, "no_write_seen")
    for lines in ([first, stop, tail, writing], [writing, stop]):
        end = table.ending(1, True, lines)
        check(end, Commit.BEGUN, "nothing_told")
        check(end, Commit.NOT_TOLD, "no_write_seen", command=erase)


def test_the_recordings_of_a_made_up_tool_read_as_they_show(tmp_path, monkeypatch):
    run = "src/core/tool_process.py:run"
    plain = "src/core/flash_core.py:_plain"
    monkeypatch.setitem(table.WRAPPERS, "demo", (run, plain))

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
        "commands": both, "wrappers": {run: "It puts names in place of paths.",
                                       plain: "It removes terminal codes."},
        "before": [line(r"Connecting\.+", "Connecting...", both, "connects")],
        "writing": [line(r"Block \d+ sent", "Block 1 sent", ["send"], "sends"),
                    line("Wiping", "Wiping", ["wipe"], "wipes")],
        "stopped_before": [line("No port .+", "No port P1", both, "no-port")],
        "after_stop": [line("Check cable", "Check cable", both, "cable")]}}})
    recordings = {
        "sent": ("send", 0, True, "begun", [CommandEcho("$ demo send"), "Connecting...",
                                            "Block 1 sent"]),
        "cut in the write": ("send", "cancelled", False, "begun", ["Block 1 sent"]),
        "not seen gone": ("wipe", 0, False, "begun", ["Wiping"]),
        "no port": ("send", 1, True, "not begun", [CommandEcho("$ demo send"), "Connecting...",
                                                   "No port P1", "Check cable",
                                                   tool_process.RunnerNotice("[exit 1]")]),
        "looks like an echo": ("send", 1, True, "not told", ["$ demo send", "No port P1"]),
        "other command": ("wipe", 0, True, "not told", ["Block 1 sent"]),
        "in colour": ("wipe", 1, True, "not begun", ["\x1b[31mNo port P1\x1b[0m"]),
        "cut before the write": ("send", "silent", True, "not told", ["Connecting..."]),
        "a line of its own": ("send", 1, True, "not told", ["What is this?", "No port P1"]),
        "the end not seen": ("send", 1, False, "not told", ["No port P1"]),
    }
    for name, (command, end, gone, shows, lines) in recordings.items():
        save(f"said/demo/1.2.0/{name.replace(' ', '-')}.json", {
            "version": "1.2.0", "platform": "test", "made_by": name, "command": command,
            "argv": ["demo", command, "P1"], "board": "none", "end": end, "gone": gone,
            "shows": shows, "lines": [line for line in lines if not isinstance(
                line, (CommandEcho, tool_process.RunnerNotice))]})

    assert {key[-1] for key in replayed(tmp_path)} == set(recordings)


def child(script: str, *args) -> list[str]:
    return [sys.executable, "-c", script, *map(str, args)]


def by_tool(argv, on_line, *, name="demo", silence=60, **given):
    return run_tool(Command(argv, Touch.COMPUTER), on_line, name=name, silence=silence, **given)


def a_mark() -> tool_process.WriteMark:
    return tool_process._write_mark(f"flash on {PORT}", lambda: True)


def a_pass(argv, *, mark=None, live=lambda: True, target=PORT, files={}, folder=None):
    return admission._admit(door=Door.TOOL, target=target, live=live, mark=mark or a_mark(),
                            argv=argv, files=files, folder=folder)


def by_write(argv, on_line, *, name="demo", silence=60, **given):
    return run_write(a_pass(argv), PORT, on_line, name=name, silence=silence, **given)


@pytest.fixture(params=[by_tool, by_write], ids=["run_tool", "run_write"])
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
    if ended == "output held":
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
    return [line for line in page.heard if type(line) is RunnerNotice
            and line == "[error] The app failed in the run of demo (RuntimeError)."]


NOT_FOUND = NotStarted("The program demo could not be started.")
FAILED_FIRST = NotStarted("The app failed before it started demo.")


@pytest.mark.parametrize("ever_after", [False, True])
@pytest.mark.parametrize("at, expected", [
    ("$ ", FAILED_FIRST),
    ("[error] ", NOT_FOUND),
    ("[cancelled] ", StoppedBeforeStart()),
    ("Connecting", CutShort("app error", ("Connecting...",), gone=True)),
    ("[ended] ", CutShort("silent", (), gone=True)),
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


def test_an_error_of_the_page_at_the_last_line_leaves_the_tool_its_end(start):
    page = Page("Done", RuntimeError("The page is gone."), ever_after=True)

    end = start(child("print('Done', end=''); raise SystemExit(3)"), page)

    assert end == Ended(3, ("Done",)) and len(errors_told(page)) == 1
    assert end.printed == (RawLine("Done", False),)


def test_what_was_read_before_the_page_failed_can_show_a_write_and_never_that_none_came(start):
    script = "import os; os.write(1, b'Connecting...\\n{}'); " + WAITS
    page = Page("Connecting", RuntimeError("The page is gone."))

    wrote = start(child(script.format("Block 1 sent\\n")), page)
    page.failed = False
    not_told = start(child(script.format("No port P1\\n")), page)

    assert wrote.gone and commit_of(wrote, STAGES, SEND) is Commit.BEGUN
    assert not_told.gone and commit_of(not_told, STAGES, SEND) is Commit.NOT_TOLD
    assert observed_in(not_told, STAGES, SEND) == "nothing_told"


def test_an_error_of_the_page_shows_no_path(start, tmp_path):
    path = str(tmp_path / "app.bin")
    page = Page("app.bin", OSError(28, "No space left on device", path))

    start(child("import sys; print(sys.argv[1])", path), page)

    assert page.failed and not [line for line in page.heard if str(tmp_path) in line
                                or repr(str(tmp_path))[1:-1] in line]


def test_an_error_of_the_page_at_the_exit_line_changes_nothing(start, caplog):
    page = Page("[exit", RuntimeError("The page is gone."))

    assert start(child(SAYS), page) == Ended(0, ("Connecting...",))
    assert page.failed and errors_told(page) == []
    assert caplog.records[-1].exc_info[1] is page.error


@pytest.mark.parametrize("error", [PortChanged(), StaleMark("spent")])
def test_an_error_that_would_say_nothing_was_started_does_not_leave_a_run(start, error):
    end = start(child(SAYS + WAITS), Page("Connecting", error))

    assert end == CutShort("app error", ("Connecting...",), gone=True)


def test_an_error_before_the_echo_starts_no_tool(start, witness):
    def check():
        raise RuntimeError("The page is gone.")

    page = Page("never", RuntimeError())
    with tool_process.for_work(None, check=check):
        assert start(leaves(witness), page) == FAILED_FIRST

    assert len(errors_told(page)) == 1 and not witness.exists()


def test_a_command_the_system_cannot_take_starts_no_tool(start):
    page = Page("never", RuntimeError())

    end = start(child("pass", "a\0b"), page)

    assert end == NOT_FOUND
    assert page.heard[-1].startswith("[error] ") and type(page.heard[-1]) is RunnerNotice


@pytest.mark.parametrize("at, script", [("Connecting", SAYS + WAITS), ("[exit ", SAYS)])
def test_an_interrupt_is_raised_on(start, at, script):
    with pytest.raises(KeyboardInterrupt):
        start(child(script), Page(at, KeyboardInterrupt()))


@pytest.mark.parametrize("make", [
    lambda argv, mark: Command(argv, mark),
    lambda argv, mark: argv,
    lambda argv, mark: tuple(argv),
    lambda argv, mark: Command(argv, Touch.COMPUTER)[:],
    lambda argv, mark: None,
], ids=["a marked command", "a list", "a tuple", "a slice of a command", "None"])
def test_run_tool_takes_only_a_command_that_writes_no_board(witness, make):
    mark = a_mark()

    with pytest.raises(TypeError):
        run_tool(make(leaves(witness), mark), print, name="demo", silence=60)

    assert not witness.exists() and mark._why_not() == ""


def test_run_tool_starts_one_that_reads_a_board():
    end = run_tool(Command(child(SAYS), Touch.READS_BOARD), print, name="demo", silence=60)

    assert end == Ended(0, ("Connecting...",))


def used(argv):
    given = a_pass(argv)
    admission.enter(given, Door.TOOL, PORT)
    return given


@pytest.mark.parametrize("make", [
    lambda argv: a_mark(),
    lambda argv: Command(argv, a_mark()),
    lambda argv: argv,
    lambda argv: None,
    used,
    lambda argv: a_pass(argv, target="ANOTHER-PORT"),
    lambda argv: a_pass(argv, live=lambda: False),
], ids=["a mark", "a marked command", "a list", "None", "a used pass", "a pass for another port",
        "a pass of work that ended"])
def test_run_write_takes_only_a_pass_for_this_write(witness, make):
    with pytest.raises(NotAdmitted):
        run_write(make(leaves(witness)), PORT, print, name="demo", silence=60)

    assert not witness.exists()


@pytest.mark.parametrize("why", ["spent", "ended"])
def test_a_mark_that_can_start_nothing_is_told_by_the_error_itself(witness, why):
    running = why != "ended"
    mark = tool_process._write_mark("flash", lambda: running)
    if why == "spent":
        run_write(a_pass(child("pass"), mark=mark), PORT, print, name="demo", silence=60)

    with pytest.raises(StaleMark):
        run_write(a_pass(leaves(witness), mark=mark), PORT, print, name="demo", silence=60)

    assert not witness.exists()


NOT_CLOSED = NotStarted("The folder with the files for this write is not closed to other accounts "
                        "on this computer.")
NOT_CHECKED = NotStarted("The folder for this write holds a file the app did not check.")
NOT_SEEN = NotStarted("The app could not check the folder with the files for this write.")
NOT_KEPT = NotStarted("The app could not keep the app file for this write from being changed.")
CHANGED = NotStarted("The app file for this write changed after it was checked.")

on_windows = pytest.mark.skipif(os.name != "nt", reason="POSIX has no way to hold a file")


class Work:
    """The private folder of a write, with a boot file and an app file in it."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(mode=0o700)
        self.folder = folder
        self.protection: object = Protection(str(folder), applied=os.name == "nt", failed=False)
        self.files: dict[str, Staged] = {}
        self.app = self.add("app")
        self.add("boot")
        self.mark = a_mark()

    def add(self, role: str, place: Path | None = None) -> Path:
        file = (place or self.folder) / f"{role}.bin"
        file.write_bytes(f"The {role} image".encode())
        self.files[role] = Staged(str(file), hashlib.sha256(file.read_bytes()).hexdigest())
        return file

    def write(self, argv, on_line=print, *, silence=60):
        """Start the tool *argv* for this write, with the same mark each time."""
        given = a_pass(argv, mark=self.mark, files=self.files, folder=self.protection)
        return run_write(given, PORT, on_line, name="demo", silence=silence)

    def refuses(self) -> list[str]:
        """What another program cannot do to the app file now. What it can is undone."""
        aside = self.folder.parent / "aside.bin"

        def change():
            with open(self.app, "r+b") as file:
                file.write(b"T")

        def rename():
            os.rename(self.app, aside)
            os.rename(aside, self.app)

        def delete():
            kept = self.app.read_bytes()
            os.unlink(self.app)
            self.app.write_bytes(kept)

        refused = []
        for act in (change, rename, delete):
            try:
                act()
            except PermissionError:
                refused.append(act.__name__)
        return refused


@pytest.fixture
def work(tmp_path):
    yield Work(tmp_path / "work")
    while toolrun._still_held:
        toolrun._still_held.pop().close()


ALL = ["change", "rename", "delete"]


def refused_and_let_go(work: Work, witness: Path, expected: NotStarted) -> None:
    """No tool is started, its mark is not spent, and no file stays open."""
    assert work.write(leaves(witness)) == expected
    assert not witness.exists() and work.mark._why_not() == ""
    assert toolrun._still_held == []


def test_a_tool_reads_the_files_of_its_write_in_a_folder_made_for_it(tmp_path):
    work = Work(tmp_path / "work")
    work.protection = secure_dir(work.folder)
    script = "import sys; print(open(sys.argv[1], 'rb').read().decode())"

    assert work.write(child(script, work.app)) == Ended(0, ("The app image",))
    assert work.refuses() == [] and work.mark._why_not() != ""


def test_a_file_of_the_write_can_lie_further_down_in_its_folder(work):
    below = work.folder / "below"
    below.mkdir()
    work.add("data", below)

    assert work.write(child(SAYS)) == Ended(0, ("Connecting...",))


@on_windows
def test_a_path_in_other_letters_is_the_same_file(work):
    work.files["app"] = Staged(str(work.app).upper().replace("\\", "/"), work.files["app"].sha256)

    assert work.write(child(SAYS)) == Ended(0, ("Connecting...",))


def test_a_folder_others_can_enter_starts_no_tool_and_spends_no_mark(work, witness):
    closed = work.protection
    if os.name == "nt":
        work.protection = Protection(str(work.folder), applied=False, failed=True)
    else:
        work.folder.chmod(0o755)
    refused_and_let_go(work, witness, NOT_CLOSED)

    work.folder.chmod(0o700)
    work.protection = closed
    assert work.write(leaves(witness)) == Ended(0, ("Connecting...",)) and witness.exists()


@pytest.mark.parametrize("folder", [None, "C:/work", object()])
def test_a_write_with_files_and_no_protected_folder_starts_no_tool(work, witness, folder):
    work.protection = folder

    refused_and_let_go(work, witness, NOT_CLOSED)


@pytest.mark.parametrize("mode, owner, closed", [
    (stat.S_IFDIR | 0o700, 1000, True),
    (stat.S_IFDIR | 0o755, 1000, False),
    (stat.S_IFDIR | 0o770, 1000, False),
    (stat.S_IFDIR | 0o710, 1000, False),
    (stat.S_IFDIR | 0o701, 1000, False),
    (stat.S_IFDIR | 0o700, 0, False),
    (stat.S_IFLNK | 0o700, 1000, False),
    (stat.S_IFREG | 0o700, 1000, False),
])
def test_only_a_real_folder_of_the_user_with_no_way_in_for_others_is_closed(mode, owner, closed):
    assert toolrun._closed_to_others(mode, owner, 1000) is closed


def link_to_a_folder(place: Path, behind: Path) -> None:
    behind.mkdir(exist_ok=True)
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(behind), str(place))
    else:
        place.symlink_to(behind, target_is_directory=True)


@pytest.mark.parametrize("add", [
    lambda folder: (folder / "other.bin").write_bytes(b""),
    lambda folder: ((folder / "below").mkdir(), (folder / "below/other.bin").write_bytes(b"")),
    lambda folder: link_to_a_folder(folder / "elsewhere", folder.parent / "behind"),
    lambda folder: os.link(folder / "app.bin", folder / "other.bin"),
], ids=["beside", "in a folder below", "behind a link", "a second name of a checked one"])
def test_a_file_that_was_not_checked_starts_no_tool(work, witness, add):
    add(work.folder)

    refused_and_let_go(work, witness, NOT_CHECKED)


def test_a_name_that_only_compares_as_equal_is_another_file(work, witness):
    work.add("kernel")
    # A Kelvin sign. Path takes it for the letter k on Windows, and the file system does not.
    (work.folder / "\u212aernel.bin").write_bytes(b"")

    refused_and_let_go(work, witness, NOT_CHECKED)


def test_a_folder_whose_name_only_compares_as_equal_is_another_folder(work, witness, tmp_path):
    (tmp_path / "wor\u212a").mkdir()
    for role in list(work.files):
        work.add(role, tmp_path / "wor\u212a")

    refused_and_let_go(work, witness, NOT_CHECKED if os.name == "nt" else NOT_SEEN)


@pytest.mark.parametrize("place", ["", "work-of-another"])
def test_a_file_outside_the_folder_starts_no_tool(work, witness, tmp_path, place):
    (tmp_path / place).mkdir(exist_ok=True)
    work.add("data", tmp_path / place)

    refused_and_let_go(work, witness, NOT_SEEN)


def test_a_folder_that_cannot_be_listed_starts_no_tool(work, witness, monkeypatch, caplog):
    below = work.folder / "below"
    below.mkdir()
    scandir = os.scandir

    def refuses(path):
        if Path(path) == below:
            raise PermissionError(13, "Access is denied")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", refuses)

    refused_and_let_go(work, witness, NOT_SEEN)
    assert isinstance(caplog.records[-1].exc_info[1], PermissionError)


def test_a_folder_that_is_gone_starts_no_tool(work, witness):
    work.folder.rename(work.folder.with_name("moved"))

    refused_and_let_go(work, witness, NOT_SEEN)


def test_a_file_changed_before_the_start_starts_no_tool(work, witness):
    work.app.write_bytes(b"The app imagE")

    refused_and_let_go(work, witness, CHANGED)
    assert work.refuses() == []


@pytest.mark.parametrize("instead", [lambda file: None, Path.mkdir], ids=["gone", "a folder"])
def test_a_file_that_cannot_be_read_starts_no_tool(work, witness, caplog, instead):
    work.app.unlink()
    instead(work.app)

    refused_and_let_go(work, witness, NOT_KEPT)
    assert isinstance(caplog.records[-1].exc_info[1], OSError)


def test_a_link_in_the_place_of_a_file_starts_no_tool(work, witness, tmp_path):
    image = work.app.rename(tmp_path / "image.bin")
    try:
        work.app.symlink_to(image)
    except OSError:
        pytest.skip("this account may not make a link")

    assert work.write(leaves(witness)) in (NOT_KEPT, CHANGED)
    assert not witness.exists() and work.mark._why_not() == ""


@on_windows
def test_on_windows_a_link_is_opened_itself(work, monkeypatch):
    import _winapi
    asked, create = [], _winapi.CreateFile
    monkeypatch.setattr(_winapi, "CreateFile", lambda *args: asked.append(args) or create(*args))

    toolrun._opened(str(work.app)).close()

    (name, access, share, _, disposition, flags, _), = asked
    assert (name, access, disposition) == (str(work.app), _winapi.GENERIC_READ,
                                           _winapi.OPEN_EXISTING)
    # FILE_SHARE_READ and FILE_FLAG_OPEN_REPARSE_POINT.
    assert (share, flags) == (0x1, 0x00200000)


def test_on_posix_no_link_is_followed_and_no_pipe_waited_for(monkeypatch):
    for name, bit in [("O_NOFOLLOW", 0x100), ("O_NONBLOCK", 0x200), ("O_NOCTTY", 0x400)]:
        monkeypatch.setattr(os, name, bit, raising=False)
    asked = []
    monkeypatch.setattr(os, "open", lambda path, flags: asked.append((path, flags)) or 7)

    assert toolrun._opened_on_posix("/work/app.bin", os.O_RDONLY) == 7
    assert asked == [("/work/app.bin", os.O_RDONLY | 0x100 | 0x200 | 0x400)]


@on_windows
def test_a_file_the_app_cannot_take_over_from_the_system_is_let_go(work, witness, monkeypatch):
    import msvcrt

    def fails(handle, flags):
        raise OSError(24, "Too many open files")

    monkeypatch.setattr(msvcrt, "open_osfhandle", fails)

    refused_and_let_go(work, witness, NOT_KEPT)
    assert work.refuses() == []


def test_what_may_have_no_end_is_not_read_as_a_file(monkeypatch):
    end, other_end = os.pipe()
    for name in ("_opened_on_windows", "_opened_on_posix"):
        monkeypatch.setattr(toolrun, name, lambda path, flags: end)

    try:
        # While the error is kept, so is what the app opened, unless it was closed.
        with pytest.raises(OSError, match="no plain file") as refused:
            toolrun._opened("app.bin")
        with pytest.raises(OSError):
            os.fstat(end)
        del refused
    finally:
        os.close(other_end)


@pytest.mark.skipif(os.name == "nt", reason="no pipe lies in a folder on Windows")
def test_a_pipe_in_the_place_of_a_file_is_not_waited_for(work, witness):
    work.app.unlink()
    os.mkfifo(work.app)

    refused_and_let_go(work, witness, NOT_KEPT)


@on_windows
def test_a_file_that_another_program_can_write_starts_no_tool(work, witness):
    with open(work.app, "r+b"):
        refused_and_let_go(work, witness, NOT_KEPT)

    assert work.write(leaves(witness)) == Ended(0, ("Connecting...",))


@on_windows
@pytest.mark.parametrize("gone", [True, False], ids=["gone", "not seen gone"])
def test_no_other_program_can_change_a_file_while_the_tool_runs(work, tmp_path, monkeypatch, gone):
    if not gone:
        not_seen_gone(monkeypatch)
    go, refused = tmp_path / "go on", []
    script = ("import os, sys, time\n" + SAYS + "\n"
              "while not os.path.exists(sys.argv[1]): time.sleep(0.01)")

    def on_line(line):
        if line == "Connecting...":
            refused.append(work.refuses())
            go.touch()

    end = work.write(child(script, go), on_line)

    assert end == (Ended if gone else NotSeenGone)(0, ("Connecting...",))
    assert refused == [ALL]
    assert work.refuses() == ([] if gone else ALL)
    while toolrun._still_held:
        toolrun._still_held.pop().close()
    assert work.refuses() == []


@on_windows
@pytest.mark.parametrize("how, held", [
    ("ended", False), ("cancelled", False), ("not started", False), ("stopped", False),
    ("another board", False), ("spent", False),
    ("app error", False), ("interrupt", False), ("interrupt at the exit", False),
    ("cancelled, not seen gone", True), ("app error, not seen gone", True),
    ("interrupt, not seen gone", True)])
def test_the_files_are_let_go_only_when_nothing_can_still_read_them(
        work, tmp_path, monkeypatch, how, held):
    if how.endswith("not seen gone"):
        not_seen_gone(monkeypatch)
    if how == "spent":
        work.mark._spend()
    by_itself = how in ("ended", "interrupt at the exit")
    stop, argv = threading.Event(), child(SAYS + ("" if by_itself else WAITS))
    if how == "stopped":
        stop.set()
    if how == "not started":
        argv = [str(tmp_path / "missing.exe")]
    page = Page(*{
        "app error": ("Connecting", RuntimeError("The page is gone.")),
        "interrupt": ("Connecting", KeyboardInterrupt()),
        "interrupt at the exit": ("[exit ", KeyboardInterrupt()),
    }.get(how.removesuffix(", not seen gone"), ("never", RuntimeError())))
    raised = {"another board": PortChanged, "spent": StaleMark, "interrupt": KeyboardInterrupt,
              "interrupt, not seen gone": KeyboardInterrupt,
              "interrupt at the exit": KeyboardInterrupt}

    def on_line(line):
        if how.startswith("cancelled") and line == "Connecting...":
            stop.set()
        page(line)

    with tool_process.for_work(stop, check=lambda: how != "another board"):
        if how in raised:
            with pytest.raises(raised[how]):
                work.write(argv, on_line)
        else:
            work.write(argv, on_line)

    assert work.refuses() == (ALL if held else [])


@on_windows
def test_the_files_are_let_go_as_soon_as_the_tool_is_seen_gone_after_all(work, monkeypatch):
    left = []
    with monkeypatch.context() as patched, tool_process.for_work(threading.Event(), left):
        not_seen_gone(patched)
        assert work.write(child(SAYS)) == NotSeenGone(0, ("Connecting...",))
        assert work.refuses() == ALL

    (tree,) = left
    while not tree.gone():
        time.sleep(0.01)
    assert work.refuses() == [] and toolrun._still_held == []
    tree.close()


REWRITES = "import sys; open(sys.argv[1], 'wb').write(b'other'); "


@pytest.mark.parametrize("ended", [0, 1, "cancelled", "app error", "not seen gone"])
def test_a_file_that_changed_during_the_run_is_named(work, monkeypatch, ended):
    monkeypatch.setattr(toolrun, "_SHARE_READ", 7)
    if ended == "not seen gone":
        not_seen_gone(monkeypatch)
    stop = threading.Event()
    said = ("Connecting...",)
    script = REWRITES + SAYS + {0: "", 1: "sys.exit(1)", "not seen gone": ""}.get(ended, WAITS)
    page = Page("Connecting" if ended == "app error" else "never", RuntimeError())

    def on_line(line):
        if ended == "cancelled" and line == said[0]:
            stop.set()
        page(line)

    with tool_process.for_work(stop):
        end = work.write(child(script, work.app), on_line)

    assert end == {
        0: Ended(0, said, ("app",)), 1: Ended(1, said, ("app",)),
        "cancelled": CutShort("cancelled", said, True, ("app",)),
        "app error": CutShort("app error", said, True, ("app",)),
        "not seen gone": NotSeenGone(0, said, ("app",))}[ended]


def test_a_path_that_leads_to_another_file_after_the_run_is_named(tmp_path):
    way, elsewhere = tmp_path / "way", tmp_path / "elsewhere"
    link_to_a_folder(way, tmp_path / "behind")
    work = Work(way / "work")
    (elsewhere / "work").mkdir(parents=True)
    for file in work.folder.iterdir():
        (elsewhere / "work" / file.name).write_text("Another image")

    def on_line(line):
        if type(line) is CommandEcho:
            way.unlink()
            link_to_a_folder(way, elsewhere)

    end = work.write(child("import sys; print(open(sys.argv[1]).read())", work.app), on_line)

    assert end == Ended(0, ("Another image",), changed=("app", "boot"))


def test_a_file_that_cannot_be_read_after_the_run_is_not_said_to_have_changed(
        work, monkeypatch, caplog):
    digest, asked = hashlib.file_digest, []

    def fails_at_the_third(file, name):
        asked.append(file)
        if len(asked) == 3:
            raise OSError(1117, "The request could not be performed")
        return digest(file, name)

    monkeypatch.setattr(hashlib, "file_digest", fails_at_the_third)

    assert work.write(child(SAYS)) == Ended(0, ("Connecting...",), unsure=True)
    assert len(asked) == 4 and isinstance(caplog.records[-1].exc_info[1], OSError)


ADDS = [
    lambda folder: (folder / "other.bin").write_bytes(b""),
    lambda folder: link_to_a_folder(folder / "elsewhere", folder.parent / "behind"),
]


@pytest.mark.parametrize("add", ADDS, ids=["a file", "a link to a folder"])
def test_a_file_added_while_the_page_shows_the_command_starts_no_tool(work, witness, add):
    end = work.write(leaves(witness), lambda line: type(line) is CommandEcho and add(work.folder))

    assert end == NOT_CHECKED and not witness.exists() and work.mark._why_not() == ""
    assert toolrun._still_held == []


@pytest.mark.parametrize("add", ADDS, ids=["a file", "a link to a folder"])
@pytest.mark.parametrize("at", ["Connecting", "[exit "])
def test_a_file_added_while_the_tool_runs_counts_as_a_change(work, add, at):
    end = work.write(child(SAYS), lambda line: line.startswith(at) and add(work.folder))

    assert end == Ended(0, ("Connecting...",), changed=("folder",))


@pytest.mark.parametrize("fails_at, expected", [
    (2, NOT_SEEN), (3, Ended(0, ("Connecting...",), unsure=True))], ids=["the start", "the end"])
def test_a_folder_that_cannot_be_counted_again(work, monkeypatch, caplog, fails_at, expected):
    scandir, asked = os.scandir, []

    def refuses(path):
        if Path(path) == work.folder:
            asked.append(path)
            if len(asked) == fails_at:
                raise PermissionError(13, "Access is denied")
        return scandir(path)

    monkeypatch.setattr(os, "scandir", refuses)

    assert work.write(child(SAYS)) == expected
    assert isinstance(caplog.records[-1].exc_info[1], PermissionError)


def test_a_write_with_no_files_counts_no_folder(tmp_path):
    (tmp_path / "other.bin").write_bytes(b"")
    given = a_pass(child(SAYS), folder=Protection(str(tmp_path), applied=True, failed=False))

    assert run_write(given, PORT, print, name="demo", silence=60) == Ended(0, ("Connecting...",))


def test_an_erase_needs_no_folder(tmp_path):
    given = a_pass(child(SAYS), folder=Protection(str(tmp_path), applied=False, failed=True))

    end = run_write(given, PORT, print, name="demo", silence=60)

    assert end == Ended(0, ("Connecting...",))
