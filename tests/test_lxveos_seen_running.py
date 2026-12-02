"""What the app saw an LxveOS board start and did not see it stop.

A disarm does not end an attack that is already running (lxveos_arm.c:96-103: the disarm only
sets the state; each attack checks the gate when it starts, lxveos_cli.c:1999, :2020, :2068).
So the app keeps the attacks that go on after their command, by the board's own lines.
"""
from __future__ import annotations

from src.core import arm_gate
from src.models.device import Device
from src.protocols import lxveos
from src.protocols.lxveos import LxveOSProtocol
from tests.test_lxveos_arm_prose import (  # noqa: F401
    LATER,
    Asked,
    _board_after,
    _fed,
    board_time,
)

# lxveos_cli.c:2027 (one string in the source, cut here at 100 columns)
#   printf("evil-portal up: OPEN AP \"%s\" — captive login at http://192.168.4.1/"
#          "  (armed)\n", ssid);
PORTAL_UP = 'evil-portal up: OPEN AP "{}" — captive login at http://192.168.4.1/  (armed)'
# lxveos_cli.c:2007
#   printf("karma AP up as \"%s\" — captive login at http://192.168.4.1/ (armed)\n", chosen);
KARMA_UP = 'karma AP up as "{}" — captive login at http://192.168.4.1/ (armed)'
# lxveos_cli.c:1967  printf("evil-portal stopped (%u credential(s) captured)\n", ...);
PORTAL_STOPPED = "evil-portal stopped ({} credential(s) captured)"
# lxveos_cli.c:2087 (one string in the source, cut here at 100 columns)
#   printf("badble: advertising as BLE keyboard \"LxveOS-KB\" — pair a target within 60s"
#          " to inject (armed)\n");
KEYBOARD_UP = ('badble: advertising as BLE keyboard "LxveOS-KB" — pair a target within 60s '
               "to inject (armed)")
# lxveos_cli.c:2050  printf("badble stopped\n");
KEYBOARD_STOPPED = "badble stopped"

ARMED = "ARMED — offensive-TX ops permitted until 'disarm' or inactivity timeout."
DISARMED = "disarmed — state SAFE. Offensive TX not permitted."
# What the gate says of a board that last said it is not armed, of a firmware whose answer a
# device nearby can write.
SAFE = ("The board last said it is not armed. This firmware prints names and text from nearby "
        "devices as they come, so a device near it can write that line. The app cannot be sure. "
        "Disarm it at the board, or unplug it, to be sure.")


def _seen(line: str):
    ev = LxveOSProtocol().parse_line(line)
    return ev.data if ev.event_type == "attack_seen" else None


def test_each_start_and_stop_the_firmware_prints_is_read():
    assert _seen(PORTAL_UP.format("Free_WiFi")) == {"started": "the evil portal"}
    assert _seen(KARMA_UP.format("HomeNet")) == {"started": "the karma access point"}
    assert _seen(KEYBOARD_UP) == {"started": "the BLE keyboard"}
    assert _seen(PORTAL_STOPPED.format(3)) == {
        "stopped": ("the evil portal", "the karma access point")}
    assert _seen(KEYBOARD_STOPPED) == {"stopped": ("the BLE keyboard",)}


def test_a_start_or_stop_is_read_only_from_the_start_of_its_line():
    for line in (PORTAL_UP.format("x"), KARMA_UP.format("x"), KEYBOARD_UP,
                 PORTAL_STOPPED.format(0), KEYBOARD_STOPPED):
        # the scan row of a network named so (lxveos_cli.c:474), and a visitor's typed name (:1944)
        assert _seen(f"  {line:<32} -40dB   6 WPA2_PSK aa:bb:cc:dd:ee:ff") is None, line
        assert _seen(f"  user='{line}' pass='x'") is None, line
        assert _seen("x " + line) is None, line


def test_a_stop_line_with_more_after_it_is_not_the_boards():
    assert _seen(KEYBOARD_STOPPED + " now") is None
    assert _seen(PORTAL_STOPPED.format(3) + " -40dB") is None
    assert _seen(PORTAL_STOPPED.format("many")) is None


# lxveos_cli.c:2044-2046 and :1961-1963: what a build whose capability is not active says to
# every line of the command, its stop included. The thing cannot run on it.
BLE_OFF = "ble capability is not active on this build — cannot run HID injection"
WIFI_OFF = "wifi capability is not active on this build — cannot run evil-portal"


def test_a_build_that_cannot_run_a_thing_says_so_as_it_stops_it():
    assert _seen(BLE_OFF) == {"stopped": ("the BLE keyboard",)}
    assert _seen(WIFI_OFF) == {"stopped": ("the evil portal", "the karma access point")}
    for line in (BLE_OFF, WIFI_OFF):
        assert _seen(f"  {line:<32} -40dB   6 WPA2_PSK aa:bb:cc:dd:ee:ff") is None, line
        assert _seen(f"  user='{line}' pass='x'") is None, line
        assert _seen(line + " now") is None, line
    assert _seen(BLE_OFF.replace("ble", "wifi", 1)) is None


def test_the_refusal_ends_what_ran_only_as_the_answer_to_the_app_s_stop():
    dev = _fed(_ended_running("the BLE keyboard", "the evil portal"), Asked("evilportal stop"),
               WIFI_OFF)
    assert dev.running_when_ended == ("the BLE keyboard",)
    _fed(dev, Asked("badble stop"), BLE_OFF)
    assert dev.running_when_ended == ()
    for asked in (Asked("badble status"), Asked('badble "GUI r"'), Asked("evilportal stop"), LATER):
        dev = _fed(_ended_running("the BLE keyboard"), asked, BLE_OFF)
        assert dev.running_when_ended == ("the BLE keyboard",), asked


def test_a_refused_or_failed_start_is_no_start():
    # lxveos_cli.c:2000, :2016, :2030, :2065
    for line in ("offensive TX not permitted — run 'arm' first (this is an offensive-TX op).",
                 "evil-portal already running (2 captured) — 'evilportal stop' to end",
                 "evil-portal start failed: ESP_FAIL",
                 "badble already running — 'badble stop' first"):
        assert _seen(line) is None, line


def test_an_attack_left_running_after_disarm_is_said():
    dev = _board_after(ARMED, KEYBOARD_UP, Asked("disarm"), DISARMED)
    v = arm_gate.view(dev, now=dev.arm_state_at + 1.0)
    assert v["state"] == "safe" and v["seen_running"] == ["the BLE keyboard"]
    assert v["words"] == SAFE + (" The app saw the BLE keyboard start and has not seen it "
                                 "stop. Type badble stop in its terminal.")


def test_a_disarm_beside_a_running_portal_is_not_taken():
    # lxveos_cli.c:2028: a running portal logs what its visitors submit, at any time.
    dev = _board_after(ARMED, PORTAL_UP.format("Free_WiFi"), LATER, Asked("disarm"), DISARMED)
    assert (dev.arm_state, dev.not_taken, dev.seen_running) == (
        "armed", "air", ("the evil portal",))


def test_a_portal_seen_to_stop_is_no_longer_said():
    dev = _board_after(ARMED, PORTAL_UP.format("Free_WiFi"), Asked("evilportal stop"),
                       PORTAL_STOPPED.format(2), Asked("disarm"), DISARMED)
    v = arm_gate.view(dev, now=dev.arm_state_at + 1.0)
    assert v["seen_running"] == [] and v["words"] == SAFE


def test_a_portal_stopped_ends_the_karma_one_too():
    dev = _board_after(ARMED, KARMA_UP.format("HomeNet"), Asked("evilportal stop"),
                       PORTAL_STOPPED.format(0))
    assert dev.seen_running == ()


def test_two_left_running_are_both_said_in_the_order_seen():
    # The portal's stop was sent, and the board did not answer it.
    dev = _board_after(ARMED, KEYBOARD_UP, PORTAL_UP.format("Free_WiFi"), KEYBOARD_UP,
                       Asked("evilportal stop"), Asked("disarm"), DISARMED)
    assert dev.seen_running == ("the BLE keyboard", "the evil portal")
    v = arm_gate.view(dev, now=dev.arm_state_at + 1.0)
    assert v["state"] == "safe"
    assert v["seen_running"] == ["the BLE keyboard", "the evil portal"]
    assert v["words"] == arm_gate.AIRBORNE.format("COM23", "the evil portal", "evilportal stop")
    dev = _board_after(ARMED, KEYBOARD_UP, PORTAL_UP.format("Free_WiFi"),
                       Asked("evilportal stop"), Asked("badble stop"), KEYBOARD_STOPPED)
    assert dev.seen_running == ("the evil portal",)


def test_two_running_when_the_connection_ends_are_called_them():
    dev = _board_after(ARMED, KEYBOARD_UP, PORTAL_UP.format("Free_WiFi"))
    dev.connection_ended()

    assert dev.running_when_ended == ("the BLE keyboard", "the evil portal")
    words = arm_gate.not_known(dev)["words"]
    assert "the app did not see them stop" in words
    assert "Stop them at the board" in words


def test_three_are_listed_with_and_before_the_last():
    dev = Device(port="COM23", firmware="lxveos",
                 running_when_ended=("the BLE keyboard", "the karma access point",
                                     "the evil portal"))
    assert ("was running the BLE keyboard, the karma access point and the evil portal when"
            in arm_gate.not_known(dev)["words"])


def test_a_board_that_has_not_said_its_state_gets_only_the_unknown_words():
    dev = _board_after(KEYBOARD_UP)
    assert dev.arm_state == "" and dev.seen_running == ("the BLE keyboard",)
    v = arm_gate.view(dev, now=1.0)
    assert v["words"] == "The board has not said whether it is armed. Ask it."
    assert v["seen_running"] == ["the BLE keyboard"]


def test_every_other_state_says_what_is_left_running():
    for state in ("safe", "pending", "armed", "tx_disabled", "?"):
        dev = Device(port="COM23", firmware="lxveos", arm_state=state, arm_state_at=100.0,
                     seen_running=("the BLE keyboard",))
        assert arm_gate.view(dev, now=101.0)["words"].endswith(
            " The app saw the BLE keyboard start and has not seen it stop. Type badble stop "
            "in its terminal."), state


def test_a_board_seen_running_the_portal_gets_the_words_of_why_its_word_is_not_taken():
    for state in ("", "safe", "armed"):
        dev = Device(port="COM23", firmware="lxveos", arm_state=state, arm_state_at=100.0,
                     connected=True, seen_running=("the evil portal", "the karma access point"))
        assert arm_gate.view(dev, now=101.0)["words"] == arm_gate.AIRBORNE.format(
            "COM23", "the evil portal and the karma access point", "evilportal stop"), state


def test_what_was_seen_running_is_not_written_out():
    dev = _board_after(ARMED, PORTAL_UP.format("Free_WiFi"))
    assert "seen_running" not in dev.to_dict()
    assert Device.from_dict(dev.to_dict()).seen_running == ()


# -- what was running when a connection ended ------------------------------------------------

def _ended_running(*names: str) -> Device:
    return Device(port="COM23", firmware="lxveos", running_when_ended=names,
                  armed_when_ended=True)


def test_a_stop_said_after_the_connection_came_back_ends_what_was_running():
    dev = _fed(_ended_running("the BLE keyboard", "the evil portal"), Asked("evilportal stop"),
               PORTAL_STOPPED.format(0))
    assert dev.running_when_ended == ("the BLE keyboard",)
    _fed(dev, Asked("badble stop"), KEYBOARD_STOPPED)
    assert dev.running_when_ended == ()


def test_an_answer_the_portal_holds_is_kept_so_though_it_came_while_printing(monkeypatch):
    # Asking again when it is quiet would not help: the portal may still print from the air.
    monkeypatch.setattr(lxveos, "QUIET_S", 1.0)
    dev = _fed(_ended_running("the evil portal"), Asked("disarm"), DISARMED)
    assert (dev.arm_state, dev.not_taken) == ("", "air")
    assert arm_gate.view(dev, now=1.0)["words"] == (
        "The board has not said whether it is armed. Ask it.")


def test_a_stop_the_app_did_not_send_ends_nothing():
    for line in (PORTAL_STOPPED.format(0), KEYBOARD_STOPPED):
        dev = _fed(_ended_running("the BLE keyboard", "the evil portal"), ARMED, KEYBOARD_UP,
                   Asked("arm status"), line)
        assert dev.running_when_ended == ("the BLE keyboard", "the evil portal"), line
        assert dev.seen_running == ("the BLE keyboard",), line


def test_a_stop_line_in_the_wait_of_a_question_about_the_gate_ends_nothing():
    dev = _fed(_ended_running("the BLE keyboard"), KEYBOARD_UP, Asked("arm status"),
               KEYBOARD_STOPPED)
    assert (dev.seen_running, dev.running_when_ended) == (("the BLE keyboard",),
                                                          ("the BLE keyboard",))


def test_a_stop_of_another_thing_than_the_app_stopped_ends_nothing():
    dev = _board_after(ARMED, KEYBOARD_UP, PORTAL_UP.format("Free_WiFi"),
                       Asked("evilportal stop"), KEYBOARD_STOPPED)
    assert dev.seen_running == ("the BLE keyboard", "the evil portal")
    dev = _board_after(ARMED, KEYBOARD_UP, Asked("badble stop"), PORTAL_STOPPED.format(0))
    assert dev.seen_running == ("the BLE keyboard",)


def test_a_start_said_after_the_connection_came_back_is_of_this_connection():
    dev = _fed(_ended_running("the evil portal"), KEYBOARD_UP)
    assert (dev.seen_running, dev.running_when_ended) == (("the BLE keyboard",),
                                                          ("the evil portal",))


# lxveos_cli.c:2947-2948, logged by ESP-IDF at info, coloured or not.
STARTED = "I (412) lxveos_cli: LxveOS ready on 'bare_esp32_headless' (ui: headless, boot #7)."
STARTED_COLOURED = "\x1b[0;32m" + STARTED + "\x1b[0m"


def test_the_line_a_board_logs_once_a_boot_says_nothing_of_its_gate():
    # A visitor of a portal can type it (lxveos_cli.c:1944), and nothing the app asks is
    # answered by it.
    for line in (STARTED, STARTED_COLOURED):
        assert LxveOSProtocol().parse_line(line).event_type == "info", line


def test_a_board_that_started_again_keeps_what_ran_and_what_it_said():
    dev = _ended_running("the evil portal")
    _fed(dev, ARMED, KEYBOARD_UP, STARTED)
    assert (dev.seen_running, dev.running_when_ended, dev.armed_when_ended) == (
        ("the BLE keyboard",), ("the evil portal",), True)
    assert dev.arm_state == "armed"
