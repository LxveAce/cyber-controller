"""The arm gate's steps as the text a board takes, and what the board last said of its gate."""
from __future__ import annotations

import pytest

from src.core import arm_gate, safety
from src.models import device as device_module
from src.models.device import Device
from src.protocols import lxveos
from src.protocols.lxveos import LxveOSProtocol

CODE_WORDS = "The code is the number the board printed after arm: 1 to 10 digits."
UNKNOWN = "The board has not said whether it is armed. Ask it."
# lxveos_arm.c:96-103: lxveos_arm_disarm only sets the state; each attack checks the gate when it
# starts (lxveos_cli.c:1999, :2020, :2068), so one already running goes on after a disarm.
SAFE = ("SAFE. The board refuses a new attack until it is armed. Disarming does not end an attack "
        "that is already running: stop it by its own command.")
LAPSED = "The code has lapsed. The board is SAFE again. Ask for a new code."
ARMED = ("ARMED. The board takes attacks until it is disarmed, "
         "or until it has sent none for 2 minutes.")
# lxveos_arm.c:105-117: the board disarms only when an attack finds its 2 minutes over, so its
# status line says armed until then.
ARMED_STALE = ("ARMED when last asked. The board disarms itself after 2 minutes without an attack, "
               "and its status line keeps saying armed until then. Ask it, or arm again.")
TX_DISABLED = "This build of LxveOS cannot transmit attacks. There is nothing to arm."
NOT_KNOWN = "The board said a state this app does not know. Ask it."


#: What a board's parser adds to a word that answers a question the app sent it. A word that
#: would make the app less careful is taken only so (LxveOSProtocol.note_command).
ANSWER = {"answer": {}}


@pytest.fixture
def sure_answers(monkeypatch):
    """A firmware whose answer no device nearby can write: the gate's table of the firmwares
    that answer on a line the air can write, handed in without LxveOS."""
    monkeypatch.setattr(arm_gate, "AIR_WRITES", frozenset())


def _waiting(seconds: int) -> str:
    return (f"Waiting for the code. Type the number the board printed after arm "
            f"within {seconds} seconds.")


# ── the four steps ──

def test_the_four_steps_in_their_order():
    assert arm_gate.STEPS == ("request", "confirm", "status", "disarm")


def test_each_step_is_the_text_the_board_takes():
    assert arm_gate.command_for("request") == "arm"
    assert arm_gate.command_for("confirm", "3735928559") == "arm 3735928559"
    assert arm_gate.command_for("status") == "arm status"
    assert arm_gate.command_for("disarm") == "disarm"


@pytest.mark.parametrize("code", ["1", "4294967295", "0000000007"])
def test_a_code_the_board_can_read_is_taken(code):
    assert arm_gate.command_for("confirm", code) == f"arm {code}"


@pytest.mark.parametrize("code", [
    "0", "-1", "12a", "4294967296", "12345678901", "00000000005", " 5", "5 ", "5;reboot", "5\n", "",
    chr(0x665), "+5", "0x10", None, 5,
])
def test_a_code_the_board_cannot_read_is_refused_with_the_words(code):
    with pytest.raises(ValueError) as refused:
        arm_gate.command_for("confirm", code)
    assert str(refused.value) == CODE_WORDS


@pytest.mark.parametrize("step", ["request", "status", "disarm"])
def test_a_code_with_any_other_step_is_left_out_of_its_line(step):
    for code in ("5", "", "12a"):
        assert arm_gate.command_for(step, code) == arm_gate.command_for(step)


@pytest.mark.parametrize("step", ["reboot", "", "Request", "arm", "disarm "])
def test_a_step_that_is_not_one_of_the_four_is_refused_in_words(step):
    for code in (None, "5"):
        with pytest.raises(ValueError) as refused:
            arm_gate.command_for(step, code)
        assert str(refused.value) == "There is no such step."


def test_a_confirm_with_no_code_is_refused_with_the_words_of_the_code():
    with pytest.raises(ValueError) as refused:
        arm_gate.command_for("confirm")
    assert str(refused.value) == CODE_WORDS


@pytest.mark.parametrize("command", ["arm", "arm 5", "arm status", "disarm"])
def test_the_gate_transmits_nothing_and_disarm_never_waits_on_a_question(command):
    assert safety.command_danger(command, "lxveos") == ""


def test_every_step_the_gate_writes_is_without_danger():
    for step in arm_gate.STEPS:
        line = arm_gate.command_for(step, "4294967295" if step == "confirm" else None)
        assert safety.command_danger(line, "lxveos") == ""


def test_which_firmware_arms():
    assert arm_gate.supports_arm("lxveos") is True
    assert arm_gate.supports_arm("marauder") is False
    assert arm_gate.supports_arm("") is False


# ── the view ──

def _board(state: str = "", at: float | None = None, port: str = "COM23", **fields) -> Device:
    """A board that said *state* at *at*, and began it then."""
    return Device(port=port, firmware="lxveos", arm_state=state, arm_state_at=at,
                  arm_state_since=at, **fields)


def test_a_board_that_has_said_nothing():
    assert arm_gate.view(_board(), now=50.0) == {
        "supports_arm": True, "state": "", "age_s": None, "since_s": None,
        "can_transmit": None, "seen_running": [], "words": UNKNOWN,
    }


def test_a_board_of_a_firmware_that_does_not_arm():
    assert arm_gate.view(Device(port="COM3", firmware="marauder"), now=1.0)["supports_arm"] is False


def test_safe_with_its_age(sure_answers):
    v = arm_gate.view(_board("safe", 100.0), now=104.5)
    assert v["state"] == "safe" and v["age_s"] == 4.5 and v["words"] == SAFE


def test_pending_within_the_window_and_after_it(sure_answers):
    assert arm_gate.view(_board("pending", 100.0), now=129.9)["words"] == _waiting(30)
    assert arm_gate.view(_board("pending", 100.0), now=130.0)["words"] == LAPSED


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(device_module.time, "monotonic", lambda: 100.0)


def test_pending_keeps_the_window_the_board_gave(clock, sure_answers):
    dev = _board()
    dev.apply_arm_state({"state": "pending", "token": 3735928559, "window": 45, **ANSWER})
    assert arm_gate.view(dev, now=144.9)["words"] == _waiting(45)
    assert arm_gate.view(dev, now=145.0)["words"] == LAPSED


@pytest.mark.parametrize("window", [None, "x", 0, -5])
def test_pending_with_no_usable_window_waits_30_seconds(clock, window, sure_answers):
    dev = _board()
    data = {"state": "pending"} if window is None else {"state": "pending", "window": window}
    dev.apply_arm_state({**data, **ANSWER})
    assert arm_gate.view(dev, now=129.9)["words"] == _waiting(30)
    assert arm_gate.view(dev, now=130.0)["words"] == LAPSED


def test_pending_said_again_without_a_window_waits_30_seconds(clock, sure_answers):
    dev = _board()
    dev.apply_arm_state({"state": "pending", "window": 45, **ANSWER})
    dev.apply_device_info({"arm": "pending", **ANSWER})
    assert arm_gate.view(dev, now=129.9)["words"] == _waiting(30)
    assert arm_gate.view(dev, now=130.0)["words"] == LAPSED


def test_pending_from_before_a_restart_has_lapsed(sure_answers):
    v = arm_gate.view(_board("pending"), now=5.0)
    assert v["age_s"] is None and v["words"] == LAPSED


def test_armed_until_two_minutes_then_asked_again():
    assert arm_gate.view(_board("armed", 100.0), now=219.9)["words"] == ARMED
    assert arm_gate.view(_board("armed", 100.0), now=220.0)["words"] == ARMED_STALE


def test_armed_from_before_a_restart_is_not_fresh():
    assert arm_gate.view(_board("armed"), now=5.0)["words"] == ARMED_STALE


def test_a_build_that_cannot_transmit(sure_answers):
    v = arm_gate.view(_board("tx_disabled", 100.0), now=500.0)
    assert v["state"] == "tx_disabled" and v["words"] == TX_DISABLED


def test_a_word_the_firmware_said_is_kept_as_said():
    v = arm_gate.view(_board("?", 100.0), now=101.0)
    assert v["state"] == "?" and v["words"] == NOT_KNOWN


def test_can_transmit_is_the_status_lines_tx():
    p = LxveOSProtocol()
    status = ("LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 "
              "panel=none caps=0x007 ops=12/3/6 heap=184988 arm=safe tx={}")
    dev = _board()
    dev.apply_device_info(p.parse_line(status.format(1)).data)
    assert arm_gate.view(dev, now=1.0)["can_transmit"] is True
    dev.apply_device_info(p.parse_line(status.format(0)).data)
    assert arm_gate.view(dev, now=1.0)["can_transmit"] is False
    dev.apply_device_info(p.parse_line(status.format("x")).data)
    assert arm_gate.view(dev, now=1.0)["can_transmit"] is None


def test_the_view_never_carries_the_code(clock, monkeypatch):
    monkeypatch.setattr(lxveos, "QUIET_S", 0.0)
    dev, parser = _board(), LxveOSProtocol()
    parser.note_command("arm")
    dev.apply_arm_state(parser.parse_line(
        "arm requested. Confirm within 30s:  arm 3735928559").data)
    v = arm_gate.view(dev, now=110.0)
    assert v["state"] == "pending" and v["age_s"] == 10.0
    assert "3735928559" not in repr(v) and "3735928559" not in repr(dev.to_dict())
    # nor anything the device keeps, written out or not
    assert "3735928559" not in repr(vars(dev))


# ── a state the board only repeats ──

@pytest.fixture
def ticks(monkeypatch):
    """The clock the device reads, handed in. It moves only when the test moves it."""
    now = [0.0]
    monkeypatch.setattr(device_module.time, "monotonic", lambda: now[0])
    return now


def said_every(dev: Device, ticks: list, state: str, until: float, every: float = 10.0) -> None:
    """*dev*'s board says *state* again in its status line every *every* seconds up to
    *until*."""
    while ticks[0] + every <= until:
        ticks[0] += every
        dev.apply_device_info({"arm": state, **ANSWER})


def test_a_code_lapses_30_seconds_after_it_was_asked_for_whatever_the_board_repeats(
        ticks, sure_answers):
    dev = _board()
    dev.apply_arm_state({"state": "pending", "window": 30, **ANSWER})
    said_every(dev, ticks, "pending", 40.0)

    v = arm_gate.view(dev, now=40.0)

    assert (v["state"], v["age_s"], v["since_s"]) == ("pending", 0.0, 40.0)
    assert v["words"] == LAPSED
    assert arm_gate.view(dev, now=29.9)["words"] == _waiting(30)


def test_a_new_request_gives_the_code_its_30_seconds_again(ticks, sure_answers):
    dev = _board()
    dev.apply_arm_state({"state": "pending", "window": 30, **ANSWER})
    ticks[0] = 25.0
    dev.apply_arm_state({"state": "pending", "window": 30, **ANSWER})

    assert arm_gate.view(dev, now=50.0)["words"] == _waiting(30)
    assert arm_gate.view(dev, now=55.0)["words"] == LAPSED


def test_armed_and_said_again_for_3_minutes_with_no_attack_is_old(ticks):
    dev = _board()
    dev.apply_arm_state({"state": "armed"})
    said_every(dev, ticks, "armed", 180.0)

    v = arm_gate.view(dev, now=180.0)

    assert (v["state"], v["age_s"], v["since_s"]) == ("armed", 0.0, 180.0)
    assert v["words"] == ARMED_STALE
    assert arm_gate.view(dev, now=119.9)["words"] == ARMED


def test_an_attack_sent_while_armed_starts_the_2_minutes_again(ticks):
    dev = _board()
    dev.apply_arm_state({"state": "armed"})
    said_every(dev, ticks, "armed", 100.0)
    arm_gate.note_sent(dev, "evilportal MyNet", 100.0)
    said_every(dev, ticks, "armed", 150.0)

    assert arm_gate.view(dev, now=150.0)["words"] == ARMED
    assert arm_gate.view(dev, now=219.9)["words"] == ARMED
    assert arm_gate.view(dev, now=220.0)["words"] == ARMED_STALE
    assert arm_gate.view(dev, now=150.0)["since_s"] == 150.0


def test_each_attack_in_time_starts_the_2_minutes_again(ticks):
    dev = _board()
    dev.apply_arm_state({"state": "armed"})
    arm_gate.note_sent(dev, "evilportal MyNet", 100.0)
    arm_gate.note_sent(dev, "badble GUI r", 200.0)

    assert arm_gate.view(dev, now=319.9)["words"] == ARMED
    assert arm_gate.view(dev, now=320.0)["words"] == ARMED_STALE


def test_an_attack_after_the_2_minutes_ran_out_does_not_bring_them_back(ticks):
    # The board disarms when an attack finds its time over (lxveos_arm.c:111-113).
    dev = _board()
    dev.apply_arm_state({"state": "armed"})
    arm_gate.note_sent(dev, "evilportal MyNet", 120.0)

    assert dev.attack_sent_at is None
    assert arm_gate.view(dev, now=121.0)["words"] == ARMED_STALE


def test_an_attack_just_before_the_2_minutes_ran_out_is_in_time(ticks):
    dev = _board()
    dev.apply_arm_state({"state": "armed"})
    arm_gate.note_sent(dev, "evilportal MyNet", 119.9)

    assert dev.attack_sent_at == 119.9


@pytest.mark.parametrize("command", ["scan", "arm status", "disarm", "evilportal stop"])
def test_a_line_that_is_no_attack_does_not_start_the_2_minutes_again(ticks, command):
    dev = _board()
    dev.apply_arm_state({"state": "armed"})
    arm_gate.note_sent(dev, command, 100.0)

    assert dev.attack_sent_at is None
    assert arm_gate.view(dev, now=150.0)["words"] == ARMED_STALE


@pytest.mark.parametrize("state", ["safe", "pending", ""])
def test_an_attack_to_a_board_that_is_not_armed_is_not_kept(ticks, state):
    dev = _board()
    if state:
        dev.apply_arm_state({"state": state, **ANSWER})
    arm_gate.note_sent(dev, "evilportal MyNet", 10.0)

    assert dev.attack_sent_at is None


def test_an_attack_to_a_board_armed_before_a_restart_is_not_kept():
    dev = _board("armed")
    arm_gate.note_sent(dev, "evilportal MyNet", 10.0)

    assert dev.attack_sent_at is None
    assert arm_gate.view(dev, now=11.0)["words"] == ARMED_STALE


def test_an_attack_before_the_board_was_armed_again_does_not_count(ticks):
    dev = _board()
    dev.apply_arm_state({"state": "armed"})
    arm_gate.note_sent(dev, "evilportal MyNet", 50.0)
    ticks[0] = 60.0
    dev.apply_arm_state({"state": "safe", **ANSWER})
    ticks[0] = 100.0
    dev.apply_arm_state({"state": "armed"})

    assert arm_gate.view(dev, now=219.9)["words"] == ARMED
    assert arm_gate.view(dev, now=220.0)["words"] == ARMED_STALE


# ── what is said before an attack ──

DOES_NOT_KNOW = ("The app does not know whether this board is armed. It may transmit when you "
                 "confirm.")


@pytest.mark.parametrize("command, holds", [
    ("evilportal", True), ("evilportal karma", True), ("evilportal Free WiFi", True),
    ("evilportal template", True), ("evilportal template corp", False),
    ("evilportal stop", False), ("evilportal creds", False), ("evilportal templates", False),
    ('badble "GUI r"', True), ("badble", False), ("badble stop", False), ("badble status", False),
    ("subghz replay 4", False), ("nrf24 mousejack hi", False), ("nfc clone DEADBEEF", False),
    ("Evilportal X", False), ("scan", False)])
def test_which_command_the_board_asks_its_gate_about(command, holds):
    assert arm_gate.gate_holds(command) is holds


# esp_console takes a quoted word without its quotes (lxveos_cli.c:2036-2038), and a backslash
# before a backslash, a quote or a space stands for it (esp_console.h, esp_console_split_argv).
@pytest.mark.parametrize("command, holds", [
    ('evilportal "stop"', False), ('evilportal "creds"', False), ('evilportal "templates"', False),
    ('evilportal "template" corp', False), ('"evilportal" stop', False), ('badble "stop"', False),
    ('badble "status"', False), ('"badble"  "stop"', False), ("evilportal  stop", False),
    ('"evilportal" karma', True), ('evilportal "Free WiFi"', True), ('evilportal \\"stop\\"', True),
    ("evilportal st\\op", False), ('evilportal "stop', False), ('evilportal st"op"', False),
    ('evilportal "st"op', False), ("evilportal stop\\", False), ("evilportal\tkarma", False),
    ("evilportal\tFree", False), ("evilportal karma\t", True)])
def test_the_board_s_gate_is_read_from_the_words_as_its_console_splits_them(command, holds):
    assert arm_gate.gate_holds(command) is holds


def test_an_attack_to_a_board_armed_within_its_2_minutes_adds_nothing():
    dev = _board("armed", 100.0)
    assert arm_gate.before_attack(dev, "evilportal X", now=219.9) == ""
    assert arm_gate.before_attack(dev, "evilportal X", now=220.0) == DOES_NOT_KNOW


def test_the_2_minutes_before_an_attack_run_from_the_last_attack_in_time():
    dev = _board("armed", 100.0, attack_sent_at=200.0)
    assert arm_gate.before_attack(dev, "evilportal X", now=319.9) == ""
    assert arm_gate.before_attack(dev, "evilportal X", now=320.0) == DOES_NOT_KNOW


def test_an_attack_to_a_board_armed_with_no_time_is_not_known():
    assert arm_gate.before_attack(_board("armed"), "evilportal X", now=5.0) == DOES_NOT_KNOW


@pytest.mark.parametrize("state", ["", "?", "ARMED"])
def test_an_attack_to_a_board_whose_word_the_app_does_not_know(state):
    assert arm_gate.before_attack(_board(state, 1.0), "evilportal X", now=2.0) == DOES_NOT_KNOW


def test_an_attack_to_a_board_not_armed_is_said_by_whether_the_gate_holds_it(sure_answers):
    assert arm_gate.before_attack(_board("safe", 1.0), "evilportal X", now=2.0) == (
        "The board last said it is not armed. It refuses this command until it is armed.")
    assert arm_gate.before_attack(_board("pending", 1.0), "nfc clone DEADBEEF", now=2.0) == (
        "The board last said it is waiting for its arm code. The app has not read that the "
        "board holds this command to its arm gate, so it may transmit.")
    assert arm_gate.before_attack(_board("tx_disabled", 1.0), "evilportal X", now=2.0) == (
        TX_DISABLED)


# ── what the lamp cannot be sure of ──

NOT_SAID = "COM23 has not said whether it is armed since it was connected. Ask it."


def test_a_connected_board_that_has_not_said_its_state_is_not_known():
    assert arm_gate.not_known(_board(connected=True)) == {
        "port": "COM23", "why": "not_said", "words": NOT_SAID}


def test_a_connected_board_that_said_a_word_the_app_does_not_know_is_not_known():
    assert arm_gate.not_known(_board("?", 1.0, connected=True)) == {
        "port": "COM23", "why": "not_said",
        "words": "COM23 said a state this app does not know. Ask it."}


@pytest.mark.parametrize("state", ["safe", "pending", "armed", "tx_disabled"])
def test_a_connected_board_that_said_a_known_word_is_known(state, sure_answers):
    assert arm_gate.not_known(_board(state, 1.0, connected=True)) is None


def test_a_board_whose_firmware_has_no_gate_is_known():
    assert arm_gate.not_known(Device(port="COM3", firmware="marauder", connected=True)) is None
    assert arm_gate.not_known(Device(port="COM3", connected=True)) is None


def test_a_board_that_is_not_connected_and_ended_with_nothing_is_known():
    assert arm_gate.not_known(_board()) is None
    assert arm_gate.not_known(_board("safe", 1.0)) is None


def test_a_board_whose_connection_ended_armed():
    assert arm_gate.not_known(_board(armed_when_ended=True)) == {
        "port": "COM23", "why": "ended_armed",
        "words": "COM23 said it was armed when its connection ended. The app cannot see it now."}


def test_a_board_that_ended_armed_and_is_back_is_asked_again():
    dev = _board(armed_when_ended=True, connected=True)
    assert arm_gate.not_known(dev)["why"] == "not_said"
    dev.arm_state = "armed"
    assert arm_gate.not_known(dev) is None


UNSURE = ("This firmware prints names and text from nearby devices as they come, so a device "
          "near it can write that line. The app cannot be sure.")


@pytest.mark.parametrize("state, last", [
    ("safe", "The board last said it is not armed."),
    ("pending", "The board last said it is waiting for its arm code."),
    ("tx_disabled", "The board last said this build cannot transmit attacks.")])
def test_a_word_lower_than_armed_of_a_board_the_air_can_write_is_never_sure(state, last):
    dev = _board(state, 1.0, connected=True)

    assert arm_gate.not_known(dev) == {
        "port": "COM23", "why": "air_can_write", "said": state,
        "words": f"{last} {UNSURE} Disarm it at the board, or unplug it, to be sure."}
    assert arm_gate.view(dev, now=100.0)["words"] == (
        f"{last} {UNSURE} Disarm it at the board, or unplug it, to be sure.")
    for command in ("evilportal X", "nfc clone DEADBEEF", "scan"):
        assert arm_gate.before_attack(dev, command, now=2.0) == (
            f"{last} {UNSURE} It may transmit when you confirm.")


def test_the_firmware_is_known_by_its_name_in_any_spelling():
    dev = Device(port="COM23", firmware="LxveOS", arm_state="safe", connected=True)
    assert arm_gate.not_known(dev)["why"] == "air_can_write"


def test_a_board_that_said_armed_is_taken_at_its_word():
    assert arm_gate.not_known(_board("armed", 1.0, connected=True)) is None
    assert arm_gate.before_attack(_board("armed", 1.0), "evilportal X", now=2.0) == ""


@pytest.mark.parametrize("connected, advice", [
    (False, "Stop it at the board, or connect it again."),
    (True, "Type evilportal stop in its terminal.")])
def test_an_attack_running_when_a_connection_ended_comes_first(connected, advice):
    dev = _board("safe", 1.0, armed_when_ended=True, connected=connected,
                 running_when_ended=("the evil portal",))
    assert arm_gate.not_known(dev) == {
        "port": "COM23", "why": "ended_running", "what": ["the evil portal"],
        "words": "COM23 was running the evil portal when its connection ended, and the app did "
                 "not see it stop. It may still be sending. " + advice}


ANOTHER = "The port went away in between, so the board on it now may be another one."
LET_GO = ("This warning goes when the app is started again, or when you remove it in the "
          "app.")
RAN = ("COM23 was running the evil portal when its connection ended, and the app did not see it "
       "stop. It may still be sending.")


def test_a_board_that_ended_armed_and_may_be_another_says_so():
    dev = _board(armed_when_ended=True, may_be_another=True)
    assert arm_gate.not_known(dev)["words"] == (
        "COM23 said it was armed when its connection ended. The app cannot see it now. "
        f"{ANOTHER} {LET_GO}")


@pytest.mark.parametrize("firmware, connected, advice", [
    ("lxveos", True, " Type evilportal stop in its terminal."),
    ("marauder", True, ""),
    ("", True, ""),
    ("marauder", False, " Stop it at the board, or connect it again.")])
def test_what_ran_on_a_board_that_may_be_another_says_so_and_how_it_goes(firmware, connected,
                                                                        advice):
    dev = Device(port="COM23", firmware=firmware, connected=connected, may_be_another=True,
                 running_when_ended=("the evil portal",))
    assert arm_gate.not_known(dev)["words"] == f"{RAN}{advice} {ANOTHER} {LET_GO}"


@pytest.mark.parametrize("firmware", ["marauder", ""])
def test_a_board_not_known_to_run_lxveos_is_never_told_to_type_its_stop(firmware):
    dev = Device(port="COM23", firmware=firmware, connected=True,
                 running_when_ended=("the evil portal",))
    assert arm_gate.not_known(dev)["words"] == RAN


def test_what_a_board_said_when_its_own_connection_ended_is_its_own():
    dev = _board("armed", 1.0, connected=True, armed_when_ended=True, may_be_another=True)
    dev.connected = False
    dev.connection_ended()
    assert arm_gate.not_known(dev)["words"] == (
        "COM23 said it was armed when its connection ended. The app cannot see it now.")


def test_a_board_that_said_nothing_in_its_connection_keeps_that_it_may_be_another():
    dev = _board(connected=True, armed_when_ended=True, may_be_another=True)
    dev.connected = False
    dev.connection_ended()
    assert arm_gate.not_known(dev)["words"].endswith(f"{ANOTHER} {LET_GO}")


def test_a_run_seen_in_the_board_s_own_connection_is_not_said_to_be_another_s():
    dev = _board("armed", 1.0, connected=True, armed_when_ended=True, may_be_another=True,
                 seen_running=("the evil portal",))
    dev.connected = False
    dev.connection_ended()
    assert arm_gate.not_known(dev)["words"] == RAN + " Stop it at the board, or connect it again."


def test_a_kept_run_keeps_that_the_board_may_be_another_when_its_own_connection_ends():
    dev = _board("armed", 1.0, connected=True, may_be_another=True,
                 running_when_ended=("the evil portal",))
    dev.connected = False
    dev.connection_ended()
    assert arm_gate.not_known(dev)["words"].endswith(f"{ANOTHER} {LET_GO}")


def test_the_words_for_what_still_runs_name_each_line_that_stops_it_once():
    dev = _board("armed", 1.0, connected=True,
                 running_when_ended=("the BLE keyboard", "the evil portal",
                                     "the karma access point"),
                 seen_running=("the karma access point",))
    assert arm_gate.not_known(dev)["words"].endswith(
        "It may still be sending. Type badble stop and evilportal stop in its terminal.")
    assert arm_gate.view(dev, now=2.0)["words"].endswith(
        "until that has stopped. Type evilportal stop in its terminal, then ask again.")
    dev.seen_running = ("the BLE keyboard",)
    assert arm_gate.view(dev, now=2.0)["words"].endswith(
        "The app saw the BLE keyboard start and has not seen it stop. Type badble stop in its "
        "terminal.")


def test_the_lamp_names_each_board_by_what_the_app_knows_of_it():
    boards = [
        _board("armed", 100.0, port="COM1", connected=True),
        _board("pending", 100.0, port="COM2", connected=True),
        _board("safe", 100.0, port="COM3", connected=True, seen_running=("the evil portal",)),
        _board(port="COM4", connected=True),
        _board("armed", 100.0, port="COM5"),
        _board(port="COM6", armed_when_ended=True),
        _board("safe", 100.0, port="COM7"),
    ]
    lamp = arm_gate.lamp(boards, now=101.0)
    assert lamp["armed_boards"] == [{"port": "COM1", "state": "armed", "age_s": 1.0},
                                    {"port": "COM2", "state": "pending", "age_s": 1.0}]
    assert lamp["still_running"] == [{"port": "COM3", "what": ["the evil portal"]}]
    assert [(e["port"], e["why"]) for e in lamp["not_known"]] == [
        ("COM2", "air_can_write"), ("COM3", "not_taken"), ("COM4", "not_said"),
        ("COM6", "ended_armed")]
