"""After the person's confirmation when one is needed, an action by number on a Marauder
board asks which network it holds at that number, in the same hold of the port as the action.

The app counts the board's list from the rows it reads, and some changes to the list show in no
row (an add that failed after its row was printed, a scan started on the board's screen, a name
over 32 bytes). ``info -a <n>`` prints the network the list holds at n. Unless the answer comes
whole and names the target's network, none of the action's lines goes. An answer that names it
is not sure, as a device nearby can write it, so it decides nothing of what the person is asked.

The boards here are the stand-ins of tests/test_target_action_run.py, read by Marauder's parser
in a real ingestor. Their answers are as the kept firmware prints them
(tests/marauder_answers.py), and they print them while the question is written, so the run's
wait is no time at all.
"""
from __future__ import annotations

import threading
import types
from contextlib import contextmanager

import pytest

from src.core import action_resolver
from src.core.action_resolver import answered, run_target_action
from src.core.broadcast import BroadcastEngine, BroadcastVerb
from src.core.deadman_auth import LIFTED_UNTYPED
from src.core.device_manager import (
    CTRL_C,
    GATE_SETTLE_SECONDS,
    MOST_PRESSES,
    NOTHING_ON_ITS_OWN,
    NotIdentified,
    Origin,
    PortGated,
)
from src.core.serial_handler import IncompleteSerialWrite
from src.models.action import ActionCategory, TargetAction
from src.models.target import Target, TargetType
from src.protocols import marauder
from tests.marauder_answers import ZEROS, answer, asked_words
from tests.support.sim_gate import PROMPT
from tests.test_target_action_run import (
    BSSID,
    DEAUTH,
    DEFAULTS,
    NEIGHBOUR,
    NO_CONFIRM,
    PMKID,
    Bench,
    Board,
    flush_failed,
    not_written,
)

CHECK = "info -a 3"
TARGET = BSSID.lower()


@pytest.fixture
def bench(monkeypatch):
    return Bench(monkeypatch)


@pytest.fixture
def slept(monkeypatch) -> list[float]:
    """How long each wait of a run for the board's answer asked for. No time passes."""
    asked: list[float] = []
    monkeypatch.setattr(action_resolver, "time",
                        types.SimpleNamespace(sleep=lambda seconds: asked.append(seconds)))
    return asked


def other_network(found: str, target: str = TARGET, port: str = "COM3") -> str:
    return (f"{port} answered {found} for network number 3; the app expected {target}. A device "
            "nearby can write such an answer. The app sent only the question info -a 3. Scan "
            "again for fresh numbers, then run the action.")


def no_answer(port: str = "COM3") -> str:
    return (f"{port} gave no whole answer to info -a 3, so the app does not know which network "
            "that number is there. A scan that runs prints its rows into the answer, and a name "
            "can break it. The app sent only that question. Stop what the board runs "
            "(stopscan), then run the action again.")


def said(port: str = "COM3", found: str = TARGET) -> str:
    return (f"The app asked {port} which network number 3 is, and it answered {found}, this "
            "network's address. A device nearby can send a name that writes that answer, so the "
            "app is not sure of it.")


def other_write(port: str = "COM3") -> str:
    return (f"Something else was written to {port} while the app waited for {CHECK}. "
            "The app sent nothing of the action. Run the action again.")


def held_after_check(port: str = "COM3") -> str:
    return (f"Another action holds {port} after the app wrote the question {CHECK}. "
            "The app sent only that question. Run the action again.")


class Printing(Board):
    """A board that prints *printed* for the question instead of its answer."""

    def __init__(self, port: str, printed=()) -> None:
        super().__init__(port)
        self.printed = list(printed)

    def _put(self, written) -> None:
        if written == CHECK:
            self.wire.append(written)
            for line in self.printed:
                self.prints(line)
            return
        super()._put(written)


class FailsTheQuestion(Board):
    """A board whose port fails the write of the question with *failure*."""

    def __init__(self, port: str, failure: Exception) -> None:
        super().__init__(port)
        self.failure = failure

    def _put(self, written) -> None:
        if written == CHECK:
            raise self.failure
        super()._put(written)


# ── the answer counts, and names the network ──────────────────────────

def test_the_board_is_asked_which_network_its_number_is_before_the_action(bench, slept):
    board = bench.plug()
    executed = bench.told("action.executed")

    run = bench.run()

    assert (run.outcome, run.written, run.lines, run.reason) == ("sent", 2, DEAUTH, said())
    assert (run.check, run.check_seen) == (CHECK, True)
    assert board.wire == [CHECK, *DEAUTH]
    assert slept == [marauder.NUMBER_CHECK_WAIT_S] == [0]
    assert [e["detail"] for e in executed] == ["select -a 3 ; attack -t deauth"]


def test_the_question_waits_as_long_as_the_firmware_says(bench, slept, monkeypatch):
    monkeypatch.setattr(marauder, "NUMBER_CHECK_WAIT_S", 1.5)
    bench.plug()

    bench.run()

    assert slept == [1.5]


def test_the_board_s_answer_is_listened_for_as_long_as_a_board_is_given_to_show_its_gate():
    # The board prints its nine lines at once. The rest of the wait is for rows that were
    # already on their way when the app wrote.
    assert marauder.NUMBER_CHECK_WAIT_S == GATE_SETTLE_SECONDS == 1.5


def test_a_run_leaves_no_listener_on_the_ingestor(bench):
    bench.plug()
    listening = list(bench.ingestor._event_observers)

    bench.run()
    bench.run(confirmed=False)

    assert bench.ingestor._event_observers == listening


def test_what_another_board_prints_is_no_answer(bench):
    # COM4 answers a question of its own about its number 3 while COM3 is asked, and its
    # answer names the target. COM3 prints nothing.
    other = bench.plug("COM4")

    class Silent(Board):
        def _put(self, written) -> None:
            if written != CHECK:
                super()._put(written)
                return
            self.wire.append(written)
            for line in answer(3, BSSID):
                other.prints(line)

    board = bench.plug(board=Silent("COM3"))
    bench.ingestor.note_command_writing("COM4", CHECK)

    run = bench.run()

    assert (run.outcome, run.reason) == ("not_sure", no_answer())
    assert board.wire == [CHECK]


def test_the_person_is_asked_before_the_board_gets_a_question(bench):
    board = bench.plug()

    run = bench.run(confirmed=False)

    assert (run.outcome, run.written, run.check) == ("needs_confirm", 0, "")
    assert run.reason == asked_words(" ; ".join(DEAUTH))
    assert board.wire == []


class SilentGate(Board):
    """A gate whose prompt passed before connection and whose wrong line gets no answer."""

    def _put(self, written):
        self.wire.append(written)


def test_an_unconfirmed_action_writes_no_line_to_a_silent_gate(bench):
    board = bench.plug(board=SilentGate("COM3"), known=False)

    run = bench.run(confirmed=False)

    assert run.outcome == "needs_confirm"
    assert board.wire == []


def test_a_yes_without_a_prior_question_on_a_disconnected_board_asks_first(bench):
    board = bench.plug()
    found = bench.found()
    board.disconnect()

    run = run_target_action(
        bench.dm, found, "COM3", "Deauth AP", lines=DEAUTH,
        origin=Origin.PERSON, confirmed=True, settings=DEFAULTS,
        asked=bench.asked, hear=bench.ingestor,
    )

    assert run.outcome == "needs_confirm"
    assert run.reason == asked_words(" ; ".join(DEAUTH))
    assert board.wire == []


def test_a_second_thread_writes_while_the_check_waits(bench, monkeypatch):
    board = bench.plug()
    acquired = []

    def during_wait(_seconds):
        def write_line():
            acquired.append(bench.dm._wires["COM3"].lock.acquire(blocking=False))
            if acquired[-1]:
                bench.dm._wires["COM3"].lock.release()
                bench.dm.send_text("COM3", "scanap", origin=Origin.PERSON)

        worker = threading.Thread(target=write_line)
        worker.start()
        worker.join()

    monkeypatch.setattr(action_resolver, "time", types.SimpleNamespace(sleep=during_wait))

    run = bench.run(settings=NO_CONFIRM)

    assert acquired == [True]
    assert board.wire == [CHECK, "scanap"]
    assert run.outcome == "not_sure"
    assert run.reason == other_write()


def test_another_action_between_the_check_and_action_gives_the_first_up(bench, monkeypatch):
    board = bench.plug()
    other = []

    def during_wait(_seconds):
        other.append(bench.run("Sniff PMKID", PMKID, confirmed=False))

    monkeypatch.setattr(action_resolver, "time", types.SimpleNamespace(sleep=during_wait))

    run = bench.run(settings=NO_CONFIRM)

    assert [item.outcome for item in other] == ["sent"]
    assert board.wire == [CHECK, *PMKID]
    assert run.outcome == "not_sure"
    assert run.reason == other_write()


def test_another_action_holds_the_port_without_writing_after_the_question(bench, monkeypatch):
    board = bench.plug()
    binding = bench.dm.bind("COM3")
    held = threading.Event()
    release = threading.Event()

    def other_action():
        with bench.dm.hold("COM3", binding):
            held.set()
            release.wait(2)

    worker = threading.Thread(target=other_action)

    def during_wait(_seconds):
        worker.start()
        assert held.wait(2)

    monkeypatch.setattr(action_resolver, "time", types.SimpleNamespace(sleep=during_wait))

    try:
        run = bench.run(settings=NO_CONFIRM)
    finally:
        release.set()
        worker.join(2)

    assert not worker.is_alive()
    assert board.wire == [CHECK]
    assert (run.outcome, run.written, run.check_seen) == ("not_sure", 0, True)
    assert run.reason == held_after_check()


def test_no_write_between_the_check_and_action_sends_as_before(bench, monkeypatch):
    board = bench.plug()
    waits = []
    monkeypatch.setattr(action_resolver, "time", types.SimpleNamespace(
        sleep=lambda seconds: waits.append(seconds)))

    run = bench.run(settings=NO_CONFIRM)

    assert waits == [0]
    assert board.wire == [CHECK, *DEAUTH]
    assert run.outcome == "sent"


def test_a_line_on_another_port_does_not_cancel_the_action(bench, monkeypatch):
    board = bench.plug()
    other = bench.plug("COM4")

    def during_wait(_seconds):
        bench.dm.send_text("COM4", "scanap", origin=Origin.PERSON)

    monkeypatch.setattr(action_resolver, "time", types.SimpleNamespace(sleep=during_wait))

    run = bench.run(settings=NO_CONFIRM)

    assert board.wire == [CHECK, *DEAUTH]
    assert other.wire == ["scanap"]
    assert run.outcome == "sent"


def test_a_nested_write_lock_does_not_hold_it_during_the_wait(bench, monkeypatch):
    board = bench.plug()
    hold = bench.dm.hold
    available = []

    @contextmanager
    def twice(port, binding, *, wait=0.0):
        with hold(port, binding, wait=wait):
            with binding.wire.lock:
                yield

    def during_wait(_seconds):
        def write_line():
            available.append(bench.dm._wires["COM3"].lock.acquire(blocking=False))
            if available[-1]:
                bench.dm._wires["COM3"].lock.release()
                bench.dm.send_text("COM3", "scanap", origin=Origin.PERSON)

        worker = threading.Thread(target=write_line)
        worker.start()
        worker.join()

    monkeypatch.setattr(bench.dm, "hold", twice)
    monkeypatch.setattr(action_resolver, "time", types.SimpleNamespace(sleep=during_wait))

    run = bench.run(settings=NO_CONFIRM)

    assert available == [True]
    assert board.wire == [CHECK, "scanap"]
    assert run.outcome == "not_sure"


def test_a_stop_during_the_check_prevents_the_action(bench, monkeypatch):
    board = bench.plug()

    def during_wait(_seconds):
        def write_stop():
            lock = bench.dm._wires["COM3"].lock
            if lock.acquire(blocking=False):
                lock.release()
                bench.dm.send_text("COM3", "stopscan", origin=Origin.PERSON)

        worker = threading.Thread(target=write_stop)
        worker.start()
        worker.join()

    monkeypatch.setattr(action_resolver, "time", types.SimpleNamespace(sleep=during_wait))

    run = bench.run(settings=NO_CONFIRM)

    assert board.wire == [CHECK, "stopscan"]
    assert run.outcome == "not_sure"
    assert run.reason == other_write()


def test_a_stop_that_may_have_gone_during_the_check_prevents_the_action(bench, monkeypatch):
    board = bench.plug()
    board.fails(1, flush_failed("stopscan"))
    failures = []

    def during_wait(_seconds):
        def try_stop():
            try:
                bench.dm.send_text("COM3", "stopscan", origin=Origin.PERSON)
            except IncompleteSerialWrite as failure:
                failures.append(failure)

        worker = threading.Thread(target=try_stop)
        worker.start()
        worker.join()

    monkeypatch.setattr(action_resolver, "time", types.SimpleNamespace(sleep=during_wait))

    run = bench.run(settings=NO_CONFIRM)

    assert len(failures) == 1
    assert board.wire == [CHECK]
    assert run.outcome == "not_sure"
    assert run.reason == other_write()


def test_a_yes_to_the_words_asked_before_the_check_runs(bench):
    board = bench.plug()
    found = bench.found()
    offered = next(action for offer in action_resolver.ActionResolver(bench.dm).offers(found)
                   for action in offer.actions if action.name == "Deauth AP")
    bench.asked.ask((found.key, "COM3", "Deauth AP"), action_resolver.ask_words(offered))

    again = run_target_action(bench.dm, found, "COM3", "Deauth AP", lines=DEAUTH,
                              origin=Origin.PERSON, confirmed=True, settings=DEFAULTS,
                              asked=bench.asked, hear=bench.ingestor)
    went = run_target_action(bench.dm, found, "COM3", "Deauth AP", lines=DEAUTH,
                             origin=Origin.PERSON, confirmed=True, settings=DEFAULTS,
                             asked=bench.asked, hear=bench.ingestor)

    assert (again.outcome, again.reason) == ("sent", said())
    assert went.outcome == "needs_confirm"
    assert board.wire == [CHECK, *DEAUTH]


def test_with_no_question_in_the_settings_a_match_sends_and_says_it_is_not_sure(bench):
    board = bench.plug()

    run = bench.run(confirmed=False, settings=NO_CONFIRM)

    assert (run.outcome, run.written, run.reason) == ("sent", 2, said())
    assert board.wire == [CHECK, *DEAUTH]


def test_a_run_nobody_was_asked_about_that_did_not_go_says_why_and_not_the_answer(bench):
    board = bench.plug()
    board.fails(2, not_written("attack -t deauth"))

    run = bench.run(confirmed=False, settings=NO_CONFIRM)

    assert (run.outcome, run.written) == ("partly", 1)
    assert run.reason == (
        "1 of 2 commands went to COM3. The next was not sent: Serial write did not complete "
        "(serial_zero_write). The rest were not sent.")
    assert board.wire == [CHECK, "select -a 3"]


def test_a_doubtful_row_is_asked_about_before_the_check_whatever_the_settings(bench):
    board = bench.plug()
    found = bench.found()
    found.extra["doubt"] = [{"reason": "broken", "numbers": [3], "names": []}]

    run = bench.run(confirmed=False, settings=NO_CONFIRM, target=found)

    assert run.outcome == "needs_confirm"
    assert run.reason.startswith("In this scan COM3 printed a line inside its list")
    assert run.reason.endswith("The board's list read at row 3: Lab")
    assert board.wire == []


def test_the_address_is_compared_whatever_case_the_pool_holds_it_in(bench):
    board = bench.plug()
    board.listed = {3: BSSID.lower()}

    assert bench.run(target=bench.found(mac=BSSID.upper())).outcome == "sent"


def test_evil_portal_asks_the_same_question_first(bench):
    board = bench.plug()
    lines = ("evilportal -c setap 3", "evilportal -c start")

    run = bench.run("Evil Portal", lines)

    assert run.outcome == "sent"
    assert board.wire == [CHECK, *lines]


def test_the_deauth_of_a_client_s_network_is_held_to_that_network(bench):
    board = bench.plug()
    client = Target(mac="02:00:00:00:00:99", target_type=TargetType.CLIENT, device_source="COM3",
                    extra={"index": 3, "ap_mac": BSSID})
    elsewhere = Target(mac="02:00:00:00:00:98", target_type=TargetType.CLIENT,
                       device_source="COM3", extra={"index": 3, "ap_mac": NEIGHBOUR})

    went = bench.run("Deauth Client's AP", target=client)
    refused = bench.run("Deauth Client's AP", target=elsewhere)

    assert went.outcome == "sent"
    assert (refused.outcome, refused.reason) == ("not_sure",
                                                 other_network(TARGET, NEIGHBOUR.lower()))
    assert board.wire == [CHECK, *DEAUTH, CHECK]


# ── the answer names another network, or none counts ──────────────────

def test_a_board_that_names_another_network_at_the_number_gets_no_action(bench):
    board = bench.plug()
    board.listed = {3: NEIGHBOUR}
    executed = bench.told("action.executed")

    run = bench.run()

    assert (run.outcome, run.written, run.lines, run.danger) == ("not_sure", 0, DEAUTH,
                                                                 "lab-only")
    assert run.reason == other_network(NEIGHBOUR.lower())
    assert (run.check, run.check_seen) == (CHECK, True)
    assert board.wire == [CHECK]
    assert executed == []


def test_an_other_address_message_says_what_was_seen_without_a_cause(bench):
    bench.plug(board=Printing("COM3", printed=answer(3, NEIGHBOUR)))

    run = bench.run(settings=NO_CONFIRM)

    assert run.outcome == "not_sure"
    assert TARGET in run.reason
    assert NEIGHBOUR.lower() in run.reason
    assert "A device nearby can" in run.reason
    assert "Scan again" in run.reason
    assert "The app's numbers are off" not in run.reason


@pytest.mark.parametrize("printed", [
    [],
    answer(3, BSSID)[:-1],
    answer(3, BSSID)[1:],
    answer(3, ZEROS, "", channel=0),
], ids=["nothing", "the last line missing", "no echo", "the empty entry"])
def test_no_whole_answer_from_the_board_sends_no_action(bench, printed):
    board = bench.plug(board=Printing("COM3", printed))
    executed = bench.told("action.executed")

    run = bench.run(confirmed=False, settings=NO_CONFIRM)

    assert (run.outcome, run.written, run.reason) == ("not_sure", 0, no_answer())
    assert board.wire == [CHECK]
    assert executed == []


def test_a_number_past_the_board_s_list_is_answered_with_its_empty_entry_and_no_action(bench):
    board = bench.plug()
    board.listed = {}

    run = bench.run(confirmed=False, settings=NO_CONFIRM)

    assert (run.outcome, run.reason) == ("not_sure", no_answer())
    assert board.wire == [CHECK]


def test_a_scan_row_inside_the_answer_breaks_it(bench):
    rows = answer(3, BSSID)
    row = f"-50 Ch: 6 {NEIGHBOUR} ESSID: Cafe 31 04 "
    board = bench.plug(board=Printing("COM3", [*rows[:4], row, *rows[4:]]))

    run = bench.run()

    assert (run.outcome, run.reason) == ("not_sure", no_answer())
    assert board.wire == [CHECK]


def test_a_name_that_writes_the_target_s_address_inside_the_answer_breaks_it(bench):
    # The name of network 3 holds a line end and a BSSID line of the target's, while the board
    # holds another network there. The name's line comes where the board's address should.
    rows = answer(3, NEIGHBOUR, name=f"Lab\n   BSSID: {BSSID}")
    lines = [rows[0], "   ESSID: Lab", f"   BSSID: {BSSID}", *rows[2:]]
    board = bench.plug(board=Printing("COM3", lines))

    run = bench.run()

    assert (run.outcome, run.reason) == ("not_sure", no_answer())
    assert board.wire == [CHECK]


@pytest.mark.parametrize("echo", ["#info -a 3", "> #info -a 3", "#info -a 03"])
def test_an_echo_of_the_question_nobody_wrote_after_the_answer_makes_it_not_count(bench, echo):
    board = bench.plug(board=Printing("COM3", [*answer(3, BSSID), echo]))

    run = bench.run()

    assert (run.outcome, run.reason) == ("not_sure", no_answer())
    assert board.wire == [CHECK]


def test_with_nothing_to_hear_the_board_by_no_answer_counts(bench):
    board = bench.plug()
    found = bench.found()
    bench.ask(found)

    run = run_target_action(bench.dm, found, "COM3", "Deauth AP", lines=DEAUTH,
                            origin=Origin.PERSON, confirmed=True, settings=DEFAULTS,
                            asked=bench.asked)

    assert (run.outcome, run.reason) == ("not_sure", no_answer())
    assert board.wire == [CHECK]


@pytest.mark.parametrize("heard, index, found", [
    ([("ap_info", {"index": 3, "bssid": TARGET, "channel": 6})], 3, TARGET),
    ([("ap_info", {"index": 4, "bssid": TARGET, "channel": 6})], 3, ""),
    ([("ap_info", {"index": 3, "bssid": TARGET, "channel": 6})] * 2, 3, ""),
    ([("ap_info", {"index": 3, "bssid": TARGET, "channel": 6}),
      ("ap_info", {"index": 4, "bssid": NEIGHBOUR.lower(), "channel": 6})], 3, TARGET),
    ([("ap_info", {"index": 3, "bssid": ZEROS, "channel": 0})], 3, ""),
    ([("ap_info", {"index": 3, "bssid": "", "channel": 0})], 3, ""),
    ([("ap_info", {"index": 3, "bssid": "00:00:00:00:00:01", "channel": 1})], 3,
     "00:00:00:00:00:01"),
    ([("ap_info_not_sure", {"index": 3}),
      ("ap_info", {"index": 3, "bssid": TARGET, "channel": 6})], 3, ""),
    ([("ap_info", {"index": 3, "bssid": TARGET, "channel": 6}),
      ("ap_info_not_sure", {"index": 5, "also": 3})], 3, ""),
    ([("ap_info", {"index": 3, "bssid": TARGET, "channel": 6}),
      ("ap_info_not_sure", {})], 3, ""),
    ([("ap_info", {"index": 3, "bssid": TARGET, "channel": 6}),
      ("ap_info_not_sure", {"index": 5})], 3, TARGET),
    ([("ap_info", {"index": 3, "bssid": TARGET, "channel": 6}),
      ("info", {"message": "x"})], 3, TARGET),
    # A row of a running scan, or a station of the network, carries the number too.
    ([("ap_info", {"index": 3, "bssid": TARGET, "channel": 6}),
      ("ap_found", {"index": 3, "bssid": NEIGHBOUR.lower(), "ssid": "Cafe"}),
      ("client_found", {"index": 3, "client_mac": "02:00:00:00:00:99", "ap_mac": TARGET})],
     3, TARGET),
    ([], 3, ""),
], ids=["one", "another number", "two", "one and another number's", "zeros", "empty",
        "not all zeros", "doubt before", "doubt as also", "doubt of no number",
        "doubt of another number", "plain output", "a row and a station of the number",
        "none"])
def test_an_answer_counts_only_whole_alone_and_with_an_address(heard, index, found):
    assert answered(heard, index) == found


# ── what the question is held to, as every line ───────────────────────

def test_a_board_at_its_gate_is_written_no_question(bench):
    board = bench.plug()
    board.prints(PROMPT)

    run = bench.run()

    assert (run.outcome, run.written, run.check) == ("refused", 0, "")
    assert run.reason == str(PortGated("COM3"))
    assert board.wire == []


def test_the_question_goes_as_whoever_decided_the_action(bench):
    board = bench.plug(known=False)

    run = bench.run(origin=Origin.AUTOMATIC)

    assert (run.outcome, run.reason, run.check) == ("refused", str(NotIdentified("COM3")), "")
    assert board.wire == []


def test_a_gate_that_lifted_with_nothing_typed_gets_no_question_the_app_decided(bench):
    board = bench.plug()
    board.prints(PROMPT)
    board.prints("Scanning for APs and Stations. Stop with stopscan")
    watch = bench.dm._wires["COM3"].watch
    assert (watch.lifted_untyped, watch.notice) == (True, LIFTED_UNTYPED.format(port="COM3"))

    automatic = bench.run(origin=Origin.AUTOMATIC)
    person = bench.run()

    assert (automatic.outcome, automatic.reason) == (
        "refused", NOTHING_ON_ITS_OWN.format(port="COM3"))
    assert person.outcome == "sent"
    assert board.wire == [CHECK, *DEAUTH]


def test_a_port_another_run_holds_gets_no_question(bench):
    board = bench.plug()
    with bench.dm.hold("COM3", bench.dm.bind("COM3")):
        run = bench.run()

    assert (run.outcome, run.check) == ("busy", "")
    assert board.wire == []


def test_a_board_whose_link_is_gone_is_asked_nothing(bench, slept):
    board = bench.plug()
    board.disconnect()

    run = bench.run()

    assert (run.outcome, run.check) == ("refused", "")
    assert (board.wire, slept) == ([], [])


def test_a_run_nobody_has_to_be_asked_about_is_told_why_the_board_cannot_be_asked(bench):
    board = bench.plug()
    with bench.dm.hold("COM3", bench.dm.bind("COM3")):
        held = bench.run(confirmed=False, settings=NO_CONFIRM)
    board.disconnect()
    safe = bench.run("Sniff PMKID", PMKID, confirmed=False)
    unlinked = bench.run(confirmed=False, settings=NO_CONFIRM)

    assert (held.outcome, held.reason) == ("busy",
                                           "COM3 is running another action. Nothing was sent.")
    for run in (safe, unlinked):
        assert (run.outcome, run.reason) == ("refused",
                                             "COM3 has no live connection. Nothing was sent.")
    assert board.wire == []


def test_a_line_the_app_never_sends_refuses_the_run_before_the_question(bench, monkeypatch,
                                                                         slept):
    table = types.SimpleNamespace(
        TARGET_ACTIONS={TargetType.AP: [TargetAction(
            "Stop and mark", "select -a {index}", "Stop what runs, then mark this network",
            ActionCategory.UTILITY, pre_commands=[CTRL_C * (MOST_PRESSES + 1)])]},
        NUMBER_CHECK="info -a {index}", NUMBER_CHECK_WAIT_S=0)
    monkeypatch.setattr(action_resolver, "get_protocol_module", lambda name: table)
    board = bench.plug()

    run = bench.run("Stop and mark", (CTRL_C * (MOST_PRESSES + 1), "select -a 3"),
                    confirmed=False)

    assert (run.outcome, run.check) == ("refused", "")
    assert run.reason == (f"COM3 is not sent {MOST_PRESSES + 1} presses of Ctrl+C in one write. "
                          f"One write carries 1 to {MOST_PRESSES}. Nothing was sent.")
    assert (board.wire, slept) == ([], [])


def test_a_question_the_port_took_none_of_is_a_refusal_in_its_own_words(bench, slept):
    board = bench.plug(board=FailsTheQuestion("COM3", not_written(CHECK)))

    run = bench.run()

    assert (run.outcome, run.reason, run.check) == (
        "refused", "Serial write did not complete (serial_zero_write)", "")
    assert (board.wire, slept) == ([], [])


@pytest.mark.parametrize("failure, words", [
    (flush_failed(CHECK), "Serial write did not complete (serial_flush_error)"),
    # Words of the system's own, which end with a period.
    (OSError(22, "The device does not recognize the command."),
     "[Errno 22] The device does not recognize the command"),
], ids=["a flush", "the system's words"])
def test_a_question_that_may_have_gone_is_said_to_be_not_known_and_sends_no_action(
        bench, slept, failure, words):
    board = bench.plug(board=FailsTheQuestion("COM3", failure))
    executed = bench.told("action.executed")

    run = bench.run()

    assert (run.outcome, run.written, run.check, run.check_seen) == ("not_sure", 0, CHECK, False)
    assert run.reason == (
        f"The app cannot tell whether the question info -a 3 reached COM3: {words}. It sent "
        "nothing of the action. Run the action again.")
    assert (board.wire, slept, executed) == ([], [], [])


def test_a_yes_whose_action_was_refused_after_the_question_still_stands(bench):
    board = bench.plug()
    board.fails(1, not_written("select -a 3"))
    found = bench.found()
    refused = bench.run(target=found)

    went = run_target_action(bench.dm, found, "COM3", "Deauth AP", lines=DEAUTH,
                             origin=Origin.PERSON, confirmed=True, settings=DEFAULTS,
                             asked=bench.asked, hear=bench.ingestor)

    assert (refused.outcome, refused.check) == ("refused", CHECK)
    assert went.outcome == "sent"
    assert board.wire == [CHECK, CHECK, *DEAUTH]


def test_a_yes_whose_action_went_is_taken(bench):
    board = bench.plug()
    found = bench.found()
    bench.run(target=found)

    again = run_target_action(bench.dm, found, "COM3", "Deauth AP", lines=DEAUTH,
                              origin=Origin.PERSON, confirmed=True, settings=DEFAULTS,
                              asked=bench.asked, hear=bench.ingestor)

    assert again.outcome == "needs_confirm"
    assert board.wire == [CHECK, *DEAUTH]


def test_the_port_is_let_go_after_a_run_that_was_not_sure(bench):
    board = bench.plug()
    board.listed = {3: NEIGHBOUR}
    assert bench.run().outcome == "not_sure"
    board.listed = {3: BSSID}

    assert bench.run().outcome == "sent"


# ── what asks no question ─────────────────────────────────────────────

def test_an_action_that_uses_no_number_asks_no_question_and_waits_for_nothing(bench, slept):
    board = bench.plug()

    run = bench.run("Sniff PMKID", PMKID, confirmed=False)

    assert (run.outcome, run.check) == ("sent", "")
    assert (board.wire, slept) == (list(PMKID), [])


def test_a_firmware_with_no_question_runs_its_action_by_number_as_before(bench, slept):
    board = bench.plug(firmware="ghost_esp")

    run = bench.run(lines=("select -a 3", "attack -d"))

    assert (run.outcome, run.check) == ("sent", "")
    assert (board.wire, slept) == (["select -a 3", "attack -d"], [])


def test_stop_all_sends_no_question_and_waits_for_nothing(bench, slept):
    board = bench.plug()
    bench.found()
    engine = BroadcastEngine(bench.dm, bench.bus)

    engine.dispatch(engine.plan(BroadcastVerb.STOP_ALL), confirmed=False, origin=Origin.PERSON)

    assert (board.wire, slept) == (["stopscan"], [])
