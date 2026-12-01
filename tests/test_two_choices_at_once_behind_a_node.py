"""Two people, or two tabs, name the firmware behind the same LxveNode at once. Whichever comes
last is the choice, and the far board's parser is that firmware's: never the one choice kept
while the other's parser reads the lines."""
from __future__ import annotations

import threading

import pytest

pytest.importorskip("flask")

import src.protocols as protocols
from tests.test_relayed_firmware import ws  # noqa: F401
from tests.test_web_target_actions import _creds, safety_settings  # noqa: F401


class Watched:
    """The hub's lock, which says when a second caller comes to it while it is held."""

    def __init__(self, lock, contended: threading.Event):
        self._lock, self._contended = lock, contended

    def __enter__(self):
        if self._lock.locked():
            self._contended.set()
        return self._lock.__enter__()

    def __exit__(self, *exc):
        return self._lock.__exit__(*exc)


def test_two_choices_at_once_leave_the_parser_and_the_choice_agreeing(ws, monkeypatch):  # noqa: F811
    node, _conn = ws.node()
    parser = ws.hub.ingestor.parser_for("COM9")
    inside, release, moved_on = threading.Event(), threading.Event(), threading.Event()
    real = protocols.get_protocol

    def slow(name):
        # The parser of the first choice takes its time to be made.
        if name == "lxveos":
            inside.set()
            release.wait(60)
        return real(name)

    monkeypatch.setattr(protocols, "get_protocol", slow)
    monkeypatch.setattr(ws.hub, "_relay_lock",
                        Watched(getattr(ws.hub, "_relay_lock", threading.Lock()), moved_on),
                        raising=False)

    def choose(name):
        ws.hub.set_relayed_firmware("COM9", name)
        moved_on.set()

    first = threading.Thread(target=choose, args=("lxveos",))
    first.start()
    assert inside.wait(60)
    second = threading.Thread(target=choose, args=("marauder",))
    second.start()
    # The second choice has ended, or waits for the first: either way the first goes on now.
    assert moved_on.wait(60)
    release.set()
    for thread in (first, second):
        thread.join(60)
        assert not thread.is_alive()

    assert node.relayed_firmware == parser.target_protocol_name == "marauder"
    assert parser._target_proto.protocol_name == "marauder"
