"""What running a target action writes to the log: the port and the first word of each line at
INFO, the whole line only at DEBUG. A line carries the target's values, a network's name among
them, and INFO goes into the log file and the recent-log buffer that a report is made from."""
from __future__ import annotations

import contextlib
import logging

import pytest

from src.core.action_resolver import ActionResolver, execute_action
from src.core.device_manager import Origin
from src.core.diagnostics import first_word
from src.models.action import TargetAction
from src.models.target import Target, TargetType
from src.protocols import marauder

NAME = "Home Net 5G"
#: The key of a Quartermaster hub command: thirty-two hex digits that stand nowhere else.
KEY = "5f3a9c1e7b2d4f608a1c3e5d7f9b0a2c"


class StandIn:
    """Stands in for the device manager: every line it is handed is kept, and none goes out."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def bind(self, port):
        return object()

    @contextlib.contextmanager
    def hold(self, port, bound):
        yield

    def send_text(self, port, line, *, origin, bound):
        self.sent.append((port, line))


def beacon_clone():
    action = next(a for a in marauder.TARGET_ACTIONS[TargetType.AP] if a.name == "Beacon Clone")
    target = Target(mac="AA:BB:CC:DD:EE:01", target_type=TargetType.AP, ssid=NAME)
    return ActionResolver(None)._render_action(action, target)


def test_a_network_s_name_is_written_only_at_debug(caplog):
    caplog.set_level(logging.DEBUG, logger="src.core.action_resolver")
    dm = StandIn()

    assert execute_action(beacon_clone(), "COM3", dm, origin=Origin.PERSON) is True

    assert dm.sent == [("COM3", f'ssid -a -n "{NAME}"'), ("COM3", "attack -t beacon -l")]
    told = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert told == ["Pre-command sent to COM3: ssid", "Action sent to COM3: attack"]
    debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    assert any(f'ssid -a -n "{NAME}"' in message for message in debug)
    assert any("attack -t beacon -l" in message for message in debug)


def test_a_routed_target_is_named_only_at_debug(caplog):
    from src.core import cross_comm

    caplog.set_level(logging.DEBUG, logger="src.core.cross_comm")
    router = cross_comm.AutoRouter(cross_comm.EventBus(), lambda port, cmd: None)
    router.add_rule(cross_comm.RoutingRule(
        name="r", target_type=None, ssid_pattern="", min_rssi=-100, device_port="COM3",
        command_template="scanap", cooldown=0.0, enabled=True))
    caplog.clear()

    router._on_target("target.added", {"target_type": "ap", "mac": "AA:BB:CC:DD:EE:01",
                                       "ssid": NAME, "rssi": 0, "channel": 0})

    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO] == [
        "AutoRouter: rule 'r' matched a target"]
    assert any("AA:BB:CC:DD:EE:01" in r.getMessage()
               for r in caplog.records if r.levelno == logging.DEBUG)


class FailsAt(StandIn):
    """Stands in for the device manager whose write of line number *at* fails."""

    def __init__(self, at: int) -> None:
        super().__init__()
        self._at = at

    def send_text(self, port, line, *, origin, bound):
        if len(self.sent) + 1 == self._at:
            raise OSError("the port went away")
        super().send_text(port, line, origin=origin, bound=bound)


@pytest.mark.parametrize("command, word", [
    ("scanap", "scanap"),
    ("scanap\tHome Net 5G", "scanap"),
    (" scanap Home Net 5G", "scanap"),
    ("", ""),
])
def test_info_gets_the_first_word_whatever_space_ends_it(caplog, command, word):
    caplog.set_level(logging.DEBUG, logger="src.core.action_resolver")
    action = TargetAction(name="Scan", command_template=command, description="")

    execute_action(action, "COM3", StandIn(), origin=Origin.PERSON)

    told = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert told == [f"Action sent to COM3: {word}"]


@pytest.mark.parametrize("command, word", [
    ("#STOP", "#STOP"),
    (f"#HUB,6,{KEY}*69", "#HUB"),
    (f"#HUB,,{KEY.upper()}", "#HUB"),
    (f"#TO,ab12,HUB,6,{KEY}", "#TO"),
    (f"#HUB;6;{KEY}", "#HUB"),
    (f"#HUB6,{KEY}", "#HUB"),
    (f"#HUB_6_{KEY}", "#HUB"),
])
def test_info_gets_only_the_name_of_a_node_command_which_has_no_space(caplog, command, word):
    caplog.set_level(logging.DEBUG, logger="src.core.action_resolver")
    action = TargetAction(name="Hub", command_template=command, description="")

    execute_action(action, "COM3", StandIn(), origin=Origin.PERSON)

    assert first_word(command) == word
    told = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert told == [f"Action sent to COM3: {word}"]
    assert not [r.getMessage() for r in caplog.records if KEY in r.getMessage().lower()]


@pytest.mark.parametrize("command, word", [
    (f'"#HUB,6,{KEY}', '"#HUB'),
    (f"cmd=#HUB,6,{KEY}", "cmd=#HUB"),
    (f"(#TO,ab12,HUB,6,{KEY})", "(#TO"),
], ids=["after a quote", "after a name and an equals sign", "in brackets"])
@pytest.mark.parametrize("case", [str.upper, str.lower])
def test_info_gets_a_word_that_holds_a_node_command_only_as_far_as_its_name(caplog, command,
                                                                           word, case):
    caplog.set_level(logging.DEBUG, logger="src.core.action_resolver")
    action = TargetAction(name="Hub", command_template=case(command), description="")

    execute_action(action, "COM3", StandIn(), origin=Origin.PERSON)

    assert first_word(case(command)) == case(word)
    told = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert told == [f"Action sent to COM3: {case(word)}"]
    assert not [r.getMessage() for r in caplog.records if KEY in r.getMessage().lower()]


@pytest.mark.parametrize("at, told", [(1, []), (2, ["Pre-command sent to COM3: ssid"])])
def test_a_line_whose_write_failed_is_not_written_as_sent(caplog, at, told):
    caplog.set_level(logging.DEBUG, logger="src.core.action_resolver")

    with pytest.raises(OSError):
        execute_action(beacon_clone(), "COM3", FailsAt(at), origin=Origin.PERSON)

    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO] == told
