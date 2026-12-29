from __future__ import annotations

import pytest

from src.core import safety
from src.protocols import PROTOCOLS, get_protocol

#: Catalog entries a board-independent check can miss.
MISSED = (("bluestress", "start"), ("ghost-esp", "SINKHOLE START"),
          ("bruce", "help; factory_reset"))

#: Every registered firmware with a catalog of its own.
FIRMWARES = sorted(name for name in PROTOCOLS if name not in ("generic", "raw"))


@pytest.fixture(autouse=True)
def _default_settings(monkeypatch):
    """Settings as a fresh install has them: a dangerous command is asked about."""
    import src.config.settings as settings

    monkeypatch.setattr(settings, "load_settings", lambda: {})


def _no_arg_names(firmware):
    """The catalog entries of *firmware* that take no value."""
    return [ci for ci in get_protocol(firmware).get_commands()
            if not any(ch in ci.name for ch in "<>[]")]


def test_the_old_reading_alone_misses_what_the_one_reading_finds():
    for firmware, line in MISSED:
        info = get_protocol(firmware).command_info(line)
        assert safety.classify(line, info) == "", line
        assert safety.command_danger(line, firmware) != "", line


def test_target_action_question_takes_the_words_of_the_board_it_writes_to():
    """Two boards offer identical actions. Only the board with a warning about its network number
    should show one.
    """
    from src.core.action_resolver import OfferedAction, PortActions, ask_words_without_check
    from src.models.action import ActionCategory

    lines = ("select -a 0", "attack -t deauth")

    def offered(note):
        return OfferedAction(name="Deauth AP", category=ActionCategory.ATTACK, description="",
                             lines=lines, danger=safety.LAB_ONLY, needs_argument=False,
                             uses_index=True, chain_events=(), doubt="", note=note,
                             names=(), check="")

    offers = [PortActions("COM4", "bw16", (offered("COM4 acts on its own row 0."),)),
              PortActions("COM3", "marauder", (offered(""),))]
    words = ask_words_without_check(offers, "COM3", "Deauth AP", lines, safety.LAB_ONLY, {})
    assert words == safety.lab_only_warning_text("select -a 0 ; attack -t deauth",
                                                 safety.LAB_ONLY)


#: What ask_words_without_check says in place of the note that the board is asked its number first.
NOT_ASKED = ("This window does not ask the board which network the number stands for now "
             "before it sends the action.")


def test_target_action_question_says_the_window_does_not_ask_the_board_its_number():
    """Replace the lookup note only for an action that has a lookup to skip. Preserve other board
    notes.
    """
    from src.core.action_resolver import OfferedAction, PortActions, ask_words_without_check
    from src.models.action import ActionCategory

    lines = ("select -a 0", "attack -t deauth")
    note = "The board acts on its own number 0. The app asks it first."
    warning = safety.lab_only_warning_text("select -a 0 ; attack -t deauth", safety.LAB_ONLY)
    read = "The board's list read at row 0: Lab"

    def words(check):
        offered = OfferedAction(name="Deauth AP", category=ActionCategory.ATTACK, description="",
                                lines=lines, danger=safety.LAB_ONLY, needs_argument=False,
                                uses_index=True, chain_events=(), doubt="", note=note,
                                names=((0, "Lab"),), check=check)
        return ask_words_without_check([PortActions("COM3", "marauder", (offered,))], "COM3",
                                       "Deauth AP", lines, safety.LAB_ONLY, {})

    assert words("info -a 0") == "\n\n".join((NOT_ASKED, warning, read))
    assert words("") == "\n\n".join((note, warning, read))


def _safety(monkeypatch, confirm=True, suppress=False, acknowledged=True):
    """Settings as a person set them: the two Safety switches and the one-time notice."""
    import src.config.settings as settings

    state = {"_disclaimer_ack": acknowledged,
             "safety": {"confirm_dangerous": confirm, "suppress_all_warnings": suppress}}
    monkeypatch.setattr(settings, "load_settings", lambda: state)


def test_the_workspace_terminal_and_console_ask_exactly_what_the_typed_route_asks(monkeypatch,
                                                                                  tmp_path):
    """The dock's terminal and Operate / Console read each line with the typed route's own
    reading and send it with the command of that reading. With the questions on, a line is
    reviewed exactly when the route asks; with them off, a line the app labels still needs the
    decision of its review.
    The board gets exactly the line."""
    from src.ui.web.workspace.handlers.wire_console import CONSOLE
    from src.ui.web.workspace.handlers.wire_terminal import TERMINAL
    from tests.workspace.test_wire_terminal import Desk

    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    tick = [0.0]

    def clock():
        tick[0] += 1.0
        return tick[0]

    apps: list = []
    judged: set = set()
    reviewed_at: dict[str, set] = {}
    wrong = []
    desks = []
    try:
        for firmware in FIRMWARES:
            desk = Desk(monkeypatch, apps)
            desks.append(desk)
            conn = desk.board("COM3", firmware)
            desk.start(clock=clock)
            lines = [ci.name for ci in _no_arg_names(firmware) if ci.name.strip()]
            lines += [line for name, line in MISSED if name == firmware]
            for line in lines:
                for mode in ("on", "off"):
                    _safety(monkeypatch, suppress=mode == "off")
                    conn.wire.clear()
                    route = desk.client.post("/api/command", headers=desk.headers,
                                             json={"port": "COM3", "command": line})
                    asks = route.status_code == 403 and route.get_json().get("needs_confirm") is True
                    danger = route.get_json().get("danger", "") if asks else ""
                    if mode == "on" and asks:
                        judged.add((firmware, line))
                    for door, ids in (("terminal", TERMINAL), ("console", CONSOLE)):
                        conn.wire.clear()
                        desk.open_page(desk.page)
                        reading = desk.ask(ids["read"], port="COM3", command=line)().get_json()
                        reading = reading["result"]
                        post = desk.ask(reading["send"]["id"], port="COM3", command=line)
                        first = post()
                        reviewed = first.status_code == 428
                        sent = post(first.get_json()["decision"]) if reviewed else first
                        if reviewed and mode == "on":
                            reviewed_at.setdefault(door, set()).add((firmware, line))
                        expect = asks if mode == "on" else reading["send"]["id"] != ids[()]
                        if (reviewed != expect or reading["asks"] != asks
                                or (asks and reading["danger"] != danger)
                                or sent.status_code != 200
                                or conn.wire != [line + conn.line_ending]):
                            wrong.append((door, mode, firmware, line, asks, reviewed,
                                          sent.status_code, list(conn.wire)))
    finally:
        for desk in desks:
            if desk.hub is not None:
                desk.hub.close()
        for app in apps:
            app.extensions["cc_begin_close"]()
        for app in apps:
            app.extensions["cc_finish_close"]()
    assert wrong == []
    assert judged
    assert reviewed_at == {"terminal": judged, "console": judged}
