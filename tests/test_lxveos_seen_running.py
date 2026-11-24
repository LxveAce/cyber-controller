"""What the app saw an LxveOS board start and did not see it stop.

A disarm does not end an attack that is already running (lxveos_arm.c:96-103: the disarm only
sets the state; each attack checks the gate when it starts, lxveos_cli.c:1999, :2020, :2068).
So the app keeps the attacks that go on after their command, by the board's own lines.
"""
from __future__ import annotations

from src.core import arm_gate
from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols.lxveos import LxveOSProtocol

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
SAFE = ("SAFE. The board refuses a new attack until it is armed. Disarming does not end an attack "
        "that is already running: stop it by its own command.")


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


def test_a_refused_or_failed_start_is_no_start():
    # lxveos_cli.c:2000, :2016, :2030, :2065
    for line in ("offensive TX not permitted — run 'arm' first (this is an offensive-TX op).",
                 "evil-portal already running (2 captured) — 'evilportal stop' to end",
                 "evil-portal start failed: ESP_FAIL",
                 "badble already running — 'badble stop' first"):
        assert _seen(line) is None, line


class _Conn:
    def __init__(self, port: str) -> None:
        self.port = port
        self._cbs: list = []

    def on_line(self, cb) -> None:
        self._cbs.append(cb)

    def feed(self, line: str) -> None:
        for cb in list(self._cbs):
            cb(line)


class _Devices:
    def __init__(self, devices: dict) -> None:
        self._devices = devices

    def get_device(self, port: str):
        return self._devices.get(port)


class _Pool:
    def add(self, target) -> None:
        pass


def _board_after(*lines: str) -> Device:
    dev = Device(port="COM23", firmware="lxveos")
    ingest = TargetIngestor(pool=_Pool(), devices=_Devices({"COM23": dev}))
    conn = _Conn("COM23")
    ingest.attach(conn, LxveOSProtocol())
    for line in lines:
        conn.feed(line)
    return dev


def test_a_portal_left_running_after_disarm_is_said():
    dev = _board_after(ARMED, PORTAL_UP.format("Free_WiFi"), DISARMED)
    v = arm_gate.view(dev, now=dev.arm_state_at + 1.0)
    assert v["state"] == "safe" and v["seen_running"] == ["the evil portal"]
    assert v["words"] == SAFE + " The app saw the evil portal start and has not seen it stop."


def test_a_portal_seen_to_stop_is_no_longer_said():
    dev = _board_after(ARMED, PORTAL_UP.format("Free_WiFi"), DISARMED, PORTAL_STOPPED.format(2))
    v = arm_gate.view(dev, now=dev.arm_state_at + 1.0)
    assert v["seen_running"] == [] and v["words"] == SAFE


def test_a_portal_stopped_ends_the_karma_one_too():
    dev = _board_after(ARMED, KARMA_UP.format("HomeNet"), PORTAL_STOPPED.format(0))
    assert dev.seen_running == ()


def test_two_left_running_are_both_said_in_the_order_seen():
    dev = _board_after(ARMED, KEYBOARD_UP, PORTAL_UP.format("Free_WiFi"), KEYBOARD_UP, DISARMED)
    assert dev.seen_running == ("the BLE keyboard", "the evil portal")
    v = arm_gate.view(dev, now=dev.arm_state_at + 1.0)
    assert v["words"] == (SAFE + " The app saw the BLE keyboard and the evil portal start and has "
                          "not seen them stop.")
    dev = _board_after(ARMED, KEYBOARD_UP, PORTAL_UP.format("Free_WiFi"), KEYBOARD_STOPPED)
    assert dev.seen_running == ("the evil portal",)


def test_three_are_listed_with_and_before_the_last():
    dev = Device(port="COM23", firmware="lxveos", arm_state="armed", arm_state_at=100.0,
                 seen_running=("the BLE keyboard", "the karma access point", "the evil portal"))
    assert arm_gate.view(dev, now=101.0)["words"].endswith(
        " The app saw the BLE keyboard, the karma access point and the evil portal start and "
        "has not seen them stop.")


def test_a_board_that_has_not_said_its_state_gets_only_the_unknown_words():
    dev = _board_after(PORTAL_UP.format("Free_WiFi"))
    assert dev.arm_state == "" and dev.seen_running == ("the evil portal",)
    v = arm_gate.view(dev, now=1.0)
    assert v["words"] == "The board has not said whether it is armed. Ask it."
    assert v["seen_running"] == ["the evil portal"]


def test_every_other_state_says_what_is_left_running():
    for state in ("safe", "pending", "armed", "tx_disabled", "?"):
        dev = Device(port="COM23", firmware="lxveos", arm_state=state, arm_state_at=100.0,
                     seen_running=("the evil portal",))
        assert arm_gate.view(dev, now=101.0)["words"].endswith(
            " The app saw the evil portal start and has not seen it stop."), state


def test_what_was_seen_running_is_not_written_out():
    dev = _board_after(ARMED, PORTAL_UP.format("Free_WiFi"))
    assert "seen_running" not in dev.to_dict()
    assert Device.from_dict(dev.to_dict()).seen_running == ()


# -- what was running when a connection ended ------------------------------------------------

def _ended_running(*names: str) -> Device:
    return Device(port="COM23", firmware="lxveos", running_when_ended=names,
                  armed_when_ended=True)


def _fed(dev: Device, *lines: str) -> Device:
    ingest = TargetIngestor(pool=_Pool(), devices=_Devices({"COM23": dev}))
    conn = _Conn("COM23")
    ingest.attach(conn, LxveOSProtocol())
    for line in lines:
        conn.feed(line)
    return dev


def test_a_stop_said_after_the_connection_came_back_ends_what_was_running():
    dev = _fed(_ended_running("the BLE keyboard", "the evil portal"), PORTAL_STOPPED.format(0))
    assert dev.running_when_ended == ("the BLE keyboard",)
    _fed(dev, KEYBOARD_STOPPED)
    assert dev.running_when_ended == ()


def test_a_start_said_after_the_connection_came_back_is_of_this_connection():
    dev = _fed(_ended_running("the evil portal"), KEYBOARD_UP)
    assert (dev.seen_running, dev.running_when_ended) == (("the BLE keyboard",),
                                                          ("the evil portal",))


# lxveos_cli.c:2947-2948, logged by ESP-IDF at info, coloured or not.
STARTED = "I (412) lxveos_cli: LxveOS ready on 'bare_esp32_headless' (ui: headless, boot #7)."
STARTED_COLOURED = "\x1b[0;32m" + STARTED + "\x1b[0m"


def test_the_line_a_board_logs_once_a_boot_is_read_as_a_start():
    for line in (STARTED, STARTED_COLOURED, "I (5) lxveos_cli: LxveOS ready on 'x' (ui: lcd, "
                                            "boot #4294967295)."):
        assert LxveOSProtocol().parse_line(line).event_type == "board_started", line


def test_a_start_is_read_only_from_the_start_of_its_line():
    for line in (f"  {STARTED:<32} -40dB   6 WPA2_PSK aa:bb:cc:dd:ee:ff",
                 f"  user='{STARTED}' pass='x'",
                 "x " + STARTED, STARTED + " -40dB", STARTED.replace("I (", "W ("),
                 STARTED.replace("lxveos_cli", "lxveos_evilportal"),
                 STARTED.replace("boot #7", "boot #many")):
        assert LxveOSProtocol().parse_line(line).event_type != "board_started", line


def test_a_board_that_started_again_runs_nothing_and_has_said_nothing_of_its_gate():
    dev = _ended_running("the evil portal")
    _fed(dev, ARMED, KEYBOARD_UP, STARTED)
    assert (dev.seen_running, dev.running_when_ended, dev.armed_when_ended) == ((), (), False)
    assert (dev.arm_state, dev.arm_state_at, dev.arm_state_since) == ("", None, None)
