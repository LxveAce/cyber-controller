"""A full target list keeps the targets seen most recently: a new target is taken in and the one
seen longest ago goes. Otherwise only a person removes a target: one by its key, or all of them."""
from __future__ import annotations

import ast
import itertools
from pathlib import Path

import pytest

from src.core import cross_comm
from src.core.cross_comm import AutoRouter, EventBus, RoutingRule, TargetPool
from src.core.target_ingest import TargetIngestor
from src.models.target import Target, TargetType

LIMIT = 3


def _ap(n: int, **fields) -> Target:
    return Target(mac=f"02:00:00:00:{n // 256:02x}:{n % 256:02x}", target_type=TargetType.AP,
                  **fields)


def _ble(n: int, **fields) -> Target:
    return Target(mac=f"02:bb:00:00:{n // 256:02x}:{n % 256:02x}", target_type=TargetType.BLE,
                  **fields)


class Heard:
    """Every event of the bus, in order."""

    def __init__(self, bus: EventBus) -> None:
        self.events: list[tuple[str, dict]] = []
        bus.subscribe("*", lambda topic, payload: self.events.append((topic, payload)))

    def of(self, topic: str) -> list[dict]:
        return [payload for name, payload in self.events if name == topic]

    def topics(self) -> list[str]:
        return [name for name, _ in self.events]


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(cross_comm, "_MAX_TARGETS", LIMIT)


@pytest.fixture
def full(small) -> tuple[TargetPool, Heard]:
    bus = EventBus()
    pool = TargetPool(bus)
    for n in range(LIMIT):
        assert pool.add(_ap(n)) is True
    return pool, Heard(bus)


def _keys(pool: TargetPool) -> list[str]:
    return [target.key for target in pool.all()]


def test_the_target_list_holds_5000_and_the_ble_report_list_shows_200():
    assert TargetPool().state()["limit"] == 5000
    assert TargetIngestor(TargetPool()).ble_observations_state()["limit"] == 200


def test_a_full_list_takes_a_new_target_and_lets_the_one_seen_longest_ago_go(full):
    pool, heard = full

    assert pool.add(_ap(LIMIT)) is True

    assert _keys(pool) == [_ap(1).key, _ap(2).key, _ap(LIMIT).key]
    assert heard.topics() == ["target.removed", "target.added"]
    assert heard.of("target.removed")[0]["mac"] == _ap(0).mac
    assert heard.of("target.added")[0]["mac"] == _ap(LIMIT).mac


def test_a_target_seen_again_moves_to_the_recent_end_and_stays(full):
    pool, heard = full

    assert pool.add(_ap(0, rssi=-30)) is False
    pool.add(_ap(LIMIT))

    assert _keys(pool) == [_ap(2).key, _ap(0).key, _ap(LIMIT).key]
    assert pool.get(_ap(0).key).rssi == -30
    assert [payload["mac"] for payload in heard.of("target.removed")] == [_ap(1).mac]


def test_a_ble_target_seen_again_at_the_limit_takes_its_new_report_and_moves_to_the_end(small):
    pool = TargetPool(EventBus())
    for n in range(LIMIT):
        pool.add(_ble(n, rssi=-70, device_source="COM1"))

    assert pool.add(_ble(0, rssi=-40, device_source="COM2")) is False
    pool.add(_ble(LIMIT))

    held = pool.get(_ble(0).key)
    assert (held.rssi, held.device_source) == (-40, "COM2")
    assert _keys(pool) == [_ble(2).key, _ble(0).key, _ble(LIMIT).key]
    assert pool.state()["dropped"] == 1


def test_a_held_target_is_updated_at_the_limit_and_nothing_goes(full):
    pool, heard = full

    assert pool.add(_ap(0, rssi=-30, ssid="LabNet")) is False

    held = pool.get(_ap(0).key)
    assert (held.rssi, held.ssid) == (-30, "LabNet")
    assert heard.topics() == ["target.updated", "target.seen_again"]
    assert pool.count == LIMIT


def test_after_one_is_removed_the_next_new_target_takes_its_room(full):
    pool, heard = full

    pool.remove(_ap(1).key)

    assert pool.add(_ap(LIMIT)) is True
    assert _keys(pool) == [_ap(0).key, _ap(2).key, _ap(LIMIT).key]
    assert [payload["mac"] for payload in heard.of("target.removed")] == [_ap(1).mac]


def test_a_new_target_taken_in_at_the_limit_reaches_the_rules(full):
    pool, _ = full
    sent: list[tuple[str, str]] = []
    router = AutoRouter(pool.bus, lambda port, command: sent.append((port, command)))
    router.add_rule(RoutingRule(name="every", device_port="SIM1", command_template="go {mac}",
                                cooldown=0.0))

    pool.add(_ap(LIMIT))

    assert sent == [("SIM1", f"go {_ap(LIMIT).mac}")]
    router.close()


def test_the_state_says_what_the_list_is(small):
    pool = TargetPool(EventBus())
    pool.add(_ap(1))

    assert pool.state() == {"count": 1, "limit": LIMIT, "dropped": 0, "full": False,
                            "removed_since_cleared": False}


def test_the_state_of_a_full_list_counts_every_target_that_went(full):
    pool, _ = full

    pool.add(_ap(LIMIT))
    pool.add(_ap(LIMIT + 1))
    pool.add(_ap(LIMIT))
    pool.add(_ap(2, rssi=-20))

    assert pool.state() == {"count": LIMIT, "limit": LIMIT, "dropped": 2, "full": True,
                            "removed_since_cleared": False}


def test_a_full_list_is_full_before_anything_went(full):
    pool, _ = full

    assert pool.state() == {"count": LIMIT, "limit": LIMIT, "dropped": 0, "full": True,
                            "removed_since_cleared": False}


def test_the_list_one_short_of_its_limit_is_not_full(full):
    pool, _ = full
    pool.remove(_ap(1).key)

    assert pool.state() == {"count": LIMIT - 1, "limit": LIMIT, "dropped": 0, "full": False,
                            "removed_since_cleared": True}


FULL = ("The target list is full: it holds the 5,000 targets seen most recently, and those seen "
        "longest ago go from it.")
DROPPED = ("The list holds the 5,000 targets seen most recently. 1,234 seen longer ago have gone "
           "from the list since it was last cleared.")
WENT = ("Since the list was last cleared, 1,234 targets seen longer ago went from it while it was "
        "full.")


def test_the_words_of_a_full_list():
    assert cross_comm.TARGETS_FULL.format(5000) == FULL
    went = {"count": 5000, "limit": 5000, "dropped": 1234, "full": True,
            "removed_since_cleared": False}
    assert cross_comm.targets_went(went) == DROPPED
    assert cross_comm.targets_went({**went, "count": 4999, "full": False}) == WENT
    assert cross_comm.targets_went({**went, "removed_since_cleared": True}) == WENT
    assert cross_comm.targets_went({**went, "dropped": 0}) is None
    assert cross_comm.targets_went(
        {**went, "dropped": 0, "removed_since_cleared": True}) is None


def test_the_words_of_a_full_list_of_one():
    went = {"count": 1, "limit": 1, "dropped": 1, "full": True, "removed_since_cleared": False}

    assert cross_comm.targets_went(went) == (
        "The list holds the 1 target seen most recently. 1 seen longer ago has gone from the list "
        "since it was last cleared.")


#: What can happen to the list: a new target, a person's remove of the one seen most recently,
#: of the one seen longest ago or of one between, and a clear.
STEPS = ("add", "newest", "oldest", "middle", "clear")


def said_truly(said: str | None, kept: list, seen: list, went: int, noun: str) -> bool:
    """Check the reported counts since the last clear. Only a list holding the latest LIMIT
    arrivals can claim to contain the newest targets.
    """
    if not went:
        return said is None
    newest = (f"The list holds the {LIMIT} {noun}s seen most recently. {went} seen longer ago "
              f"{'has' if went == 1 else 'have'} gone from the list since it was last cleared.")
    counted = (f"Since the list was last cleared, {went} {noun}{'' if went == 1 else 's'} seen "
               "longer ago went from it while it was full.")
    return said == counted or (said == newest and kept == seen[-LIMIT:])


def test_what_the_list_says_is_true_in_every_order_of_adds_removes_and_clears(small):
    pool, orders = TargetPool(EventBus()), 0
    for length in range(1, 7):
        for steps in itertools.product(STEPS, repeat=length):
            pool.clear()
            kept, seen, went = [], [], 0
            for step in steps:
                if step == "add":
                    key = _ap(len(seen)).key
                    if len(kept) == LIMIT:
                        kept.pop(0)
                        went += 1
                    pool.add(_ap(len(seen)))
                    kept.append(key)
                    seen.append(key)
                elif step == "clear":
                    pool.clear()
                    kept, seen, went = [], [], 0
                elif kept:
                    at = {"newest": -1, "oldest": 0, "middle": len(kept) // 2}[step]
                    assert pool.remove(kept.pop(at)) is not None
            state = pool.state()
            assert _keys(pool) == kept and state["dropped"] == went, steps
            assert said_truly(cross_comm.targets_went(state), kept, seen, went, "target"), steps
            orders += 1
    assert orders == sum(len(STEPS) ** length for length in range(1, 7))


def _said(caplog) -> list[str]:
    """The lines the list logged. A target that went is a warning: a person has to see it."""
    lines = [record for record in caplog.records if record.name == cross_comm.__name__]
    assert {record.levelname for record in lines} <= {"WARNING"}
    return [record.getMessage() for record in lines]


def test_the_first_target_to_go_is_said_once(full, caplog):
    pool, _ = full
    caplog.set_level("INFO", logger=cross_comm.__name__)

    for n in range(LIMIT, LIMIT + 5):
        pool.add(_ap(n))
    pool.add(_ap(LIMIT + 1, rssi=-20))

    assert _said(caplog) == [cross_comm.TARGETS_FULL.format(LIMIT)]


def test_a_full_list_says_nothing_until_a_target_goes(full, caplog):
    pool, _ = full
    caplog.set_level("INFO", logger=cross_comm.__name__)

    pool.add(_ap(0, rssi=-20))

    assert _said(caplog) == []


def test_a_clear_empties_the_list(full):
    pool, heard = full

    assert pool.clear() == LIMIT

    assert pool.state() == {"count": 0, "limit": LIMIT, "dropped": 0, "full": False,
                            "removed_since_cleared": False}
    assert heard.of("target.cleared") == [{"count": LIMIT}]


def test_a_clear_sets_the_count_of_targets_that_went_to_nothing(full):
    pool, _ = full
    pool.add(_ap(LIMIT))
    pool.add(_ap(LIMIT + 1))

    pool.clear()

    assert pool.state()["dropped"] == 0


def test_after_a_clear_the_first_target_to_go_is_said_again(full, caplog):
    pool, _ = full
    caplog.set_level("INFO", logger=cross_comm.__name__)
    pool.add(_ap(LIMIT))

    pool.clear()
    for n in range(LIMIT + 2):
        pool.add(_ap(100 + n))

    assert _said(caplog) == [cross_comm.TARGETS_FULL.format(LIMIT)] * 2
    assert pool.state()["dropped"] == 2


def test_a_target_a_person_removed_is_not_counted_as_gone(full):
    pool, _ = full

    pool.remove(_ap(0).key)
    pool.add(_ap(LIMIT))

    assert pool.state() == {"count": LIMIT, "limit": LIMIT, "dropped": 0, "full": True,
                            "removed_since_cleared": True}


SOURCE = Path(cross_comm.__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def calls_by_function():
    """The files and innermost functions that match each predicate."""
    found = {predicate: set() for predicate in (_reads_last_seen, _removes, _from_a_pool)}

    class Walk(ast.NodeVisitor):
        def __init__(self, name: str) -> None:
            self.name, self.inside = name, []

        def visit_FunctionDef(self, node) -> None:
            self.inside.append(node.name)
            self.generic_visit(node)
            self.inside.pop()

        visit_AsyncFunctionDef = visit_FunctionDef

        def generic_visit(self, node) -> None:
            if self.inside:
                for predicate, matches in found.items():
                    if predicate(node):
                        matches.add((self.name, self.inside[-1]))
            super().generic_visit(node)

    for path in sorted(SOURCE.rglob("*.py")):
        Walk(path.relative_to(SOURCE).as_posix()).visit(ast.parse(path.read_text("utf-8")))
    return {predicate: frozenset(matches) for predicate, matches in found.items()}


def _reads_last_seen(node) -> bool:
    return ((isinstance(node, ast.Attribute) and node.attr == "last_seen")
            or (isinstance(node, ast.Constant) and node.value == "last_seen"))


def _removes(node) -> bool:
    return isinstance(node, ast.Delete) or (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("remove", "pop", "popitem", "clear", "discard"))


def test_nothing_removes_a_target_by_its_age(calls_by_function):
    # The rollups that fade by age keep their own rows, and none of them holds a target.
    fade_by_age = {("core/ble_analyzer.py", "observe"), ("core/ble_analyzer.py", "_evict_stalest"),
                   ("core/drone_watch.py", "_evict_stalest"), ("core/sensing_model.py", "observe"),
                   ("core/sensing_model.py", "_evict_stalest"),
                   ("core/wifi_analyzer.py", "_evict_stalest")}

    reads = calls_by_function[_reads_last_seen]
    removes = calls_by_function[_removes]

    assert not hasattr(TargetPool, "prune")
    assert reads & removes == fade_by_age


def _from_a_pool(node) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("remove", "clear", "pop", "popitem")
            and "pool" in ast.unparse(node.func.value).lower())


def test_only_a_person_removes_a_target(calls_by_function):
    assert calls_by_function[_from_a_pool] == {
        ("ui/qt/cross_comm_tab.py", "_on_clear_pool"), ("ui/qt/device_dashboard.py", "_clear_pool"),
        ("ui/qt/targets_tab.py", "_on_clear"), ("ui/web/app.py", "api_target_remove"),
        ("ui/web/app.py", "api_targets_clear")}


def test_the_target_that_went_and_the_new_one_are_published_with_the_list_let_go(full):
    pool, _ = full
    seen: list[tuple[str, bool]] = []
    for topic in ("target.removed", "target.added"):
        pool.bus.subscribe(topic, lambda name, _payload: seen.append((name, pool._lock.locked())))

    pool.add(_ap(LIMIT))

    assert seen == [("target.removed", False), ("target.added", False)]
