"""Host checks and receivers state what they touch before a process can start."""

from unittest.mock import Mock

import pytest

from src.core import tool_process
from src.core.sdr import runner
from src.core.uploads import connectivity
from tests.test_every_tool_start_is_listed import ROOT, not_given_a_command, sources_under


@pytest.fixture(scope="module")
def sources():
    return sources_under(ROOT)


@pytest.mark.parametrize("file", [
    "src/core/defender.py",
    "src/core/flash_inventory.py",
    "src/core/os_catalog.py",
    "src/core/suicide_setup.py",
    "src/core/uploads/connectivity.py",
    "src/core/lora/sender.py",
    "src/core/hostradio/wifi_inventory.py",
    "src/core/sdr/discovery.py",
    "src/core/sdr/programs.py",
    "src/core/sdr/runner.py",
    "src/ui/web/hostradio_api.py",
])
def test_host_starts_are_given_commands(sources, file):
    problems = not_given_a_command(file, sources[file])
    if file == "src/core/sdr/runner.py":
        problem, = problems
        assert "in run_program," in problem
        assert "tool_process.OwnedTree is handed on as a value" in problem
    else:
        assert problems == []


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
