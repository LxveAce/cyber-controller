import os
import shlex
import subprocess
import sys
import threading
from types import SimpleNamespace

import psutil
import pytest

from src.core import tool_process
from src.core.recon.nmap_command import parse_command

OPEN = b'<nmaprun scanner="nmap" version="7.95"><taskprogress task="Scan" percent="50"/>'
HOST = b'<host><address addr="192.0.2.1" addrtype="ipv4"/></host>'
FINISH = b'<runstats><finished exit="success"/></runstats></nmaprun>'


def pipe_output(text, *, written=None):
    read_fd, write_fd = os.pipe()

    def write():
        data = text.encode("utf-8")
        try:
            while data:
                data = data[os.write(write_fd, data):]
        except OSError:
            pass
        finally:
            os.close(write_fd)
            if written is not None:
                written.set()

    threading.Thread(target=write, daemon=True).start()
    return os.fdopen(read_fd, "r", encoding="utf-8", errors="replace")


class FakeProcess:
    def __init__(self, xml_path, *, code=0, hang=False, stubborn=False):
        self.xml_path = xml_path
        self.output_written = threading.Event()
        self.stdout = pipe_output("first line\nlast error line\n", written=self.output_written)
        self.code = code
        self.hang = hang
        self.stubborn = stubborn
        self.polls = 0
        self.terminated = False
        self.killed = False
        self.returncode = None
        xml_path.write_bytes(OPEN)

    def poll(self):
        self.polls += 1
        if self.polls == 2:
            with self.xml_path.open("ab") as stream:
                stream.write(HOST)
        if (self.polls >= 4 and not self.hang and self.returncode is None
                and self.output_written.is_set()):
            with self.xml_path.open("ab") as stream:
                stream.write(FINISH)
            self.returncode = self.code
        return self.returncode

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout):
        assert 0 < timeout <= 3
        if self.stubborn and not self.killed:
            raise subprocess.TimeoutExpired("fake nmap", timeout)
        self.returncode = -9 if self.killed else -15 if self.terminated else self.code
        return self.returncode


class FakeTree:
    def __init__(self, process):
        self.process = process
        self.output = process.stdout.fileno()
        os.set_blocking(self.output, False)
        self.ended = False

    def gone(self):
        return self.process.poll() is not None

    def end(self):
        self.ended = True
        if not self.gone():
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        return self.gone()

    def close(self):
        self.process.stdout.close()


def run_fake(tmp_path, *, code=0, cancel=False, stubborn=False, callback_error=False):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    folder = tmp_path / "20261111-010203-abcd"
    folder.mkdir()
    output, hosts, progress, calls = [], [], [], []
    process = FakeProcess(folder / "nmap.xml", code=code, hang=cancel, stubborn=stubborn)

    def spawn(argv, env, *, split):
        calls.append((argv, env, split))
        return FakeTree(process)

    def host_ready(host):
        if callback_error:
            raise RuntimeError("callback failed")
        assert process.returncode is None
        hosts.append(host)

    ticks = iter(range(1000))
    scan = run_scan(
        parse_command('-sV "host.example.net"'), NmapInfo("fake nmap.exe", "7.95"), folder,
        on_output=output.append, on_host=host_ready, on_progress=progress.append,
        should_cancel=lambda: cancel and bool(hosts), start_tree=spawn,
        clock=lambda: next(ticks),
    )
    return scan, process, output, hosts, progress, calls


def test_streaming_process_contract(tmp_path):
    scan, process, output, hosts, progress, calls = run_fake(tmp_path)
    assert output == ["first line\n", "last error line\n"]
    assert len(hosts) == 1 and hosts == scan.hosts
    assert [item.percent for item in progress] == [50]
    assert scan.state == "done" and scan.engine == "nmap" and scan.scanner == "nmap 7.95"
    assert scan.id == "20261111-010203-abcd" and "host.example.net" in scan.command
    argv, env, split = calls[0]
    assert isinstance(argv, list) and argv[0] == "fake nmap.exe"
    assert env is None and split is False
    assert sorted(path.name for path in process.xml_path.parent.iterdir()) == ["nmap.xml"]


@pytest.mark.parametrize("stubborn", [False, True])
def test_cancel_is_bounded_and_keeps_hosts(tmp_path, stubborn):
    scan, process, _, hosts, _, _ = run_fake(tmp_path, cancel=True, stubborn=stubborn)
    assert scan.state == "cancelled" and len(hosts) == 1
    assert process.terminated and process.killed == stubborn


def test_nonzero_exit_keeps_hosts_and_last_error(tmp_path):
    scan, _, _, hosts, _, _ = run_fake(tmp_path, code=2)
    assert scan.state == "failed" and len(hosts) == 1
    assert scan.message == "last error line"


def test_callback_exception_stops_child(tmp_path):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    process = FakeProcess(tmp_path / "nmap.xml", hang=True)

    def bad_output(line):
        raise RuntimeError("callback failed")

    with pytest.raises(RuntimeError, match="callback failed"):
        run_scan(parse_command(""), NmapInfo("fake", "1"), tmp_path,
                 on_output=bad_output, on_host=lambda host: None,
                 on_progress=lambda progress: None, should_cancel=lambda: False,
                 start_tree=lambda *args, **kwargs: FakeTree(process))
    assert process.terminated


def test_missing_xml_and_success_is_failed(tmp_path):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    process = SimpleNamespace(stdout=pipe_output(""), poll=lambda: 0)
    scan = run_scan(parse_command(""), NmapInfo("fake", "1"), tmp_path,
                    on_output=lambda line: None, on_host=lambda host: None,
                    on_progress=lambda progress: None, should_cancel=lambda: False,
                    start_tree=lambda *args, **kwargs: FakeTree(process))
    assert scan.state == "failed" and "XML" in scan.message


@pytest.mark.parametrize("source", ["configured", "path", "programfiles"])
def test_find_nmap_checks_version_once(tmp_path, monkeypatch, source):
    from src.core import tool_process
    from src.core.recon import nmap_runner

    executable = tmp_path / "Nmap" / "nmap.exe"
    executable.parent.mkdir()
    executable.touch()
    calls = []

    def fake_version(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(code=0, stdout="Nmap version 7.95 ( https://nmap.org )\n",
                               stderr="", seen_gone=True)

    monkeypatch.setattr(tool_process, "capture", fake_version)
    result = nmap_runner.find_nmap(
        str(executable) if source == "configured" else None,
        which=lambda name: str(executable) if source == "path" else None,
        environ={"ProgramFiles": str(tmp_path)} if source == "programfiles" else {},
    )
    assert result == nmap_runner.NmapInfo(str(executable), "7.95")
    assert len(calls) == 1 and calls[0][0] == [str(executable), "--version"]
    assert calls[0][1]["whole"] == 3


@pytest.mark.parametrize("failure", ["missing", "timeout", "bad-output"])
def test_find_nmap_unavailable_returns_none(tmp_path, monkeypatch, failure):
    from src.core import tool_process
    from src.core.recon import nmap_runner

    executable = tmp_path / "nmap.exe"
    if failure != "missing":
        executable.touch()

    def fake_version(*args, **kwargs):
        if failure == "missing":
            pytest.fail("A missing binary must not be executed")
        if failure == "timeout":
            return SimpleNamespace(code=tool_process.TIMED_OUT, stdout="",
                                   stderr="", seen_gone=True)
        return SimpleNamespace(code=0, stdout="unrelated program", stderr="", seen_gone=True)

    monkeypatch.setattr(tool_process, "capture", fake_version)
    assert nmap_runner.find_nmap(str(executable), which=lambda name: None, environ={}) is None


@pytest.mark.parametrize("failure", ["admission", "nonprogram"])
def test_find_nmap_refuses_existing_file_that_cannot_start(tmp_path, monkeypatch, failure):
    from src.core.recon import nmap_runner

    path = tmp_path / ("probe.exe" if failure == "admission" else "ordinary.txt")
    path.write_text("not a program", encoding="utf-8")
    if failure == "admission":
        def refused(*args, **kwargs):
            raise OSError("the tree was not admitted")
        monkeypatch.setattr(tool_process, "_Tree", refused)

    result = tool_process.capture([str(path), "--version"], whole=3)
    assert result.code is tool_process.NOT_STARTED and result.seen_gone
    assert nmap_runner.find_nmap(str(path), which=lambda name: None, environ={}) is None


@pytest.mark.parametrize("code,gone", [
    (0, False), (1, True), (tool_process.NOT_STARTED, True),
    (tool_process.OUTPUT_HELD, True),
])
def test_find_nmap_refuses_unfinished_tree_even_with_version(tmp_path, monkeypatch, code, gone):
    from src.core import tool_process
    from src.core.recon import nmap_runner

    executable = tmp_path / "nmap.exe"
    executable.touch()
    monkeypatch.setattr(
        tool_process, "capture",
        lambda *args, **kwargs: SimpleNamespace(
            code=code, stdout="Nmap version 7.95\n", stderr="", seen_gone=gone),
    )
    assert nmap_runner.find_nmap(str(executable), which=lambda name: None, environ={}) is None


def test_find_nmap_refuses_child_holding_output(tmp_path, monkeypatch):
    from src.core.recon import nmap_runner

    executable = tmp_path / "nmap.exe"
    executable.touch()
    child = []
    script = ("import subprocess, sys\n"
              "child = subprocess.Popen([sys.executable, '-c', "
              "'import time; time.sleep(600)'], stdout=sys.stdout)\n"
              "print('Nmap version 7.95', flush=True)\n"
              "print(child.pid, flush=True)\n")
    capture = tool_process.capture

    def probe(argv, *, whole):
        def read(line, is_error):
            if not is_error and line.strip().isdigit():
                child.append(int(line.strip()))
                monkeypatch.setattr(tool_process, "LEFT_OPEN", 0)
        return capture([sys.executable, "-c", script], whole=whole, on_line=read)

    monkeypatch.setattr(tool_process, "capture", probe)
    assert nmap_runner.find_nmap(str(executable), which=lambda name: None, environ={}) is None
    assert len(child) == 1
    try:
        process = psutil.Process(child[0])
        process.wait(timeout=10)
        assert not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        pass


@pytest.mark.parametrize("source", ["output", "xml"])
def test_cancel_precedes_backlog_drain_and_keeps_final_results(tmp_path, source):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    host = b'<host><hostscript><script output="' + b'x' * 200 + b'"/></hostscript></host>'
    host_count = 1000 if source == "xml" else 1
    (tmp_path / "nmap.xml").write_bytes(OPEN + host * host_count + FINISH)
    expected_lines = [f"line {index}\n" for index in range(1000)] if source == "output" else []
    output, hosts = [], []

    class BusyProcess:
        stdout = pipe_output("".join(expected_lines))
        returncode = None
        drained_at_stop = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.drained_at_stop = len(output) if source == "output" else len(hosts)
            self.returncode = -15

        def wait(self, timeout):
            return self.returncode

    process = BusyProcess()
    scan = run_scan(parse_command(""), NmapInfo("fake", "1"), tmp_path,
                    on_output=output.append, on_host=hosts.append,
                    on_progress=lambda progress: None,
                    should_cancel=lambda: bool(output if source == "output" else hosts),
                    start_tree=lambda *args, **kwargs: FakeTree(process))
    assert 0 < process.drained_at_stop < 1000
    assert scan.state == "cancelled"
    assert output == expected_lines
    assert len(hosts) == len(scan.hosts) == host_count


@pytest.mark.parametrize("already_exited", [True, False])
def test_exited_process_does_not_wait_for_inherited_stdout_writer(tmp_path, already_exited):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    read_fd, inherited_writer = os.pipe()
    stdout = os.fdopen(read_fd, "r", encoding="utf-8")
    os.write(inherited_writer, b"available line\nfragment")
    (tmp_path / "nmap.xml").write_bytes(OPEN + HOST + FINISH)
    class Process:
        returncode = 0 if already_exited else None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = -15

        def wait(self, timeout):
            return self.returncode

    process = Process()
    process.stdout = stdout
    output, scans, errors = [], [], []
    done = threading.Event()
    ticks = iter(range(1000))

    def run():
        try:
            scans.append(run_scan(
                parse_command(""), NmapInfo("fake", "1"), tmp_path,
                on_output=output.append, on_host=lambda host: None,
                on_progress=lambda progress: None,
                should_cancel=lambda: not already_exited and bool(output),
                start_tree=lambda *args, **kwargs: FakeTree(process),
                clock=lambda: next(ticks) / 4,
            ))
        except BaseException as error:
            errors.append(error)
        finally:
            done.set()

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    try:
        assert done.wait(30), "Scan waited for an inherited stdout writer to close"
        assert not errors
        assert scans[0].state == ("failed" if already_exited else "cancelled")
        assert len(scans[0].hosts) == 1
        assert output == ["available line\n", "fragment"]
        if already_exited:
            assert "output" in scans[0].message.lower()
        assert stdout.closed
    finally:
        os.close(inherited_writer)
        worker.join(2)


def test_parent_exit_waits_for_xml_writing_child(tmp_path):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    xml_path = tmp_path / "nmap.xml"
    xml_path.write_bytes(OPEN)
    process = SimpleNamespace(stdout=pipe_output(""), poll=lambda: 0, returncode=0)

    class XmlChild(FakeTree):
        def __init__(self):
            super().__init__(process)
            self.wrote = False

        def gone(self):
            if not self.wrote:
                with xml_path.open("ab") as stream:
                    stream.write(HOST + FINISH)
                self.wrote = True
                return False
            return True

    tree = XmlChild()
    hosts = []
    scan = run_scan(parse_command(""), NmapInfo("fake", "1"), tmp_path,
                    on_output=lambda line: None, on_host=hosts.append,
                    on_progress=lambda value: None, should_cancel=lambda: False,
                    start_tree=lambda *args, **kwargs: tree)
    assert scan.state == "done" and len(hosts) == len(scan.hosts) == 1
    assert tree.wrote and not tree.ended


def test_cancel_after_parent_exit_ends_child_and_keeps_xml_host(tmp_path):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    (tmp_path / "nmap.xml").write_bytes(OPEN + HOST + FINISH)
    process = SimpleNamespace(stdout=pipe_output(""), poll=lambda: 0, returncode=0)

    class HeldChild(FakeTree):
        def gone(self):
            return self.ended

        def end(self):
            self.ended = True
            return True

    tree = HeldChild(process)
    hosts = []
    cancel_checks = []

    def should_cancel():
        if hosts:
            cancel_checks.append(True)
            assert len(cancel_checks) < 10, "a child outlived its cancelled parent"
        return bool(hosts)

    scan = run_scan(parse_command(""), NmapInfo("fake", "1"), tmp_path,
                    on_output=lambda line: None, on_host=hosts.append,
                    on_progress=lambda value: None, should_cancel=should_cancel,
                    start_tree=lambda *args, **kwargs: tree)
    assert scan.state == "cancelled" and len(scan.hosts) == 1
    assert tree.ended


def test_cancelled_scan_with_unseen_child_cannot_report_clean_end(tmp_path):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    (tmp_path / "nmap.xml").write_bytes(OPEN + HOST + FINISH)
    process = SimpleNamespace(stdout=pipe_output(""), poll=lambda: 0, returncode=0)

    class UnseenChild(FakeTree):
        def gone(self):
            return False

        def end(self):
            self.ended = True
            return False

    tree = UnseenChild(process)
    hosts = []
    scan = run_scan(parse_command(""), NmapInfo("fake", "1"), tmp_path,
                    on_output=lambda line: None, on_host=hosts.append,
                    on_progress=lambda value: None, should_cancel=lambda: bool(hosts),
                    start_tree=lambda *args, **kwargs: tree)
    assert scan.state == "failed" and "could not see the tool end" in scan.message
    assert tree.ended and len(scan.hosts) == 1


def test_tree_admission_failure_refuses_scan(tmp_path):
    from src.core.recon import nmap_runner

    def refused(*args, **kwargs):
        raise OSError("tree could not be held")

    scan = nmap_runner.run_scan(
        parse_command(""), nmap_runner.NmapInfo("fake", "1"), tmp_path,
        on_output=lambda line: None, on_host=lambda host: None,
        on_progress=lambda progress: None, should_cancel=lambda: False,
        start_tree=refused,
    )
    assert scan.state == "failed" and "could not be started" in scan.message


def test_cancel_before_scan_start_constructs_no_tree(tmp_path):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    started = []

    def start(*args, **kwargs):
        started.append(args)
        process = SimpleNamespace(stdout=pipe_output(""), poll=lambda: 0, returncode=0)
        return FakeTree(process)

    scan = run_scan(parse_command(""), NmapInfo("fake", "1"), tmp_path,
                    on_output=lambda line: None, on_host=lambda host: None,
                    on_progress=lambda value: None, should_cancel=lambda: True,
                    start_tree=start)
    assert scan.state == "cancelled" and started == []


def test_cancel_ends_inert_parent_and_child(tmp_path):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    (tmp_path / "nmap.xml").write_bytes(OPEN + HOST + FINISH)
    child = []
    cancel = threading.Event()
    script = ("import subprocess, sys, time\n"
              "child = subprocess.Popen([sys.executable, '-c', "
              "'import time; time.sleep(600)'])\n"
              "print(child.pid, flush=True)\n"
              "time.sleep(600)\n")

    def start(argv, env, *, split):
        return tool_process._Tree([sys.executable, "-c", script], env, split=split)

    def read(line):
        child.append(int(line.strip()))
        cancel.set()

    scan = run_scan(parse_command(""), NmapInfo("fake", "1"), tmp_path,
                    on_output=read, on_host=lambda host: None,
                    on_progress=lambda value: None, should_cancel=cancel.is_set,
                    start_tree=start)
    assert scan.state == "cancelled" and len(child) == 1
    try:
        process = psutil.Process(child[0])
        process.wait(timeout=10)
        assert not process.is_running() or process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        pass


def test_quiet_scan_waits_for_completion_handoff(tmp_path):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    started = threading.Event()
    release = threading.Event()
    process = SimpleNamespace(stdout=pipe_output(""), returncode=None)
    process.poll = lambda: process.returncode
    xml_path = tmp_path / "nmap.xml"
    xml_path.write_bytes(OPEN)

    class QuietTree(FakeTree):
        def gone(self):
            if release.is_set():
                process.returncode = 0
                return True
            return False

        def end(self):
            self.ended = True
            return True

    tree = QuietTree(process)
    outcome = []

    def start(*args, **kwargs):
        started.set()
        return tree

    worker = threading.Thread(target=lambda: outcome.append(run_scan(
        parse_command(""), NmapInfo("fake", "1"), tmp_path,
        on_output=lambda line: None, on_host=lambda host: None,
        on_progress=lambda value: None, should_cancel=lambda: False,
        start_tree=start)), daemon=True)
    worker.start()
    try:
        assert started.wait(30)
        assert worker.is_alive() and outcome == []
        with xml_path.open("ab") as stream:
            stream.write(HOST + FINISH)
        release.set()
        worker.join(30)
        assert not worker.is_alive()
        assert outcome[0].state == "done" and len(outcome[0].hosts) == 1
        assert not tree.ended
    finally:
        release.set()
        worker.join(30)


def run_exit_handoff(tmp_path, code, *, late=True):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    (tmp_path / "nmap.xml").write_bytes(OPEN + HOST + FINISH)
    read_fd, write_fd = os.pipe()
    os.close(write_fd)
    process = SimpleNamespace(stdout=os.fdopen(read_fd, "rb"))

    class HandoffTree(FakeTree):
        observed_gone = False
        gone_calls = 0

        def gone(self):
            self.gone_calls += 1
            self.observed_gone = self.gone_calls >= 2
            return self.observed_gone

        def end(self):
            pytest.fail("A gone tool must not be ended again")

    tree = HandoffTree(process)
    polls = []

    def poll():
        answer = code if tree.observed_gone or not late else None
        polls.append((tree.observed_gone, answer))
        return answer

    process.poll = poll
    hosts = []
    scan = run_scan(parse_command(""), NmapInfo("fake", "1"), tmp_path,
                    on_output=lambda line: None, on_host=hosts.append,
                    on_progress=lambda value: None, should_cancel=lambda: False,
                    start_tree=lambda *args, **kwargs: tree, clock=lambda: 5.0)
    return scan, hosts, polls


@pytest.mark.parametrize("code, state", [(0, "done"), (2, "failed")])
def test_exit_code_read_after_tree_is_gone(tmp_path, code, state):
    scan, hosts, polls = run_exit_handoff(tmp_path, code)
    assert polls == [(False, None), (False, None), (True, code)]
    assert scan.state == state and scan.hosts == hosts and len(hosts) == 1
    if code:
        assert scan.message == "Nmap exited with status 2."


def test_gone_tree_without_exit_code_reports_unknown_status(tmp_path):
    scan, hosts, polls = run_exit_handoff(tmp_path, None)
    assert polls == [(False, None), (False, None), (True, None)]
    assert scan.state == "failed" and scan.hosts == hosts and len(hosts) == 1
    assert scan.message == "Nmap ended, but the app could not read its exit status."


def test_exit_code_read_in_loop_keeps_complete_scan_record(tmp_path):
    from src.core.recon.model import Address, Host, Scan

    scan, hosts, polls = run_exit_handoff(tmp_path, 0, late=False)
    expected = Scan(
        id=tmp_path.name, engine="nmap",
        command=shlex.join(["fake", "-oX", str(tmp_path / "nmap.xml"),
                            "--stats-every", "2s"]),
        state="done", elapsed_s=0.0, scanner="nmap 7.95",
        hosts=[Host(addresses=[Address("192.0.2.1", "ipv4")])],
    )
    assert polls == [(False, 0)]
    assert hosts == expected.hosts
    assert scan == expected


def test_service_close_keeps_unseen_nmap_child_uncertain(tmp_path):
    from src.core.recon.nmap_runner import NmapInfo, run_scan
    from src.core.recon.scan_store import ScanStore
    from src.core.recon.service import ReconService

    started = threading.Event()
    finished = threading.Event()
    process = SimpleNamespace(stdout=pipe_output(""), poll=lambda: 0, returncode=0)

    class UnseenChild(FakeTree):
        def gone(self):
            return False

        def end(self):
            self.ended = True
            return False

    tree = UnseenChild(process)

    def start_tree(*args, **kwargs):
        started.set()
        return tree

    def scan(command, nmap, folder, **hooks):
        (folder / "nmap.xml").write_bytes(OPEN + HOST + FINISH)
        return run_scan(command, nmap, folder, start_tree=start_tree, **hooks)

    def start_thread(target, name):
        def run():
            try:
                target()
            finally:
                finished.set()
        threading.Thread(target=run, daemon=True, name=name).start()

    store = ScanStore(tmp_path / "scans")
    service = ReconService(store, run_nmap=scan, start_thread=start_thread)
    begun = service.start_nmap(parse_command(""), ["192.0.2.1"], "", NmapInfo("fake", "1"))
    assert started.wait(30)
    service.cancel_all()
    assert finished.wait(30)
    service.close()
    saved = store.load(begun.id)
    assert saved.state == "failed" and "could not see the tool end" in saved.message
    assert tree.ended and len(saved.hosts) == 1


def test_pipe_text_decodes_split_utf8_newlines_and_final_fragment(tmp_path, monkeypatch):
    from src.core.recon import nmap_runner

    (tmp_path / "nmap.xml").write_bytes(OPEN + HOST + FINISH)
    process = SimpleNamespace(stdout=pipe_output("é\r\nsecond\rthird\nlast"), poll=lambda: 0)
    original_read = os.read
    monkeypatch.setattr(nmap_runner.os, "read", lambda fd, size: original_read(fd, 1))
    output = []
    scan = nmap_runner.run_scan(
        parse_command(""), nmap_runner.NmapInfo("fake", "1"), tmp_path,
        on_output=output.append, on_host=lambda host: None,
        on_progress=lambda progress: None, should_cancel=lambda: False,
        start_tree=lambda *args, **kwargs: FakeTree(process),
    )
    assert scan.state == "done" and not scan.warnings
    assert output == ["é\n", "second\n", "third\n", "last"]
    assert process.stdout.closed
