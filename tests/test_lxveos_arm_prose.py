"""What LxveOS prints about its arm gate with the bridge off, read as the board's arm state.

Every line here is the firmware's own, character for character, dash included (U+2014):
``components/lxveos_cli/src/lxveos_cli.c`` and ``components/lxveos_arm/src/lxveos_arm.c``.
A line is read only whole and as the firmware prints it: the board also prints names other
people choose, and those can hold the same words.
"""
from __future__ import annotations

import pytest

from src.core.target_ingest import TargetIngestor
from src.models.device import Device
from src.protocols import lxveos
from src.protocols.lxveos import LxveOSProtocol

# lxveos_cli.c:1934  printf("disarmed — state SAFE. Offensive TX not permitted.\n");
DISARMED = "disarmed — state SAFE. Offensive TX not permitted."
# lxveos_arm.c:99  ESP_LOGW(TAG, "disarmed"); with TAG "lxveos_arm" (:14)
DISARMED_LOG = "W (48211) lxveos_arm: disarmed"
# lxveos_cli.c:1891
#   printf("ARMED — offensive-TX ops permitted until 'disarm' or inactivity timeout.\n");
ARMED = "ARMED — offensive-TX ops permitted until 'disarm' or inactivity timeout."
# lxveos_cli.c:1904
#   printf("already ARMED — offensive TX permitted. Run 'disarm' to return to SAFE "
#          "(also auto-disarms after inactivity).\n");
ALREADY_ARMED = ("already ARMED — offensive TX permitted. Run 'disarm' to return to SAFE "
                 "(also auto-disarms after inactivity).")
# lxveos_arm.c:92  ESP_LOGW(TAG, "ARMED — offensive TX permitted until disarm/timeout");
ARMED_LOG = "W (51002) lxveos_arm: ARMED — offensive TX permitted until disarm/timeout"
# lxveos_cli.c:1893  printf("arm confirm failed (%s) — state now %s. Re-run 'arm' to start over.\n",
FAILED = "arm confirm failed ({}) — state now {}. Re-run 'arm' to start over."
# lxveos_cli.c:1918  printf("arm requested. Confirm within %us:  arm %u\n", win, (unsigned)token);
REQUESTED = "arm requested. Confirm within 30s:  arm 3735928559"
# lxveos_cli.c:1881  printf("arm state: %s\n", lxveos_arm_state_name(lxveos_arm_state()));
ASKED = "arm state: {}"
# lxveos_cli.c:1872
#   printf("offensive TX is compiled OUT of this build (LXVEOS_TX_DISABLE set)"
#          " — nothing to arm.\n");   (one string in the source, cut here at 100 columns)
COMPILED_OUT = ("offensive TX is compiled OUT of this build (LXVEOS_TX_DISABLE set) "
                "— nothing to arm.")
# lxveos_cli.c:2000
#   printf("offensive TX not permitted — run 'arm' first (this is an offensive-TX op).\n");
NOT_PERMITTED = "offensive TX not permitted — run 'arm' first (this is an offensive-TX op)."
# lxveos_cli.c:2924  .help = "Hard-disarm: return to SAFE (offensive TX not permitted)"
DISARM_HELP = "Hard-disarm: return to SAFE (offensive TX not permitted)"


def _arm_state(line: str):
    ev = LxveOSProtocol().parse_line(line)
    return ev.data["state"] if ev.event_type == "arm_state" else None


def test_the_disarm_reply_reads_safe():
    assert _arm_state(DISARMED) == "safe"


def test_the_gate_log_line_of_a_disarm_reads_safe():
    assert _arm_state(DISARMED_LOG) == "safe"
    # ESP-IDF colours a warning when its build asks for colours.
    assert _arm_state("\x1b[0;33mW (48211) lxveos_arm: disarmed\x1b[0m") == "safe"


def test_disarmed_is_read_only_as_a_word_of_its_own_in_small_letters():
    for line in ("DISARMED", "Disarmed", "undisarmed", "disarmedness"):
        assert _arm_state(line) is None, line


def test_state_now_is_read_only_after_a_failed_confirm():
    for line in ("state now armed", "arm failed — state now armed",
                 "confirm failed — state now armed"):
        assert _arm_state(line) is None, line


def test_arm_on_an_armed_board_reads_armed_though_it_names_disarm():
    assert _arm_state(ALREADY_ARMED) == "armed"


def test_the_gate_log_line_of_an_arm_reads_armed():
    assert _arm_state(ARMED_LOG) == "armed"


def test_a_refused_attack_says_nothing_of_the_arm_state():
    assert _arm_state(NOT_PERMITTED) is None


def test_a_wrong_code_reads_the_state_the_board_names():
    assert _arm_state(FAILED.format("ESP_ERR_INVALID_ARG", "safe")) == "safe"
    assert _arm_state(FAILED.format("ESP_ERR_INVALID_STATE", "armed")) == "armed"


def test_a_failed_confirm_is_read_whatever_dash_arrived():
    for dash in ("-", "â€”", "�", ""):
        assert _arm_state(f"arm confirm failed (ESP_ERR_TIMEOUT) {dash} state now safe. "
                          "Re-run 'arm' to start over.") == "safe"


def test_a_failed_confirm_names_only_a_state_the_firmware_has():
    # lxveos_arm.c:38-45: lxveos_arm_state_name gives "safe", "pending", "armed" or "?".
    assert _arm_state(FAILED.format("ESP_ERR_TIMEOUT", "zzz")) is None
    assert _arm_state(FAILED.format("ESP_ERR_TIMEOUT", "pending")) == "pending"


def test_the_help_line_of_disarm_says_nothing_of_the_arm_state():
    assert _arm_state(DISARM_HELP) is None
    assert _arm_state("disarm") is None


def test_a_word_or_a_single_blank_in_place_of_the_dash_is_not_the_firmwares_line():
    assert _arm_state("disarmed then state SAFE. Offensive TX not permitted.") is None
    assert _arm_state("disarmed state SAFE. Offensive TX not permitted.") is None


def test_a_disarm_in_other_letters_is_not_the_firmwares_line():
    assert _arm_state("Disarmed — state SAFE. Offensive TX not permitted.") is None
    assert _arm_state("DISARMED — STATE SAFE. OFFENSIVE TX NOT PERMITTED.") is None


def test_only_the_gates_own_warning_is_its_log_line():
    assert _arm_state("I (48211) lxveos_arm: disarmed") is None
    assert _arm_state("W (48211) lxveos_evilportal: disarmed") is None


def test_a_code_longer_than_20_digits_is_not_read():
    assert _arm_state("arm requested. Confirm within 30s:  arm " + "9" * 21) is None


def test_a_gate_line_with_more_after_it_is_not_the_gates():
    for line in (DISARMED, DISARMED_LOG, ARMED, ALREADY_ARMED, ARMED_LOG, REQUESTED,
                 ASKED.format("armed"), COMPILED_OUT, FAILED.format("ESP_ERR_TIMEOUT", "safe")):
        assert _arm_state(line + "   -40dB   6 WPA2_PSK aa:bb:cc:dd:ee:ff") is None, line
        assert _arm_state("x " + line) is None, line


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


class _Still:
    """The clock the board's parser reads, handed in. It moves only when a test moves it."""

    def __init__(self) -> None:
        self.now = 100.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def board_time(monkeypatch):
    clock = _Still()
    monkeypatch.setattr(lxveos, "time", clock)
    return clock


class Asked(str):
    """A line the app writes to the board, in the lines a test feeds."""


#: Time passes, longer than the app waits for an answer.
LATER = object()


def _fed(dev: Device, *lines) -> Device:
    """*dev*'s board, on a connection of its own, after *lines*: each is a line it printed, a
    line the app asked it (:class:`Asked`), or ``LATER``."""
    ingest = TargetIngestor(pool=_Pool(), devices=_Devices({dev.port: dev}))
    conn = _Conn(dev.port)
    ingest.attach(conn, LxveOSProtocol())
    for line in lines:
        if line is LATER:
            lxveos.time.now += lxveos.ANSWER_WAIT_S + 1.0
        elif isinstance(line, Asked):
            ingest.note_command_writing(dev.port, line)
        else:
            conn.feed(line)
    return dev


def _board_after(*lines) -> Device:
    return _fed(Device(port="COM23", firmware="lxveos"), *lines)


def test_an_armed_board_that_prints_its_disarm_reads_safe():
    assert _board_after(ARMED).arm_state == "armed"
    assert _board_after(ARMED, Asked("disarm"), DISARMED).arm_state == "safe"


def test_a_board_that_dropped_a_late_code_reads_safe_and_when():
    dev = _board_after(Asked("arm"), REQUESTED)
    assert dev.arm_state == "pending"
    asked_at = dev.arm_state_at
    dev = _board_after(Asked("arm"), REQUESTED, Asked("arm 5"),
                       FAILED.format("ESP_ERR_TIMEOUT", "safe"))
    assert dev.arm_state == "safe" and dev.arm_state_at is not None
    assert dev.arm_state_at >= asked_at


def test_a_failed_confirm_of_another_command_changes_nothing():
    dev = _board_after(Asked("arm"), REQUESTED,
                       "disarm confirm failed (ESP_ERR_TIMEOUT) — state now safe. "
                       "Re-run 'arm' to start over.")
    assert dev.arm_state == "pending"
    dev = _board_after(Asked("arm"), REQUESTED,
                       "Arm confirm failed (ESP_ERR_TIMEOUT) — state now safe. "
                       "Re-run 'arm' to start over.")
    assert dev.arm_state == "pending"


# The lines of the firmware that carry text other people choose (lxveos_cli.c):
#   :474  scan:   printf("  %-32s %4ddB %3u %-8s %02x:%02x:%02x:%02x:%02x:%02x\n", ssid, ...)
#   :777  probes: printf("  "); the probed name, control bytes as '.', padded to 32 (:780-786);
#   :787          printf(" %5u %4ddB\n", (unsigned)pr[i].count, pr[i].rssi)
#   :2007 karma:  printf("karma AP up as \"%s\" — captive login at http://192.168.4.1/ (armed)\n",
#                        chosen)
#   :2027 portal: printf("evil-portal up: OPEN AP \"%s\" — captive login at http://192.168.4.1/
#                        (armed)\n", ssid) with two blanks before "(armed)"
#   :1944 creds:  printf("  user='%s' pass='%s'\n", user, pass)
def _carrying(words: str) -> tuple:
    return (
        f"  {words:<32} -40dB   6 WPA2_PSK aa:bb:cc:dd:ee:ff",
        f"  {words:<32}     3  -61dB",
        f'karma AP up as "{words}" — captive login at http://192.168.4.1/ (armed)',
        f'evil-portal up: OPEN AP "{words}" — captive login at http://192.168.4.1/  (armed)',
        f"  user='{words}' pass='hunter2'",
        f"  user='guest' pass='{words}'",
    )


_WORDS = (
    "disarmed", DISARMED, DISARMED_LOG, "ARMED", ARMED, ALREADY_ARMED, ARMED_LOG, REQUESTED,
    ASKED.format("safe"), ASKED.format("armed"), COMPILED_OUT,
    FAILED.format("ESP_ERR_TIMEOUT", "safe"), FAILED.format("ESP_ERR_TIMEOUT", "armed"),
    "arm confirm failed state now safe", "arm confirm failed state now armed",
    "arm confirm failed state now zzz",
)


@pytest.mark.parametrize("words", _WORDS)
def test_words_in_a_name_others_chose_leave_an_armed_board_armed(words):
    for line in _carrying(words):
        assert _board_after(ARMED, line).arm_state == "armed", line


@pytest.mark.parametrize("words", _WORDS)
def test_words_in_a_name_others_chose_leave_a_safe_board_safe(words):
    for line in _carrying(words):
        assert _board_after(Asked("disarm"), DISARMED, LATER, line).arm_state == "safe", line


# -- what the app asked ------------------------------------------------------------------------

STATUS = ("LXVEOS/1 status board=bare_esp32_headless chip=esp32 ui=headless fw=0.1.0-m0 "
          "panel=none caps=0x007 ops=12/3/6 heap=184988 arm=safe tx=1")


def _answer(parser, line):
    return parser.parse_line(line).data.get("answer", "unasked")


@pytest.mark.parametrize("asked", ["arm", "arm 5", "arm status", "disarm", "status"])
def test_a_word_about_the_gate_within_the_wait_of_a_question_about_it_is_an_answer(asked):
    for line in (DISARMED, ASKED.format("safe"), "LXVEOS/1 arm state=safe", STATUS, ARMED):
        parser = LxveOSProtocol()
        parser.note_command(asked)
        assert _answer(parser, line) == {}, line


def test_a_word_about_the_gate_after_the_wait_is_no_answer(board_time):
    parser = LxveOSProtocol()
    parser.note_command("disarm")
    board_time.now += lxveos.ANSWER_WAIT_S
    assert _answer(parser, DISARMED) == {}
    board_time.now += 0.01
    assert _answer(parser, DISARMED) == "unasked"


@pytest.mark.parametrize("sent", ["scan", "evilportal stop", "info", "Disarm", "armed", ""])
def test_a_line_that_asks_nothing_of_the_gate_makes_no_answer(sent):
    parser = LxveOSProtocol()
    parser.note_command(sent)
    assert _answer(parser, DISARMED) == "unasked"
    assert _answer(parser, STATUS) == "unasked"


def test_a_question_that_was_not_written_after_all_makes_no_answer():
    parser = LxveOSProtocol()
    parser.note_command("arm status")
    parser.note_command("disarm")
    parser.forget_command("disarm")
    assert _answer(parser, DISARMED) == {}, "the status asked before is still waiting"
    parser.forget_command("arm status")
    assert _answer(parser, DISARMED) == "unasked"


def test_a_line_about_something_else_carries_no_answer():
    parser = LxveOSProtocol()
    parser.note_command("arm status")
    for line in ("LXVEOS/1 ap bssid=de:ad:be:ef:00:01 ssid=4d794e6574 ch=6 rssi=-42 auth=wpa2",
                 "fw    : LxveOS 0.1.0-m0", NOT_PERMITTED):
        ev = parser.parse_line(line)
        assert ev is None or "answer" not in ev.data, line
