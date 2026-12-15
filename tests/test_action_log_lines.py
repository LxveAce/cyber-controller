"""INFO reaches the log file and diagnostic reports, so keep only the port and first word.
DEBUG can include target values. Neither may include a password, even when it starts inside
the first word.
"""
from __future__ import annotations

import contextlib
import logging

import pytest

from src.core.action_resolver import ActionResolver, execute_action
from src.core.command_secrets import REMOVED, SECRET_WORDS
from src.core.device_manager import Origin
from src.core.diagnostics import first_word
from src.models.action import TargetAction
from src.models.target import Target, TargetType
from src.protocols import marauder
from tests.test_command_secrets import PASSWORD, WITH_A_PASSWORD, typed

NAME = "Home Net 5G"
#: The key of a Quartermaster hub command: thirty-two hex digits that stand nowhere else.
KEY = "5f3a9c1e7b2d4f608a1c3e5d7f9b0a2c"
#: The first word of the password the table entries are typed with: the part of it that a
#: command with no space has in its first word.
FIRST = PASSWORD.split()[0]
#: The table entries with no space before their password, and what INFO says of each.
NO_SPACE_BEFORE_THE_PASSWORD = {
    'AT+CWSAP="<ssid>","<pwd>",<chl>,<ecn>': f'AT+CWSAP="NET7",{REMOVED}',
    'AT+CWJAP="<ssid>","<pwd>"': f'AT+CWJAP="NET7",{REMOVED}',
    "#HUB,<channel>,<psk>": "#HUB",
}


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
    ("AT+CWMODE=1", "AT+CWMODE=1"),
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


@pytest.mark.parametrize("firmware, entry", WITH_A_PASSWORD,
                         ids=[f"{f}: {e}" for f, e in WITH_A_PASSWORD])
@pytest.mark.parametrize("password", [PASSWORD, FIRST], ids=["of three words", "of one word"])
def test_no_part_of_the_password_of_a_command_of_the_tables_is_written(caplog, firmware, entry,
                                                                       password):
    caplog.set_level(logging.DEBUG, logger="src.core.action_resolver")
    command = typed(entry).replace(PASSWORD, password)
    word = NO_SPACE_BEFORE_THE_PASSWORD.get(entry, command.split()[0])
    action = TargetAction(name="Join", command_template=command, description="")

    execute_action(action, "COM3", StandIn(), origin=Origin.PERSON)

    assert first_word(command) == word and FIRST not in word
    told = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert told == [f"Action sent to COM3: {word}"]
    assert not [r.getMessage() for r in caplog.records if FIRST in r.getMessage()]


def test_the_entries_with_no_space_before_their_password_are_entries_of_the_tables():
    assert NO_SPACE_BEFORE_THE_PASSWORD.keys() <= {entry for _firmware, entry in WITH_A_PASSWORD}


@pytest.mark.parametrize("name", sorted(SECRET_WORDS))
def test_info_gets_no_value_joined_to_a_word_that_names_a_secret(caplog, name):
    caplog.set_level(logging.DEBUG, logger="src.core.action_resolver")

    for word in (name, name.upper(), f"--{name}", f"ap_{name}"):
        caplog.clear()
        action = TargetAction(name="Set", command_template=f"{word}={KEY} 7", description="")

        execute_action(action, "COM3", StandIn(), origin=Origin.PERSON)

        assert first_word(f"{word}={KEY} 7") == f"{word}={REMOVED}"
        told = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
        assert told == [f"Action sent to COM3: {word}={REMOVED}"]
        assert not [r.getMessage() for r in caplog.records if KEY in r.getMessage()]


@pytest.mark.parametrize("command, word", [
    (f"{KEY} --password {KEY}", REMOVED),
    (f'AT+CWJAP="{KEY}","{KEY}"', f"AT+CWJAP={REMOVED}"),
    (f'AT+CWJAP=\t"{KEY}","{KEY}"', f"AT+CWJAP={REMOVED}"),
], ids=["the first word", "a network's name", "a network's name after a tab"])
def test_info_gets_a_word_that_is_the_password_again_as_taken_out(command, word):
    assert first_word(command) == word


@pytest.mark.parametrize("at, told", [(1, []), (2, ["Pre-command sent to COM3: ssid"])])
def test_a_line_whose_write_failed_is_not_written_as_sent(caplog, at, told):
    caplog.set_level(logging.DEBUG, logger="src.core.action_resolver")

    with pytest.raises(OSError):
        execute_action(beacon_clone(), "COM3", FailsAt(at), origin=Origin.PERSON)

    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO] == told
