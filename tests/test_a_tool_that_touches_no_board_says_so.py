"""Host checks and receivers state what they touch before a process can start."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.core import crack_pipeline, tool_process
from src.core.hostradio import deepscan, recovery, wifi_sweep
from src.core.recon import nmap_runner
from src.core.recon.nmap_command import build_argv, parse_command
from src.core.sdr import runner
from src.core.uploads import connectivity
from tests.test_every_tool_start_is_listed import ROOT, not_given_a_command, sources_under
from tests.test_recovery_workspace import radio  # noqa: F401 -- a fixture used by name

#: The places that hand a runner on to a seam the reading cannot follow; each is driven below.
HANDED_ON = {
    "src/core/hostradio/deepscan.py": (
        "in DeepScan.capabilities,", "in DeepScan.start,"),
    "src/core/recon/nmap_runner.py": ("in run_scan,",),
    "src/core/sdr/runner.py": ("in run_program,",),
}


@pytest.fixture(scope="module")
def sources():
    return sources_under(ROOT)


@pytest.mark.parametrize("file", [
    "src/core/crack_pipeline.py",
    "src/core/defender.py",
    "src/core/flash_inventory.py",
    "src/core/os_catalog.py",
    "src/core/suicide_setup.py",
    "src/core/uploads/connectivity.py",
    "src/core/lora/sender.py",
    "src/core/hostradio/deepscan.py",
    "src/core/hostradio/wifi_inventory.py",
    "src/core/hostradio/wifi_sweep.py",
    "src/core/recon/nmap_runner.py",
    "src/core/sdr/discovery.py",
    "src/core/sdr/programs.py",
    "src/core/sdr/runner.py",
    "src/ui/web/hostradio_api.py",
])
def test_host_starts_are_given_commands(sources, file):
    problems = not_given_a_command(file, sources[file])
    assert not [problem for problem in problems if "is not handed a Command" in problem]
    places = HANDED_ON.get(file, ())
    assert len(problems) == len(places)
    for place, problem in zip(places, problems):
        assert place in problem
        assert "is handed on as a value" in problem


@pytest.fixture
def refused(monkeypatch):
    seen = []

    def refuse(command, *args, **kwargs):
        seen.append(command)
        raise OSError("No process is created in this test")

    monkeypatch.setattr(tool_process.subprocess, "Popen", refuse)
    return seen


def assert_host_command(command, argv):
    assert isinstance(command, tool_process.Command)
    assert command.touches is tool_process.Touch.COMPUTER
    assert command == argv


def test_connection_query_keeps_its_arguments(refused):
    argv = ["local-status", "show", "interfaces"]
    assert connectivity._read(*argv) is None
    command, = refused
    assert_host_command(command, argv)


def test_capture_tool_keeps_its_arguments(refused):
    argv = ["capture-tool", "--input", "file.pcap"]
    assert crack_pipeline._run_tool(argv, 5).code is tool_process.NOT_STARTED
    command, = refused
    assert_host_command(command, argv)


def test_wifi_list_keeps_its_arguments(refused):
    with pytest.raises(wifi_sweep.ScanError):
        wifi_sweep._capture("wireless-service", ["list", "networks"], 5)
    command, = refused
    assert_host_command(command, ["wireless-service", "list", "networks"])


@pytest.mark.parametrize("injected", [False, True], ids=["default", "injected"])
def test_receiver_starter_gets_a_command(refused, injected):
    argv = ["receiver", "sample"]
    start_tree = Mock(side_effect=OSError("No receiver is started in this test"))
    options = {"start_tree": start_tree} if injected else {}
    end = runner.run_program(argv, on_line=lambda line: None, should_cancel=lambda: False,
                             **options)
    assert end.code is tool_process.NOT_STARTED
    if injected:
        assert not refused
        start_tree.assert_called_once()
        command = start_tree.call_args.args[0]
    else:
        command, = refused
    assert_host_command(command, argv)


@pytest.mark.parametrize("injected", [False, True], ids=["default", "injected"])
def test_scan_starter_gets_a_command(refused, tmp_path, injected):
    scan = parse_command("")
    start_tree = Mock(side_effect=OSError("No scan is started in this test"))
    options = {"start_tree": start_tree} if injected else {}
    result = nmap_runner.run_scan(
        scan, nmap_runner.NmapInfo("scanner", "1"), tmp_path, on_output=lambda text: None,
        on_host=lambda host: None, on_progress=lambda progress: None,
        should_cancel=lambda: False, **options)
    assert result.state == "failed"
    if injected:
        assert not refused
        start_tree.assert_called_once()
        command = start_tree.call_args.args[0]
    else:
        command, = refused
    assert_host_command(command, build_argv(scan, "scanner", str(tmp_path / "nmap.xml")))


def test_adapter_probe_is_handed_a_command(radio, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sys, "platform", "win32")
    radio.scan._listeners = []
    radio.adapter.update(guid="first", phy="")
    monkeypatch.setattr(recovery.wifi_inventory, "wifi_adapters", lambda: [radio.adapter])
    monkeypatch.setattr(recovery, "_windows_mode", lambda guid: recovery.Mode("managed"))
    probe = Mock(return_value=SimpleNamespace(code=0, stdout="data", seen_gone=False))
    monkeypatch.setattr(deepscan.tool_process, "capture", probe)
    radio.scan.capabilities()
    probe.assert_called_once()
    assert_host_command(probe.call_args.args[0],
                        ["tshark", "-L", "-I", "-i", radio.adapter["interface"]])
