"""What running a target action writes to the log: the port and the first word of each line at
INFO, the whole line only at DEBUG. A line carries the target's values, a network's name among
them, and INFO goes into the log file and the recent-log buffer that a report is made from."""
from __future__ import annotations

import contextlib
import logging

from src.core.action_resolver import ActionResolver, execute_action
from src.core.device_manager import Origin
from src.models.target import Target, TargetType
from src.protocols import marauder

NAME = "Home Net 5G"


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
