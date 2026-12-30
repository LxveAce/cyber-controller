"""``pipeline.run`` takes a job from the request to its outcome. Nothing starts unless each step
before it gave what only it can make. No tool is started and no port is opened here.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.core import (
    admission,
    backup,
    firmware_file,
    firmware_files,
    flash_core,
    flash_engine,
    kept_files,
    tool_process,
)
from src.core.backends.sd_backend import DriveTarget
from src.core.firmware import backends as package
from src.core.firmware import images, pipeline, toolrun
from src.core.firmware.backend import (
    Backend,
    FromPackage,
    FromTool,
    Planned,
    Program,
    Stages,
    by_exit_code,
)
from src.core.firmware.backends import esptool
from src.core.firmware.outcome import Failed, Refused, Written
from src.core.firmware.pipeline import run
from src.core.firmware.plan import (
    CopyToVolume,
    Expect,
    File,
    FileRef,
    Folder,
    FromBoard,
    Port,
    RunTool,
)
from src.core.firmware.registry import Registry
from src.core.firmware.request import (
    Backup,
    Confirm,
    Erase,
    Firmware,
    FoundByTool,
    OnDrive,
    OnPort,
    OnUf2Volume,
    OwnFile,
    PiImage,
    Probe,
    Restore,
    ask,
)
from src.core.firmware.schema import (
    AssetMatch,
    GithubRelease,
    How,
    Images,
    PinnedAsset,
    PinnedRelease,
    Profile,
    Sha256,
)
from src.core.flash_engine import FlashEngine
from src.core.port_arbitration import PortArbiter
from src.core.storage import paths
from src.security.win_acl import Protection
from tests.esp_image_vectors import binary_partition_table, esp_image_bytes, partitions_for
from tests.github_stand_in import serve

PORT, MIB = "COM7", 1024 * 1024
BODY = b"the bytes of a firmware" * 9
FROM = "https://github.com/example/files"
URL = f"{FROM}/app.bin"
PROGRAM = Program(("demo-tool",), "PATH")
WRITE = ("--port", Port(), "send", File("app"))
BOARD = flash_core.Board("esp32s3", 8)
YES = frozenset(Confirm)
#: Where the table of ``partitions_for`` has the app and the data that names its slot.
APP_AT, SLOTS_AT = 0x20000, 0xF000
NOTHING = "Nothing was written."


def sha(data: bytes) -> Sha256:
    return Sha256(hashlib.sha256(data).hexdigest())


def tool(*argv, touches="writes board") -> RunTool:
    return RunTool(PROGRAM, argv, touches)


class Engine:
    """What the pipeline asks of ``FlashEngine``, and a log of when."""

    class Busy(Exception):
        """As the engine raises it, with or without words."""

    def __init__(self, log: list) -> None:
        self.log, self.stop = log, threading.Event()
        self.taken: str | None = None
        self.left = ""
        self.same_board = lambda: True
        self._arbiter = PortArbiter()
        self._here = SimpleNamespace(work=None)
        self._lock, self._busy_ports = threading.Lock(), {}

    @contextmanager
    def _port_guard(self, port, kind="", work_id="", same_board=None):
        self.log.append(("hold", port, kind, work_id))
        if self.taken is not None:
            raise self.Busy(self.taken)
        with (ExitStack() as ownership,
              tool_process.for_work(self.stop, [], check=lambda: self.same_board())):
            self._here.work = SimpleNamespace(
                port=port, ownership=ownership, held=[], stop=self.stop)
            try:
                yield
            finally:
                self.log.append(("let go",))

    def _left_on_the_port(self) -> str:
        return self.left

    def _writing(self, stoppable=True):
        if self.stop.is_set():
            return None
        self.log.append(("mark",))
        return tool_process._write_mark("flash on COM7", lambda: True)

    def uf2_drives(self):
        return [{"drive": "Q:\\", "label": "A board"}]


class Bench:
    """A firmware, its backend, its board and its tool, none of which is there."""

    def __init__(self, monkeypatch, root: Path) -> None:
        self.patch, self.log = monkeypatch, []
        self.engine = Engine(self.log)
        self.board, self.does = BOARD, lambda argv: 0
        self.write, self.reads = tool(*WRITE), ()
        self.files = None
        self.heard: list[str] = []
        self.name = "esptool"
        self.record = Backend(
            "esptool", "demo", "demo-tool", offered=True, find=lambda options: PROGRAM,
            reads_board=frozenset({"chip"}), ended=by_exit_code)
        self.source = PinnedRelease(
            "pinned_release", {"files": FROM},
            (PinnedAsset("app.bin", "files", "esp32s3", sha(BODY)),), "v1")
        self.github = serve(monkeypatch, {URL: BODY})
        monkeypatch.setattr(flash_core, "read_board", self._read_board)
        monkeypatch.setattr(tool_process, "run", self._run)
        monkeypatch.setattr(pipeline, "backends", lambda: {self.record.name: self.record})
        fetched = pipeline.fetch.obtain

        def obtain(ref, **given):
            self.log.append(("fetch", ref.role))
            return fetched(ref, **given)

        monkeypatch.setattr(pipeline.fetch, "obtain", obtain)

    def _read_board(self, port, on_line):
        self.log.append(("read board", port))
        return self.board

    def _run(self, command, on_line, *, seen, **given):
        kind = "write" if isinstance(command.touches, tool_process.WriteMark) else "start"
        self.log.append((kind, *command))
        seen.started = seen.all_read = True
        return self.does(list(command))

    def plan(self, asked):
        build = asked.build
        files = self.files
        if files is None:
            files = () if build is None else (
                FileRef("app", Expect("raw", asked.chip, build.pin), build.name, build.url),)
        write = self.write(asked) if callable(self.write) else self.write
        return Planned(files, write, self.reads)

    def run(self, job=None, target=None, *, engine=None, **given):
        module = SimpleNamespace(BACKEND=self.record, **dict.fromkeys(
            ("plan_flash", "plan_file", "plan_backup", "plan_restore", "plan_erase"), self.plan))
        self.patch.setattr(package, "BACKENDS", (module,))
        profile = Profile("demo", "Demo", How(self.record.name, self.record.options()),
                          self.source, "bundled", images=Images("merged-single-bin"))
        given = {"work_id": "w1", "consent": YES} | given
        request = ask(job or Firmware("demo"), target or OnPort(PORT), **given)
        return run(request, self.heard.append, engine=engine or self.engine,
                   registry=Registry({"demo": profile}, ()))

    def did(self, *kinds) -> list:
        return [entry for entry in self.log if entry[0] in kinds]


@pytest.fixture
def bench(monkeypatch, data_root):
    monkeypatch.setattr(flash_core, "_downloaded_paths", {})
    monkeypatch.setattr(kept_files, "secure_dir", lambda path: None)
    monkeypatch.setattr(kept_files, "secure_file", lambda path: None)
    monkeypatch.setattr(pipeline.win_acl, "secure_dir",
                        lambda path: Protection(str(path), applied=True, failed=False))
    return Bench(monkeypatch, data_root)


def folders_left() -> list[Path]:
    return [path for place in (Path(tempfile.gettempdir()), paths.root())
            for path in place.glob("cc-flash-*")]


def refused(bench, result, words="", why=None) -> Refused:
    """The refusal of *result*, once nothing is seen to have started or to be left."""
    outcome = result.outcome
    assert isinstance(outcome, Refused), outcome
    assert words in outcome.reason
    assert why is None or outcome.why == why
    assert not bench.did("write")
    assert not folders_left()
    return outcome


def own(body: bytes, name="mine.bin") -> OwnFile:
    path = Path(firmware_files.folder(), name)
    path.write_bytes(body)
    return OwnFile(name, sha(body))


def test_a_flash_runs_its_steps_in_their_order(bench):
    asked, spent = [], []
    conclude, write = pipeline._conclude, toolrun.run_write
    table = {"send": Stages(writing=("Block",))}
    bench.record = replace(bench.record, version=FromPackage("demo-package"),
                           stages={"4.8": table, "5.0": {}})
    bench.patch.setattr(pipeline.metadata, "version", {"demo-package": "4.8"}.__getitem__)
    bench.patch.setattr(pipeline, "_conclude", lambda *args, **given: (
        asked.append((args, given)), conclude(*args, **given))[1])
    bench.patch.setattr(toolrun, "run_write", lambda given, port, *args, **how: (
        spent.append((type(given), port)), write(given, port, *args, **how))[1])
    handed = {}

    def does(argv):
        handed.update(argv=argv, body=Path(argv[-1]).read_bytes(),
                      beside=os.listdir(os.path.dirname(argv[-1])))
        return 0

    bench.does = does
    result = bench.run()

    assert [entry[0] for entry in bench.log] == [
        "hold", "read board", "fetch", "mark", "write", "let go"]
    assert bench.log[0] == ("hold", PORT, "flash", "w1")
    assert handed["argv"][:-1] == ["demo-tool", "--port", PORT, "send"]
    assert handed["body"] == BODY and handed["beside"] == ["app.bin"]
    assert spent == [(admission.Admitted, PORT)]
    (((kind, _end), given),) = asked
    assert kind == "flash"
    assert given == {"ended": by_exit_code, "stages": table, "command": tuple(handed["argv"])}
    # The table names a line that the tool prints as it writes, and none came.
    assert not isinstance(result.outcome, Written) and result.plan and result.chip == "esp32s3"
    assert result.release == "v1" and not folders_left()


def test_a_good_run_is_written(bench):
    assert bench.run().outcome == Written(False)


@pytest.mark.parametrize("words", ["", "A tool the app ended on COM7 has not gone yet."])
def test_a_busy_port_ends_the_job_before_anything_runs(bench, words):
    bench.engine.taken = words

    outcome = refused(bench, bench.run(), words or "Port COM7 is busy", "busy")

    assert outcome.reason.startswith(NOTHING)
    assert bench.log == [("hold", PORT, "flash", "w1")]


def test_the_board_is_read_once_and_nothing_is_written_before_each_file_is_checked(bench):
    checks = []
    check, against = images.check, images.against_board
    bench.patch.setattr(images, "check", lambda *args, **given: (
        checks.append(tuple(bench.did("mark", "write"))), check(*args, **given))[1])
    bench.patch.setattr(images, "against_board", lambda *args, **given: (
        checks.append(tuple(bench.did("mark", "write"))), against(*args, **given))[1])

    bench.run()

    assert checks == [(), ()]
    assert bench.did("read board") == [("read board", PORT)]
    assert len(bench.did("write")) == 1


def test_a_backend_that_needs_nothing_of_the_board_opens_nothing_before_the_check(bench):
    bench.record = replace(bench.record, reads_board=frozenset())

    assert bench.run().outcome == Written(False)

    assert [entry[0] for entry in bench.log] == ["hold", "fetch", "mark", "write", "let go"]


def test_a_board_is_asked_once_however_often_its_answer_is_read(bench):
    request = ask(Erase(), OnPort(PORT), work_id="w1")
    with pipeline._hold(request, "esptool", bench.engine) as held:
        assert held.read_board(print) is held.read_board(print)
    assert len(bench.did("read board")) == 1
    with pytest.raises(RuntimeError):
        held.read_board(print)


def changed_at_the_pass(bench, change) -> None:
    """Call ``_clear`` with what *change* makes of the files that were checked."""
    clear = pipeline._clear
    bench.patch.setattr(pipeline, "_clear", lambda held, plan, checked, engine: clear(
        held, plan, change(checked), engine))


@pytest.mark.parametrize("change, words", [
    (lambda checked: {}, "has not checked the app file"),
    (lambda checked: {role: proof.file for role, proof in checked.items()},
     "has not checked the app file"),
    (lambda checked: {role: images.against_board(proof, replace(proof.board))
                      for role, proof in checked.items()}, "not checked against this board"),
], ids=["none", "a file that was only fetched", "another read of an equal board"])
def test_a_file_with_no_check_against_this_board_gets_no_pass(bench, change, words):
    changed_at_the_pass(bench, change)

    refused(bench, bench.run(), words, "not checked")

    assert not bench.did("mark")


def test_an_image_for_another_chip_is_refused_with_what_the_board_said(bench):
    body = esp_image_bytes(kind="app", chip_id=5, flash_size_code=3)
    bench.files = (FileRef("app", Expect(firmware_file.APP), "mine.bin"),)

    refused(bench, bench.run(own(body)), "The board reports esp32s3", "chip")


def test_a_plan_that_was_not_the_reviewed_one_fetches_nothing(bench):
    plan = bench.run().plan
    bench.log.clear()

    assert bench.run(reviewed=plan.digest()).outcome == Written(False)
    bench.log.clear()
    result = bench.run(reviewed="0" * 64)

    refused(bench, result, "not what was reviewed", "another plan")
    assert result.plan == plan
    assert not bench.did("fetch", "mark")


def test_with_nothing_reviewed_nothing_is_compared(bench):
    bench.patch.setattr(pipeline.Plan, "digest", lambda self: pytest.fail("compared"))

    assert bench.run().outcome == Written(False)


@pytest.mark.parametrize("form", ["{}", "--file={}"])
@pytest.mark.parametrize("relative", [False, True])
def test_a_plan_that_names_a_file_itself_is_refused(bench, tmp_path, form, relative):
    path = tmp_path / "other.bin"
    path.write_bytes(BODY)
    bench.patch.chdir(tmp_path)
    bench.write = tool("send", form.format("other.bin" if relative else path))

    refused(bench, bench.run(), "did not check", "not checked")

    assert not bench.did("fetch")


@pytest.mark.parametrize("word", [
    "payload", "--file=payload", "-fpayload", "@payload", "--file=@payload", "-f=payload",
    "-xfpayload", "0x0:payload", "payload:0x0", "0x0,payload,raw", "--set=file=payload",
    "--file payload", "'payload'", "payl*", "--file=pay?oad", "-fpayl[o]ad"])
def test_a_file_whose_name_has_no_ending_is_refused_too(bench, tmp_path, word):
    (tmp_path / "payload").write_bytes(BODY)
    bench.patch.chdir(tmp_path)
    bench.write = tool("send", word)

    refused(bench, bench.run(), "did not check", "not checked")

    assert not bench.did("fetch")


@pytest.mark.parametrize("touches", ["computer", "reads board"])
@pytest.mark.parametrize("job", ["flash", "flash-file", "restore", "erase"])
def test_a_job_that_writes_is_not_run_as_one_that_does_not(bench, touches, job):
    bench.write = tool("send", touches=touches)
    bench.files = ()
    jobs = {"flash": Firmware("demo"), "flash-file": own(BODY), "erase": Erase(),
            "restore": kept_backup()}

    refused(bench, bench.run(jobs[job]), "does not say that its tool writes the board")

    assert not bench.did("mark", "start")


def test_a_job_whose_plan_has_no_write_did_not_write(bench):
    bench.write = None

    refused(bench, bench.run(), "does not say that its tool writes the board")


def test_a_stop_asked_before_the_pass_leaves_no_mark(bench):
    changed_at_the_pass(bench, lambda checked: (bench.engine.stop.set(), checked)[1])
    bench.patch.setattr(admission, "_admit", lambda **given: pytest.fail("a pass was made"))

    outcome = refused(bench, bench.run(), why="cancelled")

    assert outcome.reason == f"Cancelled. {NOTHING}" and not bench.did("mark")


def test_a_stop_asked_while_the_board_is_read_fetches_nothing(bench):
    bench.patch.setattr(flash_core, "read_board", lambda port, on_line: (
        bench.engine.stop.set(), BOARD)[1])

    refused(bench, bench.run(), "Cancelled.", "cancelled")

    assert not bench.did("fetch")


def test_a_stop_ends_a_download(bench):
    opened = bench.github.open
    bench.patch.setattr(bench.github, "open", lambda *args, **given: (
        bench.engine.stop.set(), opened(*args, **given))[1])

    refused(bench, bench.run(), "Cancelled.", "cancelled")


def test_only_the_thread_that_holds_the_port_gets_a_pass(bench):
    clear = pipeline._clear

    def elsewhere(*args):
        with ThreadPoolExecutor(1) as pool:
            return pool.submit(clear, *args).result()

    bench.patch.setattr(pipeline, "_clear", elsewhere)

    refused(bench, bench.run(), "does not hold the port", "not held")
    assert not bench.did("mark")


def test_a_pass_is_worth_nothing_once_the_port_was_let_go(bench):
    kept = {}
    perform = pipeline._perform
    bench.patch.setattr(pipeline, "_perform", lambda held, plan, admitted, record, tell: (
        kept.update(args=(held, plan, admitted, record, tell)), toolrun.NotStarted("Kept."))[1])
    bench.run()

    with pytest.raises(admission.NotAdmitted, match="no longer holds"):
        perform(*kept["args"])
    assert not bench.did("write")


def test_a_file_that_changes_after_its_check_is_not_written(bench):
    path = Path(firmware_files.folder(), "mine.bin")
    bench.files = (FileRef("app", Expect("raw"), "mine.bin"),)
    changed_at_the_pass(bench, lambda checked: (path.write_bytes(b"other"), checked)[1])

    refused(bench, bench.run(own(BODY)), "changed after it was checked", "changed")

    assert not bench.did("mark")


def test_the_folder_is_gone_after_a_run_that_raised(bench):
    bench.patch.setattr(pipeline, "_perform", lambda *args: 1 / 0)

    with pytest.raises(ZeroDivisionError):
        bench.run()

    assert not folders_left() and bench.log[-1] == ("let go",)


def not_closed(bench, *places) -> None:
    """Have no folder in *places* closed to other accounts, on Windows and elsewhere."""
    def secure_dir(path):
        open_ = any(Path(path).is_relative_to(place) for place in places)
        if open_:
            os.chmod(path, 0o755)
        return Protection(str(path), applied=not open_, failed=open_)

    bench.patch.setattr(pipeline.win_acl, "secure_dir", secure_dir)


def test_the_apps_own_folder_is_used_where_the_temporary_one_cannot_be_closed(
        bench, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "temp"))
    not_closed(bench, tmp_path / "temp")
    used = []
    bench.does = lambda argv: used.append(Path(argv[-1])) or 0

    assert bench.run().outcome == Written(False)

    assert used[0].is_relative_to(paths.root()) and not folders_left()


def test_with_no_folder_that_can_be_closed_nothing_is_written(bench, tmp_path):
    not_closed(bench, tmp_path, tempfile.gettempdir())

    refused(bench, bench.run(), "no folder that it can close", "no folder")

    assert not bench.did("mark")


def test_an_erase_needs_no_folder(bench, tmp_path):
    not_closed(bench, tmp_path, tempfile.gettempdir())
    bench.write, bench.files = tool("erase"), ()

    assert bench.run(Erase()).outcome == Written(False)


@pytest.mark.parametrize("mode, user, closed", [
    (0o40700, 7, True), (0o40750, 7, False), (0o40700, 8, False)])
def test_a_folder_elsewhere_than_on_windows_is_closed_by_its_mode_and_owner(
        monkeypatch, mode, user, closed):
    monkeypatch.setattr(pipeline, "os", SimpleNamespace(
        name="posix", geteuid=lambda: 7,
        lstat=lambda path: SimpleNamespace(st_mode=mode, st_uid=user)))

    assert pipeline._is_closed(Protection("folder", applied=False, failed=False)) is closed


def test_a_copy_to_a_uf2_drive_has_no_door_yet(bench):
    bench.record = replace(bench.record, name="uf2", port="none", reads_board=frozenset())
    bench.write = CopyToVolume(File("app"))

    result = bench.run(target=OnUf2Volume())

    refused(bench, result, "cannot copy a file to a UF2 drive this way yet", "no way")
    assert result.plan.write == CopyToVolume(File("app"), "Q:\\")
    assert bench.log == [("hold", "uf2 (no port)", "flash", "w1"), ("let go",)]


DRIVE = DriveTarget("no-drive", "Card", 1, "usb", True, "i", "m", "d", False, False, False, (),
                    True)


@pytest.mark.parametrize("job, target, words", [
    (PiImage("demo", "image"), OnDrive(DRIVE), "cannot write a drive this way yet"),
    (Probe(), OnPort(PORT), "cannot start the panel probe this way yet")])
def test_a_drive_and_a_probe_have_no_door_yet(bench, job, target, words):
    refused(bench, bench.run(job, target), words, "no way")

    assert not bench.log


def test_a_firmware_that_is_not_known_holds_nothing(bench):
    refused(bench, bench.run(Firmware("other")), "No firmware here goes by other", "no firmware")

    assert not bench.log


def test_a_release_that_has_to_be_listed_is_refused(bench):
    bench.source = GithubRelease("github_release", "https://api.github.com/repos/a/b/releases",
                                 AssetMatch())

    result = bench.run()

    refused(bench, result, "cannot list the files", "no release")
    assert result.not_asked and not bench.did("fetch") and not bench.github.asked


def test_a_tool_that_finds_its_board_is_held_by_its_name(bench):
    bench.record = replace(bench.record, name="hackrf_spiflash", port="none",
                           reads_board=frozenset())
    bench.write = tool("-w", File("app"))

    assert bench.run(target=FoundByTool()).outcome == Written(False)

    assert bench.log[0][1] == "hackrf_spiflash (no port)"


def test_a_board_that_has_to_be_read_needs_a_port(bench):
    bench.write = tool("send", File("app"))

    refused(bench, bench.run(target=FoundByTool()), "Choose a serial port", "no port")

    assert not bench.did("read board", "fetch")


def test_a_copy_that_was_kept_is_told_with_its_day(bench):
    assert bench.run().kept_copy == ""
    bench.github.files.clear()

    result = bench.run(network=False)

    assert result.outcome == Written(False) and result.kept_copy


def one_through_a_tool_that_finds_its_board(bench, port, first, second):
    """Run a job on *second* while the tool of one on *first* runs, with one engine for both."""
    engine = FlashEngine(arbiter=PortArbiter())
    bench.record = replace(bench.record, name="dfu", port=port, reads_board=frozenset())
    bench.write = tool("-D", File("app"))
    during = []

    def does(argv):
        if not during:
            during.append(None)
            during[0] = second(engine)
        return 0

    bench.does = does
    assert bench.run(target=first, engine=engine).outcome == Written(False)
    assert not engine.close_work() and not engine._arbiter.is_reserved(PORT)
    assert len(bench.did("write")) == 1
    return during[0]


@pytest.mark.parametrize("port", ["none", "freed"])
@pytest.mark.parametrize("first, second", [
    (OnPort(PORT), FoundByTool()), (FoundByTool(), OnPort(PORT)), (OnPort(PORT), OnPort("COM8"))])
def test_two_jobs_through_a_tool_that_finds_its_board_do_not_run_at_once(
        bench, port, first, second):
    result = one_through_a_tool_that_finds_its_board(
        bench, port, first, lambda engine: bench.run(target=second, engine=engine))

    assert isinstance(result.outcome, Refused) and result.outcome.why == "busy"
    assert "Another flash with dfu-util is running" in result.outcome.reason


def test_a_port_that_was_named_to_such_a_tool_is_kept_from_other_work(bench):
    def other(engine):
        with pytest.raises(engine.Busy), engine._port_guard(PORT, "flash", "w2"):
            pytest.fail("the port was given twice")

    one_through_a_tool_that_finds_its_board(bench, "freed", OnPort(PORT), other)


@pytest.mark.parametrize("ending", ["ends", "raises"])
def test_a_named_port_is_kept_while_such_a_tool_was_not_seen_gone(bench, ending):
    engine, gone = FlashEngine(arbiter=PortArbiter()), []
    left_by_a_tool(bench, engine, gone, ending)

    assert engine._arbiter.is_reserved(PORT) and engine.is_port_busy(PORT)
    assert "has not gone yet" in engine.busy_words(PORT, "")
    with pytest.raises(engine.Busy), engine._port_guard(PORT, "flash", "w2"):
        pytest.fail("the port was given while the tool may still write")


def left_by_a_tool(bench, engine, gone, ending="ends") -> None:
    """Run a job on ``PORT`` whose tool finds its board itself, and is there until *gone*."""
    bench.record = replace(bench.record, name="dfu", port="freed", reads_board=frozenset())
    bench.write = tool("-D", File("app"))

    def does(argv):
        tool_process._work.held.append(SimpleNamespace(
            gone=lambda: bool(gone), close=lambda: None))
        return 0

    bench.does = does
    if ending == "ends":
        bench.run(engine=engine)
    else:
        with monkeypatched(pipeline, "_conclude", lambda *args, **given: 1 / 0):
            with pytest.raises(ZeroDivisionError):
                bench.run(engine=engine)
    bench.does = lambda argv: 0


@contextmanager
def monkeypatched(thing, name, value):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(thing, name, value)
        yield


@pytest.mark.parametrize("ask", [
    lambda engine, bench: engine.is_port_busy(PORT),
    lambda engine, bench: engine.active_ports() + engine.held_ports(),
    lambda engine, bench: engine.close_work(),
    lambda engine, bench: engine.cancel(PORT) != "not running" and engine.is_port_busy(PORT),
    lambda engine, bench: engine._port_guard(PORT).__enter__(),
    lambda engine, bench: bench.run(engine=engine).outcome != Written(False),
    lambda engine, bench: bench.run(target=FoundByTool(), engine=engine).outcome != Written(False),
], ids=["is it busy", "the lists", "the close", "a stop", "other work", "the same job",
        "a job with no port"])
def test_whoever_asks_first_finds_the_port_free_once_the_tool_is_gone(bench, ask):
    engine, gone = FlashEngine(arbiter=PortArbiter()), []
    left_by_a_tool(bench, engine, gone)
    gone.append(True)

    assert not ask(engine, bench)

    assert not engine.is_port_busy(PORT) and not engine.close_work()
    assert not engine._arbiter._states


def test_who_asks_for_the_port_between_the_two_releases_finds_it_taken(bench):
    engine, asked = FlashEngine(arbiter=PortArbiter()), []
    bench.record = replace(bench.record, name="dfu", port="freed", reads_board=frozenset())
    bench.write = tool("-D", File("app"))
    guard = engine._port_guard

    @contextmanager
    def asked_after(port, *args):
        with guard(port, *args):
            yield
        if port != PORT:
            asked.append(engine.is_port_busy(PORT))

    engine._port_guard = asked_after

    assert bench.run(engine=engine).outcome == Written(False)

    assert asked == [True]
    assert not engine.close_work() and not engine._arbiter._states


def test_a_stop_by_the_named_port_reaches_the_job(bench):
    engine, answers = FlashEngine(arbiter=PortArbiter()), []
    bench.record = replace(bench.record, name="dfu", port="freed", reads_board=frozenset())
    bench.write = tool("-D", File("app"))
    bench.does = lambda argv: answers.append((
        engine.cancel(PORT, "w1"), engine.cancel(PORT, "w1", meant=True),
        tool_process.stop_asked())) or 0
    bench.run(engine=engine)
    assert answers == [(flash_engine.NOT_MEANT, flash_engine.ASKED, True)]

    changed_at_the_pass(bench, lambda checked: (engine.cancel(PORT, "w1"), checked)[1])
    bench.log.clear()
    refused(bench, bench.run(engine=engine), "Cancelled.", "cancelled")
    assert not engine.close_work() and not engine._arbiter._states


def test_a_stop_asked_while_the_second_hold_is_taken_is_not_lost(bench):
    engine = FlashEngine(arbiter=PortArbiter())
    engine.cancel_all()
    bench.record = replace(bench.record, name="dfu", port="none", reads_board=frozenset())

    refused(bench, bench.run(engine=engine), "Cancelled.", "cancelled")

    engine.let_work_in()
    guard = engine._port_guard

    def stopped_between(port, *args):
        if port != PORT:
            assert engine.cancel(PORT) == flash_engine.ASKED
        return guard(port, *args)

    engine._port_guard = stopped_between
    refused(bench, bench.run(engine=engine), "Cancelled.", "cancelled")


@pytest.mark.parametrize("backend_port", ["handed", "freed", "none"])
@pytest.mark.parametrize("taken", ["the port", "the tool", "both", "a link"])
def test_a_busy_answer_comes_before_any_look_at_the_board(bench, backend_port, taken):
    if (backend_port, taken) == ("handed", "the tool"):
        pytest.skip("a tool that is handed its port is not held by its name")
    engine, asked = FlashEngine(arbiter=PortArbiter()), []
    bench.record = replace(bench.record, name="dfu", port=backend_port, reads_board=frozenset())
    names = {"the port": [PORT], "the tool": ["dfu (no port)"], "both": [PORT, "dfu (no port)"],
             "a link": []}[taken]

    def same_board():
        asked.append(True)
        return False

    with ExitStack() as others:
        for number, name in enumerate(names):
            others.enter_context(engine._port_guard(name, "flash", f"o{number}"))
        if taken == "a link":
            others.callback(engine._arbiter.reserve(PORT).close)
        refused(bench, bench.run(target=OnPort(PORT, same_board), engine=engine), why="busy")

    assert not asked and not engine.close_work()
    refused(bench, bench.run(target=OnPort(PORT, same_board), engine=engine), PORT, "another board")
    assert asked and not engine.close_work() and not engine._arbiter._states


def test_such_a_tool_waits_for_other_work_on_the_port_that_was_named(bench):
    engine = FlashEngine(arbiter=PortArbiter())
    bench.record = replace(bench.record, name="dfu", port="none", reads_board=frozenset())
    bench.write = tool("-D", File("app"))
    with engine._port_guard(PORT, "flash", "w2"):
        refused(bench, bench.run(engine=engine), "Port COM7 is busy with another flash", "busy")
    assert bench.run(engine=engine).outcome == Written(False)


def test_a_fault_in_the_look_at_the_board_is_not_told_as_a_busy_port(bench):
    def same_board():
        raise ValueError("a fault")

    with pytest.raises(ValueError, match="a fault"):
        bench.run(target=OnPort(PORT, same_board), engine=FlashEngine(arbiter=PortArbiter()))


def test_a_path_with_the_sign_of_an_option_in_it_is_a_path(bench, tmp_path):
    (tmp_path / "a=b").write_bytes(BODY)
    bench.write = tool("send", str(tmp_path / "a=b"))

    refused(bench, bench.run(), "did not check", "not checked")


@pytest.mark.parametrize("word", [
    "--file=a=b", "a=b", "-fa=b", "@a=b", "--file=a=b,raw", "0x0:a=b"])
def test_a_file_with_the_sign_of_an_option_in_its_name_is_refused(bench, tmp_path, word):
    (tmp_path / "a=b").write_bytes(BODY)
    bench.patch.chdir(tmp_path)
    bench.write = tool("send", word)

    refused(bench, bench.run(), "did not check", "not checked")


@pytest.mark.parametrize("word", [
    "--files=images", "-fimages", "./images", "images/", "0x0:images"])
def test_a_folder_of_unchecked_files_is_refused(bench, tmp_path, word):
    (tmp_path / "images").mkdir()
    bench.patch.chdir(tmp_path)
    bench.write = tool("send", word)

    refused(bench, bench.run(), "did not check", "not checked")


def test_a_file_before_the_path_of_a_checked_one_is_refused(bench, tmp_path):
    (tmp_path / "payload").write_bytes(BODY)
    bench.patch.chdir(tmp_path)
    bench.write = tool("send", File("app", "payload,"))

    refused(bench, bench.run(), "did not check", "not checked")


def test_a_program_that_is_not_the_one_found_is_refused(bench):
    bench.write = RunTool(Program(("demo-tool", "payload")), WRITE, "writes board")

    refused(bench, bench.run(), "did not check", "not checked")


def test_the_reads_are_looked_at_for_a_file_too(bench, tmp_path):
    (tmp_path / "payload").write_bytes(BODY)
    bench.patch.chdir(tmp_path)
    bench.reads = (tool("table", "--like=payload", touches="reads board"),)

    refused(bench, bench.run(), "did not check", "not checked")

    assert not bench.did("start")


def test_an_option_and_a_command_are_not_taken_for_a_file_or_a_folder(bench, tmp_path):
    (tmp_path / "verify").write_bytes(b"")
    (tmp_path / "send").mkdir()
    bench.patch.chdir(tmp_path)
    bench.write = tool("--verify", *WRITE)

    assert bench.run().outcome == Written(False)


def test_a_tool_that_is_handed_no_port_is_no_way_to_read_a_board(bench):
    bench.record = replace(bench.record, port="freed")

    refused(bench, bench.run(), "Choose a serial port", "no port")

    assert not bench.did("read board")


def test_what_a_tool_left_on_the_port_stops_the_write(bench):
    bench.engine.left = "A tool has not gone yet."

    refused(bench, bench.run(), "A tool has not gone yet.", "port held")

    assert not bench.did("mark")


@pytest.mark.parametrize("at", ["hold", "read", "write"])
def test_another_board_on_the_port_is_told_in_words(bench, at):
    def changed(*args, **given):
        raise tool_process.PortChanged

    if at == "hold":
        bench.engine._port_guard = changed
    elif at == "read":
        bench.patch.setattr(flash_core, "read_board", changed)
    else:
        bench.engine._writing = changed

    refused(bench, bench.run(), "The board on COM7 changed", "another board")


@pytest.mark.parametrize("error", [
    admission.NotAdmitted(admission.Check.USED, "Its pass was used."),
    tool_process.StaleMark("Its mark was spent.")])
def test_a_door_that_refuses_is_told_in_its_words(bench, error):
    def refuse(*args, **given):
        raise error

    bench.patch.setattr(toolrun, "run_write", refuse)

    assert refused(bench, bench.run()).reason == f"{NOTHING} {error}"


def test_another_error_is_a_fault_and_is_raised(bench):
    bench.patch.setattr(images, "check", lambda *args, **given: {}["fault"])

    with pytest.raises(KeyError):
        bench.run()


def test_a_folder_of_files_holds_the_checked_ones_and_no_other(bench):
    other = b"a second file"
    bench.source = replace(bench.source, assets=bench.source.assets)
    bench.github.files[f"{FROM}/table.bin"] = other
    bench.files = (FileRef("app", Expect("raw"), "app.bin", URL),
                   FileRef("table", Expect("raw"), "table.bin", f"{FROM}/table.bin"))
    bench.write = tool("send", Folder(("app", "table")), File("app", "--main="))
    seen = {}
    bench.does = lambda argv: seen.update(
        folder=sorted(os.listdir(argv[2])), main=argv[3].partition("=")) or 0

    assert bench.run().outcome == Written(False)

    assert seen["folder"] == ["app.bin", "table.bin"]
    assert seen["main"][0] == "--main" and os.path.basename(seen["main"][2]) == "app.bin"


def test_a_file_the_app_would_have_to_make_is_refused(bench):
    bench.files = (FileRef("boot data", Expect("boot data"), "which-slot-emptied"),)

    refused(bench, bench.run(), "cannot make the boot data file", "no file")


def test_a_file_of_a_persons_own_runs_whole(bench):
    bench.files = (FileRef("app", Expect("raw"), "mine.bin"),)
    bodies = []
    bench.does = lambda argv: bodies.append(Path(argv[-1]).read_bytes()) or 0

    result = bench.run(own(BODY))

    assert (result.job, result.outcome) == ("flash-file", Written(False))
    assert bodies == [BODY] and not bench.did("fetch")


def test_a_file_that_is_not_there_is_named(bench):
    refused(bench, bench.run(OwnFile("gone.bin", sha(b""))), "no firmware file called gone.bin")
    refused(bench, bench.run(Restore("gone.bin", sha(b""))), "no backup called gone.bin")


def kept_backup(*, record=True, body=BODY) -> Restore:
    path = Path(backup.folder(), "kept.bin")
    path.write_bytes(body)
    if record:
        backup.write_meta(str(path), chip="esp32s3", port=PORT, flash_size="0x1",
                          size_detected=True)
    return Restore("kept.bin", sha(body))


def test_a_backup_is_written_back_only_by_its_record(bench):
    bench.files = (FileRef("app", Expect("raw"), "kept.bin"),)

    assert bench.run(kept_backup()).outcome == Written(False)
    bench.log.clear()
    Path(backup.folder(), "kept.bin").write_bytes(b"changed")
    refused(bench, bench.run(Restore("kept.bin", sha(b"changed"))), "no longer matches")
    Path(backup.folder(), "kept.bin.meta").unlink()
    refused(bench, bench.run(kept_backup(record=False)), "has no record of the chip")


READ_ALL = tool("read", File("backup"), touches="reads board")
READ_4_MB = tool("read", File(esptool._FIRST_4_MB), touches="reads board")


def reads(size):
    def does(argv):
        if argv[1] == "read":
            Path(argv[-1]).write_bytes(b"\xff" * size)
        return 0

    return does


@pytest.mark.parametrize("size, step, detected", [(8, READ_ALL, True), (None, READ_4_MB, False)])
def test_a_backup_is_kept_under_its_name(bench, size, step, detected):
    bench.board, bench.reads, bench.write = flash_core.Board("esp32s3", size), (step,), None
    bench.files, bench.does = (), reads((size or 4) * MIB)

    result = bench.run(Backup("before a trip"))

    assert result.outcome == Written(False, "" if detected else pipeline._CUT_SHORT)
    (kept,) = backup.known()
    assert (kept["name"], kept["size"], kept["label"]) == (
        result.made, (size or 4) * MIB, "before a trip")
    assert (kept["sha256"], kept["size_detected"]) == (result.sha256, detected)
    assert result.size_detected is detected and not bench.did("mark", "write")


@pytest.mark.parametrize("code, got, words", [(2, 8 * MIB, "Backup failed."),
                                             (0, 5, "came out 5 bytes long")])
def test_a_backup_that_failed_is_not_kept(bench, code, got, words):
    bench.reads, bench.write, bench.files = (READ_ALL,), None, ()
    bench.does = lambda argv: reads(got)(argv) or code

    result = bench.run(Backup())

    assert isinstance(result.outcome, Failed) and words in result.outcome.message
    assert not backup.known() and not result.made


def test_a_backup_first_is_named_and_then_the_flash_runs(bench):
    bench.reads, bench.does = (READ_ALL,), reads(8 * MIB)

    result = bench.run(Firmware("demo", pre_backup=True))

    assert result.outcome == Written(False)
    assert result.backup_name == backup.known()[0]["name"]
    assert [entry[0] for entry in bench.log] == [
        "hold", "read board", "fetch", "start", "mark", "write", "let go"]


def test_a_backup_first_that_failed_leaves_the_board_as_it_was(bench):
    bench.reads, bench.does = (READ_ALL,), lambda argv: 2

    refused(bench, bench.run(Firmware("demo", pre_backup=True)), "Pre-flash backup did not pass")

    assert not bench.did("mark") and not backup.known()


def test_a_write_that_the_plan_refuses_ends_so_after_its_backup(bench):
    no_size = Refused("The size could not be read. Nothing was written.", "no flash size")
    bench.board = flash_core.Board("esp32s3", None)
    bench.reads, bench.write, bench.files = (READ_4_MB,), no_size, ()
    bench.does = reads(4 * MIB)

    result = bench.run(Firmware("demo", pre_backup=True))

    assert refused(bench, result) == no_size
    assert result.backup_name == backup.known()[0]["name"]


READ_TABLE = tool("table", File(esptool._BOARDS_TABLE), touches="reads board")


def test_the_boards_own_table_fills_the_place_of_the_app(bench):
    table = binary_partition_table(8 * MIB)
    place = firmware_file.app_place(table, 8 * MIB)

    def write(asked):
        known = asked.board and asked.board.place
        at = hex(known.offset) if known else FromBoard("app place")
        return tool("send", at, File("app"))

    bench.write, bench.reads = write, (READ_TABLE,)
    bench.does = lambda argv: (
        Path(argv[-1]).write_bytes(table) and 0 if argv[1] == "table" else 0)

    first = bench.run()
    assert first.outcome == Written(False)
    assert bench.did("write")[0][3] == hex(place.offset)

    bench.log.clear()
    bench.reads = ()
    refused(bench, bench.run(), "has not told the app place", "not read")
    assert not bench.did("mark")


@pytest.mark.parametrize("change", ["another file", "a path"])
def test_a_plan_made_again_from_the_table_keeps_the_checked_files(bench, tmp_path, change):
    table = binary_partition_table(8 * MIB)
    path = tmp_path / "other.bin"
    path.write_bytes(BODY)

    def write(asked):
        if not asked.board.place:
            return tool(*WRITE)
        if change == "a path":
            return tool("send", str(path), File("app"))
        bench.files = (FileRef("app", Expect("raw"), "other.bin", URL),)
        return tool(*WRITE)

    bench.files = (FileRef("app", Expect("raw"), "app.bin", URL),)
    bench.write, bench.reads = write, (READ_TABLE,)
    bench.does = lambda argv: (
        Path(argv[-1]).write_bytes(table) and 0 if argv[1] == "table" else 0)
    plan = bench.plan

    def planned(asked):
        made = plan(asked)
        return replace(made, files=bench.files)

    bench.plan = planned

    refused(bench, bench.run(), "not what was reviewed", "another plan")

    assert not bench.did("mark")


@pytest.mark.parametrize("change", [
    lambda plan: replace(plan, write=replace(
        plan.write, argv=(*plan.write.argv, "--erase-all"))),
    lambda plan: replace(plan, write=replace(plan.write, argv=tuple(
        "0x1" if word == hex(APP_AT) else word for word in plan.write.argv))),
    lambda plan: replace(plan, write=replace(plan.write, touches="computer")),
    lambda plan: replace(plan, write=replace(plan.write, program=Program(("other-tool",)))),
    lambda plan: replace(plan, reads=()),
    lambda plan: replace(plan, files=()),
    lambda plan: replace(plan, mode="full"),
], ids=["an option", "another place", "what it touches", "the program", "the reads", "no file",
        "the mode"])
def test_only_the_places_of_the_table_change_a_plan_that_is_made_again(bench, change):
    table = binary_partition_table(8 * MIB)
    first = []
    make = pipeline.resolve

    def resolve(request, known):
        plan = make(request, known)
        first.append(plan)
        return plan if len(first) == 1 else change(plan)

    bench.patch.setattr(pipeline, "resolve", resolve)
    bench.write = lambda asked: tool(
        "send", hex(asked.board.place.offset) if asked.board and asked.board.place
        else FromBoard("app place"), File("app"))
    bench.reads = (READ_TABLE,)
    bench.does = lambda argv: (
        Path(argv[-1]).write_bytes(table) and 0 if argv[1] == "table" else 0)

    refused(bench, bench.run(), "not what was reviewed", "another plan")

    assert len(first) == 2 and not bench.did("mark")


ONE_APP = tuple(
    replace(each, subtype=0) if each.name == "ota_0" else each
    for each in partitions_for(8 * MIB) if each.name not in ("otadata", "ota_1"))


@pytest.mark.parametrize("slots", [True, False], ids=["with slots", "with one app"])
def test_a_table_with_one_app_takes_the_slot_data_out_of_the_write(bench, slots):
    table = binary_partition_table(8 * MIB, entries=None if slots else ONE_APP)
    emptied = FileRef("boot data", Expect("raw"), "slots.bin", f"{FROM}/slots.bin")
    bench.github.files[emptied.url] = b"\xff" * 16
    app = FileRef("app", Expect("raw"), "app.bin", URL)

    def plan(asked):
        place = asked.board.place
        placed = [("slot data place", emptied), ("app place", app)]
        if place:
            at = {"slot data place": place.which_slot, "app place": place.offset}
            words = [(hex(at[what]), file) for what, file in placed if at[what] is not None]
        else:
            words = [(FromBoard(what), file) for what, file in placed]
        return Planned(tuple(file for _at, file in words), tool("send", *(
            word for at, file in words for word in (at, File(file.role)))), (READ_TABLE,))

    bench.plan = plan
    bench.does = lambda argv: (
        Path(argv[-1]).write_bytes(table) and 0 if argv[1] == "table" else 0)

    assert bench.run().outcome == Written(False)

    (sent,) = bench.did("write")
    places = [word for word in sent if word.startswith("0x")]
    assert places == ([hex(SLOTS_AT)] if slots else []) + [hex(APP_AT)]


SLOTS, APP = FromBoard("slot data place"), FromBoard("app place")
SLOT_DATA = File("boot data")


def with_one_app(bench, argv, left) -> None:
    """Have a plan send *argv*, and *left* once the table of a board with one app was read."""
    table = binary_partition_table(8 * MIB, entries=ONE_APP)
    app = FileRef("app", Expect("raw"), "app.bin", URL)
    emptied = FileRef("boot data", Expect("raw"), "slots.bin", f"{FROM}/slots.bin")
    bench.github.files[emptied.url] = b"\xff" * 16

    def plan(asked):
        words = left if asked.board.place else argv
        used = {role for word in words for role in (
            word.roles if isinstance(word, Folder) else [getattr(word, "role", "")])}
        return Planned(tuple(ref for ref in (emptied, app) if ref.role in used), tool("send", *(
            hex(APP_AT) if word == APP and asked.board.place else word for word in words)),
            (READ_TABLE,))

    bench.plan = plan
    bench.does = lambda argv: (
        Path(argv[-1]).write_bytes(table) and 0 if argv[1] == "table" else 0)


def test_the_slot_file_stays_where_another_word_uses_it(bench):
    with_one_app(bench, (SLOTS, SLOT_DATA, APP, File("app"), SLOT_DATA),
                 (APP, File("app"), SLOT_DATA))

    assert bench.run().outcome == Written(False)


@pytest.mark.parametrize("argv, left", [
    ((SLOTS, "--verify", APP, File("app")), (APP, File("app"))),
    ((SLOTS, "--verify", APP, File("app")), ("--verify", APP, File("app"))),
    ((SLOTS, SLOT_DATA, "--verify", APP, File("app")), (APP, File("app"))),
    (("--verify", SLOTS, SLOT_DATA, APP, File("app")), (APP, File("app"))),
    ((SLOTS, SLOT_DATA, APP, File("app"), "--verify"), (APP, File("app"))),
    ((APP, File("app"), SLOTS), (APP, File("app"))),
    ((SLOTS, File("app"), APP, SLOT_DATA), (APP, SLOT_DATA)),
    ((SLOTS, File("boot data", "--verify="), APP, File("app")), (APP, File("app"))),
    ((SLOTS, Folder(("boot data",)), APP, File("app")), (APP, File("app"))),
    ((SLOTS, SLOT_DATA, APP, File("app"), SLOT_DATA), (APP, File("app"))),
    ((SLOTS, SLOT_DATA, APP, File("app")), (File("app"),)),
], ids=["in the place of its file", "alone, with no file", "after its file", "before it",
        "at the end", "with nothing after it", "the app", "an option with its file", "a folder",
        "its file elsewhere", "the app's place"])
def test_a_table_with_one_app_takes_nothing_else_out_of_the_write(bench, argv, left):
    with_one_app(bench, argv, left)

    refused(bench, bench.run(), "not what was reviewed", "another plan")

    assert not bench.did("mark")


def test_a_read_that_failed_stops_the_write(bench):
    bench.reads, bench.does = (READ_TABLE,), lambda argv: 2 if argv[1] == "table" else 0

    refused(bench, bench.run(), "The tool failed at a step before the write.")


def test_a_version_the_tool_prints_picks_the_table(bench):
    asked = []
    conclude = pipeline._conclude
    bench.patch.setattr(pipeline, "_conclude", lambda *args, **given: (
        asked.append(given["stages"]), conclude(*args, **given))[1])
    tables = {"1.2": {"send": Stages(writing=("Block",))}}
    bench.record = replace(
        bench.record, stages=tables,
        version=FromTool({"demo-tool": (("--version",), ("version",))}, r"demo ([0-9.]+)"))
    told = {"--version": "demo 1.2"}
    run_tool = toolrun.run_tool

    def answers(command, on_line, **given):
        end = run_tool(command, on_line, **given)
        return replace(end, said=(told.get(command[1], ""),))

    bench.patch.setattr(toolrun, "run_tool", answers)
    bench.run()
    assert bench.did("start") == [("start", "demo-tool", "--version")]
    told.clear()
    bench.run()

    assert asked == [tables["1.2"], None]


PRINTS = FromTool({"demo-tool": (("--version",),)}, r"demo ([0-9.]+)")


@pytest.mark.parametrize("write, words", [
    (tool("send", touches="computer"), "does not say that its tool writes the board"),
    (tool("send", FromBoard("app place")), "has not told the app place"),
    (tool("send", File("other")), "has not checked the other file"),
], ids=["no write", "a value that is not read", "a file that is not checked"])
def test_no_tool_is_started_for_a_write_that_is_refused(bench, write, words):
    bench.record = replace(bench.record, version=PRINTS)
    bench.write = write

    refused(bench, bench.run(), words)

    assert not bench.did("start", "mark")


def test_a_plan_that_does_not_write_the_board_is_refused_before_its_reads(bench):
    bench.reads, bench.write = (READ_TABLE,), tool("send", touches="computer")

    refused(bench, bench.run(), "does not say that its tool writes the board", "not a write")

    assert not bench.did("fetch", "start")


@pytest.mark.parametrize("job", [Firmware("demo"), Backup(), Erase()], ids=["flash", "backup",
                                                                         "erase"])
def test_a_tool_whose_end_nobody_can_judge_is_not_started(bench, job):
    bench.record = replace(bench.record, ended=None)
    if isinstance(job, Backup):
        bench.reads, bench.write, bench.files = (READ_ALL,), None, ()

    refused(bench, bench.run(job), "cannot tell from how demo-tool ends", "no verdict")

    assert not bench.did("fetch", "start", "mark")


def test_the_bundled_esptool_is_refused_until_its_end_can_be_judged(bench):
    bench.record = replace(esptool.BACKEND, reads_board=frozenset({"chip"}),
                           find=lambda options: PROGRAM)

    result = bench.run()

    if esptool.BACKEND.ended is None:
        refused(bench, result, "cannot tell from how esptool bundled ends", "no verdict")
    else:
        assert result.outcome == Written(False)


def test_a_job_is_held_and_marked_by_the_engine_itself(bench):
    engine = FlashEngine(arbiter=PortArbiter())
    during = []

    def does(argv):
        during.append((engine.close_work()[0], bench.run(engine=engine).outcome))
        return 0

    bench.does = does

    assert bench.run(engine=engine).outcome == Written(False)

    work, second = during[0]
    assert (work["port"], work["kind"], work["id"], work["writing"]) == (PORT, "flash", "w1", True)
    assert isinstance(second, Refused) and second.why == "busy"
    assert not engine.close_work()


def test_a_held_port_is_made_by_the_hold_alone():
    with pytest.raises(TypeError):
        pipeline.Held()
