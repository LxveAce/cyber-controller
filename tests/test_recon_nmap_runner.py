import io
import subprocess
from types import SimpleNamespace

import pytest

from src.core.recon.nmap_command import parse_command

OPEN = b'<nmaprun scanner="nmap" version="7.95"><taskprogress task="Scan" percent="50"/>'
HOST = b'<host><address addr="192.0.2.1" addrtype="ipv4"/></host>'
FINISH = b'<runstats><finished exit="success"/></runstats></nmaprun>'


class FakeProcess:
    def __init__(self, xml_path, *, code=0, hang=False, stubborn=False):
        self.xml_path = xml_path
        self.stdout = io.StringIO("first line\nlast error line\n")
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
        if self.polls >= 4 and not self.hang and self.returncode is None:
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


def run_fake(tmp_path, *, code=0, cancel=False, stubborn=False, callback_error=False):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    folder = tmp_path / "20261111-010203-abcd"
    folder.mkdir()
    output, hosts, progress, calls = [], [], [], []
    process = FakeProcess(folder / "nmap.xml", code=code, hang=cancel, stubborn=stubborn)

    def spawn(argv, **kwargs):
        calls.append((argv, kwargs))
        return process

    def host_ready(host):
        if callback_error:
            raise RuntimeError("callback failed")
        assert process.returncode is None
        hosts.append(host)

    ticks = iter(range(1000))
    scan = run_scan(
        parse_command('-sV "host.example.net"'), NmapInfo("fake nmap.exe", "7.95"), folder,
        on_output=output.append, on_host=host_ready, on_progress=progress.append,
        should_cancel=lambda: cancel and bool(hosts), popen=spawn, clock=lambda: next(ticks),
    )
    return scan, process, output, hosts, progress, calls


def test_streaming_process_contract(tmp_path):
    scan, process, output, hosts, progress, calls = run_fake(tmp_path)
    assert output == ["first line\n", "last error line\n"]
    assert len(hosts) == 1 and hosts == scan.hosts
    assert [item.percent for item in progress] == [50]
    assert scan.state == "done" and scan.engine == "nmap" and scan.scanner == "nmap 7.95"
    assert scan.id == "20261111-010203-abcd" and "host.example.net" in scan.command
    argv, kwargs = calls[0]
    assert isinstance(argv, list) and argv[0] == "fake nmap.exe"
    assert kwargs["shell"] is False and kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["stdout"] == subprocess.PIPE and kwargs["stderr"] == subprocess.STDOUT
    assert kwargs["text"] is True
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
                 popen=lambda *args, **kwargs: process)
    assert process.terminated


def test_missing_xml_and_success_is_failed(tmp_path):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    process = SimpleNamespace(stdout=io.StringIO(""), poll=lambda: 0)
    scan = run_scan(parse_command(""), NmapInfo("fake", "1"), tmp_path,
                    on_output=lambda line: None, on_host=lambda host: None,
                    on_progress=lambda progress: None, should_cancel=lambda: False,
                    popen=lambda *args, **kwargs: process)
    assert scan.state == "failed" and "XML" in scan.message


@pytest.mark.parametrize("source", ["configured", "path", "programfiles"])
def test_find_nmap_checks_version_once(tmp_path, monkeypatch, source):
    from src.core.recon import nmap_runner

    executable = tmp_path / "Nmap" / "nmap.exe"
    executable.parent.mkdir()
    executable.touch()
    calls = []

    def fake_version(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout="Nmap version 7.95 ( https://nmap.org )\n")

    monkeypatch.setattr(nmap_runner.subprocess, "run", fake_version)
    result = nmap_runner.find_nmap(
        str(executable) if source == "configured" else None,
        which=lambda name: str(executable) if source == "path" else None,
        environ={"ProgramFiles": str(tmp_path)} if source == "programfiles" else {},
    )
    assert result == nmap_runner.NmapInfo(str(executable), "7.95")
    assert len(calls) == 1 and calls[0][0] == [str(executable), "--version"]
    assert 0 < calls[0][1]["timeout"] <= 5


@pytest.mark.parametrize("failure", ["missing", "timeout", "bad-output"])
def test_find_nmap_unavailable_returns_none(tmp_path, monkeypatch, failure):
    from src.core.recon import nmap_runner

    executable = tmp_path / "nmap.exe"
    if failure != "missing":
        executable.touch()

    def fake_version(*args, **kwargs):
        if failure == "missing":
            pytest.fail("A missing binary must not be executed")
        if failure == "timeout":
            raise subprocess.TimeoutExpired("fake", 2)
        return SimpleNamespace(returncode=0, stdout="unrelated program")

    monkeypatch.setattr(nmap_runner.subprocess, "run", fake_version)
    assert nmap_runner.find_nmap(str(executable), which=lambda name: None, environ={}) is None


@pytest.mark.parametrize("source", ["output", "xml"])
def test_cancel_precedes_backlog_drain_and_keeps_final_results(tmp_path, source):
    from src.core.recon.nmap_runner import NmapInfo, run_scan

    host = b'<host><hostscript><script output="' + b'x' * 200 + b'"/></hostscript></host>'
    host_count = 1000 if source == "xml" else 1
    (tmp_path / "nmap.xml").write_bytes(OPEN + host * host_count + FINISH)
    expected_lines = [f"line {index}\n" for index in range(1000)] if source == "output" else []
    output, hosts = [], []

    class BusyProcess:
        stdout = io.StringIO("".join(expected_lines))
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
                    popen=lambda *args, **kwargs: process)
    assert 0 < process.drained_at_stop < 1000
    assert scan.state == "cancelled"
    assert output == expected_lines
    assert len(hosts) == len(scan.hosts) == host_count
