"""A pass is good for one entry, at the door and the target it was made for, while its work holds
what it writes to. Whatever else a door is handed is refused, and a refusal spends nothing.
"""
from __future__ import annotations

import copy
import gc
import pickle
import threading
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import FrozenInstanceError
from itertools import combinations

import pytest

from src.core import admission, tool_process
from src.core.admission import Admitted, Check, Door, Entry, NotAdmitted, Staged, enter

PORT = "COM7"
ARGV = ("esptool", "--port", PORT, "write_flash", "0x10000", "app.bin")
APP = Staged("C:/work/app.bin", "ab" * 32)


def a_mark() -> tool_process.WriteMark:
    return tool_process._write_mark(f"flash on {PORT}", lambda: True)


def a_pass(door: Door = Door.TOOL, **changed) -> Admitted:
    made = {"target": PORT, "live": lambda: True, "mark": a_mark(),
            "argv": ARGV if door is Door.TOOL else ()}
    return admission._admit(door=door, **{**made, **changed})


def refusal(given, door=Door.TOOL, target=PORT) -> NotAdmitted:
    with pytest.raises(NotAdmitted) as refused:
        enter(given, door, target)
    return refused.value


@pytest.mark.parametrize("door", Door)
def test_a_door_is_given_what_its_pass_was_made_with(door):
    mark, folder = a_mark(), object()
    given = a_pass(door, mark=mark, files={"app": APP}, folder=folder)

    entry = enter(given, door, PORT)

    assert isinstance(entry, Entry)
    assert entry.mark is mark and entry.folder is folder
    assert entry.argv == (ARGV if door is Door.TOOL else ())
    assert entry.files == {"app": APP}


@pytest.mark.parametrize("make", [
    lambda given: Admitted(),
    lambda given: Admitted(given),
    copy.copy,
    copy.deepcopy,
    *(lambda given, protocol=protocol: pickle.loads(pickle.dumps(given, protocol))
      for protocol in range(pickle.HIGHEST_PROTOCOL + 1)),
], ids=["by hand", "of another", "copy", "deepcopy",
        *(f"pickle {protocol}" for protocol in range(pickle.HIGHEST_PROTOCOL + 1))])
def test_a_pass_cannot_be_made_by_hand_or_made_twice(make):
    given = a_pass()

    with pytest.raises(TypeError):
        make(given)

    assert enter(given, Door.TOOL, PORT).argv == ARGV


class OfASubclass(Admitted):
    __slots__ = ()

    def __new__(cls):
        return object.__new__(cls)


def with_its_class_set(given):
    made = OfASubclass()
    made.__class__ = Admitted
    return made


def says_it_is_one(given):
    class Lookalike:
        __class__ = Admitted

    assert isinstance(Lookalike(), Admitted)
    return Lookalike()


def says_it_equals_one(given):
    class Lookalike(OfASubclass):
        def __hash__(self):
            return hash(given)

        def __eq__(self, other):
            return True

    return Lookalike()


@pytest.mark.parametrize("make", [
    lambda given: object.__new__(Admitted),
    lambda given: OfASubclass(),
    with_its_class_set,
    says_it_is_one,
    says_it_equals_one,
    lambda given: a_mark(),
    lambda given: "C:/work/app.bin",
    lambda given: None,
], ids=["past the constructor", "of a subclass", "its class set", "says it is one",
        "says it equals one", "a mark", "a path", "nothing"])
def test_what_is_no_pass_is_refused(make):
    given = a_pass()

    assert refusal(make(given)).check is Check.MAKER

    assert enter(given, Door.TOOL, PORT).argv == ARGV


def test_a_second_entry_is_refused():
    given = a_pass()
    enter(given, Door.TOOL, PORT)

    assert refusal(given).check is Check.USED


def test_an_entry_after_the_work_let_go_is_refused():
    held = [True]
    given = a_pass(live=lambda: bool(held))
    held.clear()

    assert refusal(given).check is Check.HOLD


@pytest.mark.parametrize("door", [Door.UF2, Door.DRIVE, Door.TOOL.value, None])
def test_an_entry_at_another_door_is_refused(door):
    assert refusal(a_pass(), door=door).check is Check.DOOR


@pytest.mark.parametrize("target", ["COM8", "com7", "COM7 ", "", None])
def test_an_entry_for_another_target_is_refused(target):
    assert refusal(a_pass(), target=target).check is Check.TARGET


def test_of_eight_threads_at_once_one_enters():
    ready, both_looking = threading.Barrier(8), threading.Barrier(2)

    def live():
        # Holds the first look open until a second one stands beside it. One lock around the look
        # and the spending lets no second one in, and the wait runs out.
        with suppress(threading.BrokenBarrierError):
            both_looking.wait(timeout=0.5)
        return True

    given = a_pass(live=live)

    def one(_):
        ready.wait()
        try:
            return type(enter(given, Door.TOOL, PORT))
        except NotAdmitted as refused:
            return refused.check

    with ThreadPoolExecutor(8) as threads:
        answers = list(threads.map(one, range(8)))

    assert sorted(answers, key=str) == sorted([Entry, *[Check.USED] * 7], key=str)


def wrong_in(checks) -> tuple:
    """What ``enter`` is asked with, wrong in each of *checks*."""
    held = [True]
    given = a_pass(live=lambda: bool(held))
    if Check.USED in checks:
        enter(given, Door.TOOL, PORT)
    if Check.HOLD in checks:
        held.clear()
    if Check.MAKER in checks:
        given = object.__new__(Admitted)
    return (given, Door.UF2 if Check.DOOR in checks else Door.TOOL,
            "COM8" if Check.TARGET in checks else PORT)


@pytest.mark.parametrize("checks", combinations(Check, 2),
                         ids=lambda checks: " and ".join(check.value for check in checks))
def test_a_pass_wrong_in_two_ways_is_refused_for_the_first(checks):
    assert refusal(*wrong_in(checks)).check is checks[0]


@pytest.mark.parametrize("check", Check, ids=lambda check: check.value)
def test_a_refusal_names_the_door_and_the_target_it_was_asked_for(check):
    given, door, target = wrong_in({check})

    said = str(refusal(given, door, target))

    assert said.startswith(f'The {door.value} for "{target}" was refused: ')


def test_a_refusal_spends_nothing():
    looks = [False, True, True, True]
    given = a_pass(live=lambda: looks.pop(0))

    assert refusal(given).check is Check.HOLD
    assert refusal(given, door=Door.DRIVE).check is Check.DOOR
    assert refusal(given, target="COM8").check is Check.TARGET
    assert enter(given, Door.TOOL, PORT).argv == ARGV


@pytest.mark.parametrize("wrong, error", [
    ({"door": "tool start"}, TypeError),
    ({"mark": None}, TypeError),
    ({"mark": tool_process.Touch.COMPUTER}, TypeError),
    ({"target": ""}, ValueError),
    ({"argv": ()}, ValueError),
    ({"door": Door.UF2, "argv": ARGV}, ValueError),
    ({"door": Door.DRIVE, "argv": ARGV}, ValueError),
], ids=["the word of a door", "no mark", "a touch", "no target", "a tool with no arguments",
        "a copy with arguments", "a drive with arguments"])
def test_no_pass_is_made_of(wrong, error):
    with pytest.raises(error):
        a_pass(**wrong)


def test_what_the_caller_changes_later_changes_no_entry():
    argv, files = list(ARGV), {"app": APP}
    given = a_pass(argv=argv, files=files)
    argv.append("--force")
    files["app"] = Staged("C:/elsewhere/app.bin", "cd" * 32)

    entry = enter(given, Door.TOOL, PORT)

    assert entry.argv == ARGV and entry.files == {"app": APP}
    with pytest.raises(TypeError):
        entry.files["app"] = files["app"]


def test_what_a_door_was_given_cannot_be_set_to_something_else():
    entry = enter(a_pass(files={"app": APP}), Door.TOOL, PORT)

    with pytest.raises(FrozenInstanceError):
        entry.argv = (*ARGV, "--force")
    with pytest.raises(FrozenInstanceError):
        entry.files["app"].sha256 = "cd" * 32


class Folder:
    """Something a weak reference can watch. It is let go of when its entry is."""


def test_a_used_pass_keeps_nothing_of_its_entry():
    folder = Folder()
    gone = weakref.ref(folder)
    given = a_pass(folder=folder)
    enter(given, Door.TOOL, PORT)
    del folder
    gc.collect()

    assert gone() is None
    assert refusal(given).check is Check.USED


def test_a_pass_nobody_holds_any_more_is_forgotten():
    folder = Folder()
    gone = weakref.ref(folder)
    given = a_pass(folder=folder)
    del folder
    gc.collect()
    assert gone() is not None

    del given
    gc.collect()

    assert gone() is None
