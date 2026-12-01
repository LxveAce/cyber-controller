"""Each LxveOS line that would make the app less careful, written whole by a name from the air
inside the wait of a real question: before the board's answer, after it, in the middle of the
answers to a run of questions, and the question's own line written back.

A name can hold a line end, so a piece of it is a whole line of the board's. What the app does:
- before the board's answer, the name's line is taken for the answer, since nothing tells the
  two apart. The app is never sure of such a word of LxveOS: the lamp names the board as not
  sure and the consent does not say the board refuses. The board's own answer then answers
  nothing; a word that raises is taken all the same.
- after the board's answer, it answers nothing and changes nothing.
- in the middle of a run of answers, it answers one of the questions, as before the answer.
- the question's own line, written back by a name, is no answer and uses no question up.
A stop line a name writes before the board's answer ends what the app's stop ends, which the
board ends for every such stop it reads (lxveos_cli.c:1965-1969, :2048-2051).

Lines are as lxveos_cli.c and lxveos_arm.c of 3b1c401 print them (kept source); the quiet time
before a question is handed in as none, and the clock stands still.
"""
from __future__ import annotations

import pytest

from src.core import arm_gate
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import lxveos
from src.protocols.lxveos import LxveOSProtocol

# lxveos_cli.c:1891
ARMED = "ARMED — offensive-TX ops permitted until 'disarm' or inactivity timeout."
# lxveos_cli.c:1881
ASKED = "arm state: {}"
# lxveos_cli.c:1934, and lxveos_arm.c:99 with its TAG (:14)
DISARMED = "disarmed — state SAFE. Offensive TX not permitted."
DISARMED_LOG = "W (48211) lxveos_arm: disarmed"
# lxveos_cli.c:1893
FAILED = "arm confirm failed (ESP_ERR_TIMEOUT) — state now {}. Re-run 'arm' to start over."
# lxveos_cli.c:1918
REQUESTED = "arm requested. Confirm within 30s:  arm 3735928559"
# lxveos_cli.c:1872 (one string in the source)
COMPILED_OUT = ("offensive TX is compiled OUT of this build (LXVEOS_TX_DISABLE set) "
                "— nothing to arm.")
# lxveos_cli.c:1936, :1875 and the status line :200-212
BRIDGE = "LXVEOS/1 arm state={}"
STATUS = ("LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 "
          "panel=none caps=0x007 ops=12/3/6 heap=184988 arm={} tx=1")

#: Every line of LxveOS that would make the app less careful about its gate, after the board
#: said it is armed, and the state it says.
LOWER = [
    (ASKED.format("safe"), "safe"), (ASKED.format("pending"), "pending"),
    (ASKED.format("tx_disabled"), "tx_disabled"), (DISARMED, "safe"), (DISARMED_LOG, "safe"),
    (FAILED.format("safe"), "safe"), (FAILED.format("pending"), "pending"),
    (REQUESTED, "pending"), (COMPILED_OUT, "tx_disabled"), (BRIDGE.format("safe"), "safe"),
    (BRIDGE.format("pending"), "pending"), (BRIDGE.format("tx_disabled"), "tx_disabled"),
    (STATUS.format("safe"), "safe"), (STATUS.format("pending"), "pending"),
    (STATUS.format("tx_disabled"), "tx_disabled")]

# lxveos_cli.c:2027, :2087, :1967, :2050, :1962, :2045
PORTAL_UP = 'evil-portal up: OPEN AP "Free_WiFi" — captive login at http://192.168.4.1/  (armed)'
KEYBOARD_UP = ('badble: advertising as BLE keyboard "LxveOS-KB" — pair a target within 60s '
               "to inject (armed)")
PORTAL_STOPPED = "evil-portal stopped (0 credential(s) captured)"
KEYBOARD_STOPPED = "badble stopped"
WIFI_OFF = "wifi capability is not active on this build — cannot run evil-portal"
BLE_OFF = "ble capability is not active on this build — cannot run HID injection"

#: Each line that says something stopped, the app's stop it answers, the line that starts the
#: thing it ends, and the thing.
STOPS = [(PORTAL_STOPPED, "evilportal stop", PORTAL_UP, "the evil portal"),
         (WIFI_OFF, "evilportal stop", PORTAL_UP, "the evil portal"),
         (KEYBOARD_STOPPED, "badble stop", KEYBOARD_UP, "the BLE keyboard"),
         (BLE_OFF, "badble stop", KEYBOARD_UP, "the BLE keyboard")]


class Asked(str):
    """A line the app writes to the board."""


class Name(str):
    """A line a name from the air writes whole, as the board would print it."""


@pytest.fixture(autouse=True)
def board_time(monkeypatch):
    """The parser's clock, which stands still, and no quiet time before a question."""
    clock = type("Still", (), {"monotonic": staticmethod(lambda: 100.0)})
    monkeypatch.setattr(lxveos, "time", clock)
    monkeypatch.setattr(lxveos, "QUIET_S", 0.0)


class _Conn:
    def __init__(self, port: str) -> None:
        self.port = port
        self._callbacks: list = []

    def on_line(self, callback) -> None:
        self._callbacks.append(callback)

    def feed(self, line: str) -> None:
        for callback in list(self._callbacks):
            callback(line)


class _Devices:
    def __init__(self, device: Device) -> None:
        self._device = device

    def get_device(self, port: str):
        return self._device if port == self._device.port else None


class _Pool:
    def add(self, _target) -> None:
        pass


def board_after(*lines) -> Device:
    """An LxveOS board, connected, after *lines*: each is the board's own, a name's (both
    reach the app the same way) or one the app wrote."""
    dev = Device(port="COM23", firmware="lxveos", connected=True)
    ingest, conn = TargetIngestor(pool=_Pool(), devices=_Devices(dev)), _Conn(dev.port)
    ingest.attach(conn, LxveOSProtocol())
    for line in lines:
        if isinstance(line, Asked):
            ingest.note_command_writing(dev.port, line)
        else:
            conn.feed(line)
    return dev


def sure(dev: Device) -> bool:
    return arm_gate.not_known(dev) is None


def refuses(dev: Device) -> bool:
    return arm_gate.before_attack(dev, "evilportal MyNet", 101.0).endswith(arm_gate.REFUSES)


@pytest.mark.parametrize("line, state", LOWER)
def test_a_name_s_line_before_the_board_s_answer_is_taken_and_never_sure(line, state):
    dev = board_after(ARMED, Asked("arm status"), Name(line))
    assert (dev.arm_state, dev.not_taken, sure(dev), refuses(dev)) == (state, "", False, False)
    dev = board_after(ARMED, Asked("arm status"), Name(line), ASKED.format("armed"))
    assert (dev.arm_state, sure(dev)) == ("armed", True), "the board's armed is taken all the same"


@pytest.mark.parametrize("line, state", LOWER)
def test_a_name_s_line_after_the_board_s_answer_changes_nothing(line, state):
    dev = board_after(ARMED, Asked("arm status"), ASKED.format("armed"), Name(line))
    assert (dev.arm_state, dev.not_taken, sure(dev)) == ("armed", "", True)


@pytest.mark.parametrize("line, state", LOWER)
def test_a_name_s_line_in_the_middle_of_a_run_of_answers_answers_one_of_them(line, state):
    dev = board_after(ARMED, Asked("arm status"), Asked("disarm"), ASKED.format("armed"),
                      Name(line), DISARMED)
    assert (dev.arm_state, sure(dev), refuses(dev)) == (state, False, False)


@pytest.mark.parametrize("question, echo", [
    ("disarm", "disarm"), ("disarm", "lxveos> disarm"), ("disarm", "lxveos>disarm"),
    ("disarm", " disarm "), ("status", "status"), ("status", "lxveos> status"), ("arm", "arm"),
    ("arm status", "arm status")])
def test_the_question_written_back_by_a_name_is_no_answer_and_uses_up_nothing(question, echo):
    dev = board_after(ARMED, Asked(question), Name(echo))
    assert (dev.arm_state, dev.not_taken) == ("armed", "")
    with_echo = board_after(ARMED, Asked(question), Name(echo), DISARMED)
    without = board_after(ARMED, Asked(question), DISARMED)
    assert (with_echo.arm_state, with_echo.not_taken) == (without.arm_state,
                                                          without.not_taken) == ("safe", "")


@pytest.mark.parametrize("line, stop, started, thing", STOPS)
def test_a_name_s_stop_line_before_the_board_s_answer_ends_what_the_stop_ends(line, stop,
                                                                              started, thing):
    assert board_after(ARMED, started, Asked(stop), Name(line)).seen_running == ()
    dev = board_after(ARMED, started, Asked(stop), Name(line), line)
    assert dev.seen_running == (), "the board's own line then answers nothing"


@pytest.mark.parametrize("line, stop, started, thing", STOPS)
def test_a_name_s_stop_line_after_the_board_s_answer_changes_nothing(line, stop, started,
                                                                     thing):
    dev = board_after(ARMED, started, Asked(stop), line, started, Name(line))
    assert dev.seen_running == (thing,)


@pytest.mark.parametrize("line, stop, started, thing", STOPS)
def test_a_name_s_stop_line_with_no_stop_of_the_app_s_ends_nothing(line, stop, started, thing):
    assert board_after(ARMED, started, Asked("arm status"), Name(line)).seen_running == (thing,)


@pytest.mark.parametrize("line, stop, started, thing", STOPS)
def test_a_stop_written_back_by_a_name_is_no_answer_and_uses_up_nothing(line, stop, started,
                                                                        thing):
    assert board_after(ARMED, started, Asked(stop), Name(stop)).seen_running == (thing,)
    assert board_after(ARMED, started, Asked(stop), Name(stop), line).seen_running == ()
