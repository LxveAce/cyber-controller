"""A batch interpreter simulates failed moves in memory so we can check rollback without swapping
files or starting a program.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import os
import re

import pytest

from src.core import install
from src.core import self_update as su
from tests import exe_images as img

CUR = r"C:\Apps\cc.exe"
NEW = r"C:\Apps\cyber-controller-v9.9.9-windows-x64.exe.new"
KEPT = r"C:\Apps\cc.previous.exe"
ASIDE = r"C:\Apps\cc.previous.exe.new"
MARKER = r"C:\Apps\cc.exe.update-failed"
WAIT = ('tasklist /FI "PID eq 77" 2>nul | find "77" >nul', "if not errorlevel 1 (",
        "  ping -n 2 127.0.0.1 >nul", "  goto wait", ")")
TEN_TRIES = ("set /a tries+=1", "if %tries% lss 10 (", "  ping -n 2 127.0.0.1 >nul")
UPDATE_NOTE = ('update did not apply - could not replace the running binary. staged update left '
               f'at "{NEW}"')
BACK_NOTE = ('going back did not apply - could not replace the running binary. kept copy left '
             f'at "{KEPT}"')


def lines(script: str) -> list[str]:
    assert script.endswith("\r\n") and "\n" not in script.replace("\r\n", "")
    return script.split("\r\n")[:-1]


@pytest.mark.parametrize("program, kept", [
    (CUR, KEPT),
    (r"C:\Apps\CyberController.EXE", r"C:\Apps\CyberController.previous.EXE"),
    (r"C:\Apps\cyber-controller-v2.0.1-windows-x64.exe",
     r"C:\Apps\cyber-controller-v2.0.1-windows-x64.previous.exe"),
    ("/opt/cc/cyber-controller", "/opt/cc/cyber-controller.previous"),
])
def test_the_kept_copy_has_one_name_that_ends_as_the_program_does(program, kept):
    assert su.kept_copy_path(program) == kept
    assert su.set_aside_path(program) == kept + ".new"
    assert su.kept_copy_path(program) == su.kept_copy_path(program), "the same at every update"


def test_an_update_moves_the_new_program_in_and_then_keeps_the_one_it_replaced():
    assert lines(su.win_swap_script(77, NEW, CUR)) == [
        "@echo off",
        ":wait", *WAIT,
        "set /a tries=0",
        ":try",
        f'move /Y "{NEW}" "{CUR}" >nul',
        "if not errorlevel 1 goto swapped",
        *TEN_TRIES, "  goto try", ")",
        f'>"{MARKER}" echo {UPDATE_NOTE}',
        f'del "{ASIDE}" >nul 2>nul',
        "goto relaunch",
        ":swapped",
        f'del "{MARKER}" >nul 2>nul',
        f'if not exist "{ASIDE}" goto relaunch',
        "set /a tries=0",
        ":keep",
        f'move /Y "{ASIDE}" "{KEPT}" >nul',
        "if not errorlevel 1 goto relaunch",
        *TEN_TRIES, "  goto keep", ")",
        ":relaunch",
        f'start "" "{CUR}"',
        'del "%~f0"',
    ]


def test_going_back_is_the_same_script_with_the_kept_copy_as_the_program_to_put_in_place():
    update = lines(su.win_swap_script(77, KEPT, CUR))
    back = lines(su.win_swap_script(77, KEPT, CUR, going_back=True))

    assert f'move /Y "{KEPT}" "{CUR}" >nul' in back
    assert [(a, b) for a, b in zip(update, back, strict=True) if a != b] == [(
        f'>"{MARKER}" echo update did not apply - could not replace the running binary. '
        f'staged update left at "{KEPT}"',
        f'>"{MARKER}" echo {BACK_NOTE}')]


MOVE = re.compile(r'move /Y "([^"]*)" "([^"]*)" >nul')


@pytest.mark.parametrize("program", [CUR, r"C:\Apps\cc", r"C:\Tools\100%CPU\cc.exe"])
@pytest.mark.parametrize("going_back", [False, True], ids=["an update", "going back"])
def test_the_programs_own_name_is_only_ever_moved_onto(program, going_back):
    new = su.kept_copy_path(program) if going_back else program + ".new"
    own = program.replace("%", "%%")
    script = lines(su.win_swap_script(77, new, program, going_back=going_back))

    moves = [MOVE.fullmatch(line).groups() for line in script if line.startswith("move ")]
    assert [target for _, target in moves] == [own, su.kept_copy_path(program).replace("%", "%%")]
    assert own not in [source for source, _ in moves], "never moved away"
    assert not [line for line in script if line.startswith("del ") and f'"{own}"' in line]
    assert script[-2] == f'start "" "{own}"', "every path ends by starting it"


def test_a_percent_sign_is_doubled_in_every_path_and_in_nothing_else():
    cur = r"C:\Tools\100%CPU\cc.exe"
    script = su.win_swap_script(77, cur + ".new", cur, going_back=False)

    paths = re.findall(r'"([A-Z]:\\[^"]*)"', script)
    assert len(paths) == 10 and all(r"\100%%CPU" + "\\" in path for path in paths)
    assert {path.rsplit("\\", 1)[-1] for path in paths} == {
        "cc.exe", "cc.exe.new", "cc.exe.update-failed", "cc.previous.exe", "cc.previous.exe.new"}
    rest = script.replace("100%%CPU", "")
    assert (rest.count("%"), rest.count("%tries%"), rest.count("%~f0")) == (5, 2, 1)


class Folder:
    """Map filenames to contents and count failed attempts for each move."""

    def __init__(self, files: dict, fails: dict):
        self.files, self.fails = dict(files), dict(fails)
        self.started, self.note, self.steps = None, None, 0

    def _plain(self, line: str) -> str:
        return line.replace("%%", "%")

    def run(self, script: str, own: str) -> None:
        text = lines(script)
        labels = {line[1:]: at for at, line in enumerate(text) if line.startswith(":")}
        at, level, tries = 0, 0, 0
        while at < len(text):
            self.steps += 1
            assert self.steps < 2000, "the script never ends"
            assert own in self.files, f"the program's own name is missing before: {text[at]}"
            line, block = text[at], None
            if line.endswith(" ("):
                end = text.index(")", at)
                line, block, after = line[:-2], text[at + 1:end], end + 1
            else:
                after = at + 1
            jump = None
            if line in ("@echo off",) or line.startswith((":", "ping ")):
                pass
            elif line.startswith("tasklist "):
                level = 1                                   # the app has gone
            elif line == "set /a tries=0":
                tries = 0
            elif line == "set /a tries+=1":
                tries += 1
            elif line == "if not errorlevel 1":
                jump = block if level == 0 else None
            elif line == "if %tries% lss 10":
                jump = block if tries < 10 else None
            elif line.startswith("if not errorlevel 1 goto "):
                jump = [line[len("if not errorlevel 1 "):]] if level == 0 else None
            elif line.startswith("if not exist "):
                name, _, then = self._plain(line[len("if not exist "):]).rpartition('" ')
                jump = [then] if name.strip('"') not in self.files else None
            elif line.startswith("goto "):
                jump = [line]
            elif (moved := MOVE.fullmatch(line)) is not None:
                source, target = (self._plain(name) for name in moved.groups())
                if source not in self.files or self.fails.get(source, 0) > 0:
                    self.fails[source] = self.fails.get(source, 0) - 1
                    level = 1
                else:
                    self.files[target] = self.files.pop(source)
                    level = 0
            elif line.startswith('>"'):
                name, _, said = self._plain(line[2:]).partition('" echo ')
                self.files[name] = self.note = said
            elif line == 'del "%~f0"':
                assert after == len(text), "the script removes itself last"
            elif line.startswith('del "') and line.endswith('" >nul 2>nul'):
                self.files.pop(self._plain(line[5:-12]), None)
            elif line.startswith('start "" "'):
                self.started = self._plain(line[10:-1])
            else:
                pytest.fail(f"a line the reader does not know: {line}")
            for step in jump or ():
                step = step.strip()
                if step.startswith("goto "):
                    after = labels[step[5:]]
            at = after
        assert own in self.files


def folder(program=CUR, *, kept_before="version 1", set_aside=True,
           **fails) -> tuple[Folder, dict]:
    names = {"own": program, "new": program + ".new", "kept": su.kept_copy_path(program),
             "aside": su.set_aside_path(program), "note": su.failed_update_marker(program)}
    files = {names["own"]: "version 2", names["new"]: "version 3"}
    if kept_before is not None:
        files[names["kept"]] = kept_before
    if set_aside:
        files[names["aside"]] = "version 2"
    return Folder(files, {names[name]: count for name, count in fails.items()}), names


def test_the_reader_fails_a_script_that_moves_the_program_away_first():
    beside, name = folder()
    put_in = f'move /Y "{name["new"]}" "{CUR}" >nul\r\n'
    script = su.win_swap_script(77, name["new"], CUR)
    assert script.count(put_in) == 1

    with pytest.raises(AssertionError, match="the program's own name is missing"):
        beside.run(script.replace(put_in, f'move /Y "{CUR}" "{KEPT}" >nul\r\n' + put_in), CUR)


@pytest.mark.parametrize("program", [CUR, r"C:\Tools\100%CPU\cc.exe"])
@pytest.mark.parametrize("kept_before", ["version 1", None], ids=["a copy kept", "none kept"])
def test_an_update_that_applies_keeps_the_program_it_replaced_as_the_one_copy(program,
                                                                             kept_before):
    beside, name = folder(program, kept_before=kept_before, new=3, aside=4)
    beside.run(su.win_swap_script(77, name["new"], program), program)

    assert beside.files == {name["own"]: "version 3", name["kept"]: "version 2"}
    assert beside.started == program and beside.note is None


@pytest.mark.parametrize("kept_before", ["version 1", None], ids=["a copy kept", "none kept"])
def test_an_update_that_cannot_be_put_in_place_leaves_everything_as_it_was(kept_before):
    beside, name = folder(kept_before=kept_before, new=10)
    beside.run(su.win_swap_script(77, name["new"], CUR), CUR)

    kept = {} if kept_before is None else {KEPT: kept_before}
    assert beside.files == {CUR: "version 2", name["new"]: "version 3", **kept, MARKER: (
        'update did not apply - could not replace the running binary. staged update left at '
        f'"{name["new"]}"')}
    assert beside.started == CUR


def test_the_ninth_failure_is_not_the_last_try():
    beside, name = folder(new=9)
    beside.run(su.win_swap_script(77, name["new"], CUR), CUR)

    assert beside.files == {CUR: "version 3", KEPT: "version 2"} and beside.note is None


def test_an_update_whose_new_program_has_gone_changes_nothing():
    beside, name = folder()
    del beside.files[name["new"]]
    beside.run(su.win_swap_script(77, name["new"], CUR), CUR)

    assert beside.files[CUR] == "version 2" and beside.files[KEPT] == "version 1"
    assert ASIDE not in beside.files and beside.started == CUR and beside.note is not None


def test_a_copy_that_cannot_be_moved_to_its_name_leaves_the_older_kept_copy():
    beside, name = folder(aside=10)
    beside.run(su.win_swap_script(77, name["new"], CUR), CUR)

    assert beside.files == {CUR: "version 3", KEPT: "version 1", ASIDE: "version 2"}
    assert beside.started == CUR and beside.note is None


def test_an_update_with_nothing_set_aside_keeps_nothing_and_leaves_the_kept_copy():
    beside, name = folder(set_aside=False)
    beside.run(su.win_swap_script(77, name["new"], CUR), CUR)

    assert beside.files == {CUR: "version 3", KEPT: "version 1"} and beside.started == CUR


def test_a_stale_notice_goes_when_a_swap_applies():
    beside, name = folder()
    beside.files[MARKER] = "an older notice"
    beside.run(su.win_swap_script(77, name["new"], CUR), CUR)

    assert MARKER not in beside.files


def test_going_back_swaps_the_kept_copy_in_and_keeps_the_program_it_replaced():
    beside, _ = folder(kept=2, aside=1)
    del beside.files[CUR + ".new"]
    beside.run(su.win_swap_script(77, KEPT, CUR, going_back=True), CUR)

    assert beside.files == {CUR: "version 1", KEPT: "version 2"}
    assert beside.started == CUR and beside.note is None


def test_going_back_that_cannot_be_done_leaves_both_programs_and_says_so():
    beside, _ = folder(kept=10)
    del beside.files[CUR + ".new"]
    beside.run(su.win_swap_script(77, KEPT, CUR, going_back=True), CUR)

    assert beside.files == {CUR: "version 2", KEPT: "version 1", MARKER: BACK_NOTE}
    assert beside.started == CUR


@pytest.mark.parametrize("going_back", [False, True], ids=["an update", "going back"])
def test_no_run_of_failures_leaves_the_programs_own_name_without_a_program(going_back):
    """The program's name must survive every combination of failed moves and backup files."""
    whole = {"version 1", "version 2", "version 3"}
    for first, second, aside, kept_before in itertools.product(
            range(12), range(12), (True, False), ("version 1", None)):
        if going_back and kept_before is None:
            continue
        beside, name = folder(kept_before=kept_before, set_aside=aside)
        source = KEPT if going_back else name["new"]
        beside.fails = {source: first, ASIDE: second}
        beside.run(su.win_swap_script(77, source, CUR, going_back=going_back), CUR)

        assert beside.files[CUR] in whole and beside.started == CUR
        assert (beside.note is None) == (first < 10), (first, second)
        if first >= 10:
            assert beside.files[CUR] == "version 2" and ASIDE not in beside.files
            assert beside.files.get(KEPT) == kept_before, "the kept copy is as it was"


RUNNING = b"the running program, a stand-in that is never run"
SHA = hashlib.sha256(RUNNING).hexdigest()


@pytest.fixture
def beside(monkeypatch, tmp_path):
    """A temporary executable beside the app directory."""
    monkeypatch.setattr(install, "_CONFIG_DIR", tmp_path / "home")
    folder = tmp_path / "program"
    folder.mkdir()
    exe = folder / "cc.exe"
    exe.write_bytes(RUNNING)
    return exe


def names(exe) -> list[str]:
    return sorted(path.name for path in exe.parent.iterdir())


def test_the_running_program_is_set_aside_whole_and_its_version_recorded(beside):
    assert su.keep_running_program(str(beside), "2.0.1") == SHA

    assert names(beside) == ["cc.exe", "cc.previous.exe.new"]
    assert (beside.parent / "cc.previous.exe.new").read_bytes() == RUNNING
    assert beside.read_bytes() == RUNNING
    assert install.kept_copy_version(SHA) == "2.0.1"


def test_setting_aside_does_not_touch_the_copy_already_kept(beside):
    kept = beside.parent / "cc.previous.exe"
    kept.write_bytes(b"the copy kept by the update before")
    (beside.parent / "cc.previous.exe.new").write_bytes(b"what an earlier attempt set aside")

    su.keep_running_program(str(beside), "2.0.1")

    assert kept.read_bytes() == b"the copy kept by the update before"
    assert (beside.parent / "cc.previous.exe.new").read_bytes() == RUNNING


def test_a_program_that_cannot_be_read_is_not_set_aside(beside):
    beside.unlink()
    with pytest.raises(su.SelfUpdateError, match="could not keep a copy of the running program"):
        su.keep_running_program(str(beside), "2.0.1")

    assert names(beside) == [] and install.kept_copies() == {}


def test_a_copy_that_does_not_read_back_is_not_set_aside(beside, monkeypatch):
    earlier = beside.parent / "cc.previous.exe.new"
    earlier.write_bytes(b"what an earlier attempt set aside")
    monkeypatch.setattr(su, "sha256_file", lambda path: "0" * 64)

    with pytest.raises(su.SelfUpdateError, match="does not read back"):
        su.keep_running_program(str(beside), "2.0.1")

    assert names(beside) == ["cc.exe", "cc.previous.exe.new"]
    assert earlier.read_bytes() == b"what an earlier attempt set aside"
    assert install.kept_copies() == {}


def test_a_copy_whose_version_cannot_be_recorded_is_not_left_set_aside(beside, monkeypatch):
    def full(*args, **kwargs):
        raise OSError(28, "a stand-in: no room")

    monkeypatch.setattr(install, "record_kept_copy", full)
    with pytest.raises(su.SelfUpdateError, match="could not record which version"):
        su.keep_running_program(str(beside), "2.0.1")

    assert names(beside) == ["cc.exe"]


def test_dropping_what_was_set_aside_leaves_the_kept_copy(beside):
    kept = beside.parent / "cc.previous.exe"
    kept.write_bytes(b"kept")
    su.keep_running_program(str(beside), "2.0.1")
    su.drop_set_aside(str(beside))
    su.drop_set_aside(str(beside))

    assert names(beside) == ["cc.exe", "cc.previous.exe"] and kept.read_bytes() == b"kept"


def test_the_record_names_the_newest_copy_and_the_one_before_it(beside):
    one, two, three = "1" * 64, "2" * 64, "3" * 64
    assert install.kept_copies() == {} and install.kept_copy_version(one) is None

    install.record_kept_copy(one, "2.0.0")
    install.record_kept_copy(two, "2.0.1")
    assert list(install.kept_copies().items()) == [(two, "2.0.1"), (one, "2.0.0")]

    install.record_kept_copy(two, "2.0.1")
    assert list(install.kept_copies().items()) == [(two, "2.0.1"), (one, "2.0.0")], (
        "a second try of the same swap forgets nothing")

    install.record_kept_copy(three, "2.1.0-beta.1")
    assert list(install.kept_copies().items()) == [(three, "2.1.0-beta.1"), (two, "2.0.1")]
    assert install.kept_copy_version(one) is None


@pytest.mark.parametrize("written", [
    "", "not json", "[]", '"text"', "7", "{", '{"' + "1" * 64 + '": 7}',
    '{"' + "1" * 64 + '": "not a version"}', '{"short": "2.0.1"}',
    '{"' + "G" * 64 + '": "2.0.1"}', "[" * 5000,
])
def test_a_record_that_cannot_be_read_names_nothing(beside, written):
    install.config_dir().mkdir()
    (install.config_dir() / ".kept_copies").write_text(written, encoding="utf-8")

    assert install.kept_copies() == {}


def test_an_entry_that_cannot_be_read_does_not_hide_one_that_can(beside):
    install.config_dir().mkdir()
    (install.config_dir() / ".kept_copies").write_text(
        json.dumps({"1" * 64: "2.0.1", "2" * 64: None, "x": "2.0.0"}), encoding="utf-8")

    assert install.kept_copies() == {"1" * 64: "2.0.1"}


def test_a_record_that_cannot_be_written_raises(beside):
    install.config_dir().mkdir()
    (install.config_dir() / ".kept_copies").mkdir()

    with pytest.raises(OSError):
        install.record_kept_copy("1" * 64, "2.0.1")


class Helper:
    """Record the helper launch and consume its script."""

    def __init__(self):
        self.scripts = []

    def __call__(self, argv, **kwargs):
        with open(argv[-1], "rb") as fh:
            self.scripts.append(fh.read().decode(su._oem_encoding()))
        os.remove(argv[-1])
        return object()


@pytest.fixture
def built(beside, monkeypatch):
    """The program as a frozen single-file build with a kept copy that passes the header check."""
    monkeypatch.setattr(su, "is_frozen", lambda: True)
    monkeypatch.setattr(su, "installed_kind", lambda: "onefile")
    monkeypatch.setattr(su, "current_exe", lambda: str(beside))
    kept = beside.parent / "cc.previous.exe"
    kept.write_bytes(img.image_for("windows-x64"))
    helper = Helper()
    monkeypatch.setattr(su.subprocess, "Popen", helper)
    return helper


def test_going_back_sets_the_running_program_aside_and_hands_the_kept_copy_to_the_helper(
        beside, built):
    kept = str(beside.parent / "cc.previous.exe")
    su.go_back(str(beside), "windows-x64", pid=77, argv=[str(beside), "--ui", "web"])

    assert (beside.parent / "cc.previous.exe.new").read_bytes() == RUNNING
    assert install.kept_copy_version(SHA) == su.__version__
    assert built.scripts == [su.win_swap_script(77, kept, str(beside), going_back=True)]
    assert beside.read_bytes() == RUNNING, "the helper, and nothing here, replaces the program"


@pytest.mark.parametrize("frozen, kind, key", [
    (False, "source", "windows-x64"), (True, "onedir", "windows-x64"),
    (True, "unknown", "windows-x64"), (True, "onefile", "linux-x64"),
    (True, "onefile", "macos-arm64"),
], ids=["source", "installed", "unknown", "linux", "macos"])
def test_where_no_copy_is_kept_going_back_is_refused_and_nothing_is_set_aside(
        beside, built, monkeypatch, frozen, kind, key):
    monkeypatch.setattr(su, "is_frozen", lambda: frozen)
    monkeypatch.setattr(su, "installed_kind", lambda: kind)
    before = names(beside)

    with pytest.raises(su.SelfUpdateError, match="keeps no copy of the program to go back to"):
        su.go_back(str(beside), key, pid=77, argv=[str(beside)])

    assert names(beside) == before and built.scripts == [] and install.kept_copies() == {}


@pytest.mark.parametrize("kept", [None, b"MZ" + b"\x00" * 200, b""],
                         ids=["none", "not a program", "empty"])
def test_a_kept_copy_that_is_not_a_program_is_not_put_in_place(beside, built, kept):
    path = beside.parent / "cc.previous.exe"
    path.unlink()
    if kept is not None:
        path.write_bytes(kept)
    before = names(beside)

    with pytest.raises(su.SelfUpdateError):
        su.go_back(str(beside), "windows-x64", pid=77, argv=[str(beside)])

    assert names(beside) == before and built.scripts == [] and install.kept_copies() == {}


def test_a_helper_that_does_not_start_leaves_the_program_and_the_kept_copy(beside, built,
                                                                          monkeypatch):
    def no_cmd(*args, **kwargs):
        raise FileNotFoundError(2, "a stand-in: no cmd")

    monkeypatch.setattr(su.subprocess, "Popen", no_cmd)
    kept = (beside.parent / "cc.previous.exe").read_bytes()

    with pytest.raises(su.SelfUpdateError, match="the kept copy was not put in place"):
        su.go_back(str(beside), "windows-x64", pid=77, argv=[str(beside)])

    assert names(beside) == ["cc.exe", "cc.previous.exe"]
    assert beside.read_bytes() == RUNNING
    assert (beside.parent / "cc.previous.exe").read_bytes() == kept


def test_an_update_handed_over_after_setting_aside_gets_the_script_that_keeps_it(beside, built):
    new = beside.parent / "cyber-controller-v9.9.9-windows-x64.exe.new"
    new.write_bytes(img.image_for("windows-x64"))

    su.keep_running_program(str(beside))
    su.apply(str(beside), str(new), "windows-x64", pid=77, argv=[str(beside)])

    assert built.scripts == [su.win_swap_script(77, str(new), str(beside))]
    assert f'move /Y "{su.set_aside_path(str(beside))}" "{su.kept_copy_path(str(beside))}"' in (
        built.scripts[0])
