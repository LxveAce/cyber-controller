"""Network names, rules and board replies can contain arbitrary text. Event history keeps only a
sequence number, timestamp, topic and bounded fields for that topic. Exclude control
characters, commands, passwords, raw lines and nested values. The hub uses a fixed clock.
"""
from __future__ import annotations

import json
import random
import re
from types import SimpleNamespace

import pytest

from src.config import settings as app_settings
from src.core import cross_comm, serial_handler
from src.core.action_resolver import execute_action
from src.core.cross_comm import EventBus, EventHistory, RoutingRule, TargetPool
from src.core.cross_comm_hub import CrossCommHub
from src.core.device_manager import DeviceManager, Origin
from src.models.action import TargetAction
from src.models.capture import CaptureRecord
from src.models.target import Target, TargetType
from src.protocols import get_protocol
from tests.test_a_fire_says_what_it_fired_on import SOURCE, _print
from tests.test_action_log_lines import StandIn

CLOCK = 1000.0
PORT = "NO-SUCH-PORT-FOR-A-TEST"
#: A password as a person would type it. No four characters of it in a row are in anything the
#: app writes of its own.
PASSWORD = "Vq3#Hz8!Lw5%Kp"
SHORT, LONG = 64, 2000

#: What a record of each topic holds beside its number, its time and its topic, and the bound of
#: each text. A bound of None is a whole number.
OF_A_TARGET = {"source": SHORT, "type": SHORT, "key": SHORT, "name": SHORT, "rssi": None}
FIELDS = {
    "target.added": OF_A_TARGET,
    "target.updated": OF_A_TARGET,
    "target.removed": OF_A_TARGET,
    "target.cleared": {"count": None},
    "route.refused": {"rule": SHORT, "port": SHORT, "reason": LONG},
    "route.fired": {"rule": SHORT, "port": SHORT, "source": SHORT, "type": SHORT, "key": SHORT,
                    "words": LONG},
    "route.uncertain": {"rule": SHORT, "port": SHORT, "source": SHORT, "type": SHORT,
                        "key": SHORT, "reason": LONG, "words": LONG},
}
#: Where each field is read in what was published.
FROM = {"source": ("device_source",), "type": ("target_type",), "key": ("mac",),
        "name": ("ssid",), "rssi": ("rssi",), "count": ("count",), "rule": ("rule",),
        "port": ("port",), "reason": ("reason",), "words": ("words",)}
FROM_A_FIRE = {"source": ("source",), "type": ("target", "type"), "key": ("target", "key")}
#: What no kept text holds: a control character or anything some reader takes for a line end.
CONTROL = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")


@pytest.fixture
def hub(monkeypatch):
    monkeypatch.setattr(app_settings, "load_settings", lambda: {
        "safety": {"confirm_dangerous": True, "suppress_all_warnings": False}})
    bus = EventBus()
    hub = CrossCommHub(DeviceManager(), bus=bus, pool=TargetPool(bus), clock=lambda: CLOCK)
    yield hub
    hub.close()


def _ap(mac, **fields):
    return Target(mac=mac, target_type=TargetType.AP, ssid="lab-ap", rssi=-50, channel=6,
                  device_source=SOURCE, **fields)


def _records(hub):
    return hub.events.read(0)["records"]


def _path_of(topic, field):
    return (FROM_A_FIRE if topic in ("route.fired", "route.uncertain") else {}).get(
        field, FROM[field])


def _judge(record):
    """What is wrong with *record* by the fields of its topic and their bounds, or ``[]``."""
    topic = record.get("topic")
    if topic not in FIELDS:
        return [f"a topic the history does not keep: {topic!r}"]
    wrong = []
    if set(record) != {"sequence", "at", "topic", *FIELDS[topic]}:
        wrong.append(f"{topic} holds {sorted(record)}")
    if type(record.get("sequence")) is not int or record.get("at") != CLOCK:
        wrong.append(f"{topic}: sequence {record.get('sequence')!r}, at {record.get('at')!r}")
    for field, bound in FIELDS[topic].items():
        value = record.get(field)
        if bound is None:
            if value is not None and type(value) is not int:
                wrong.append(f"{topic}.{field} is {type(value).__name__}")
        elif type(value) is not str or len(value) > bound or CONTROL.search(value):
            wrong.append(f"{topic}.{field} is {value!r:.80}")
    return wrong


def _four_in_a_row(secret, text):
    return [secret[i:i + 4] for i in range(len(secret) - 3) if secret[i:i + 4] in text]


def test_a_target_and_the_rule_it_fired_are_kept_in_order_until_the_hub_closes(hub):
    hub.router.add_rule(RoutingRule(name="r", device_port=PORT,
                                    command_template="channel {channel}", cooldown=0.0))

    hub.pool.add(_ap("AA:BB:CC:DD:EE:01"))

    kept = _records(hub)
    assert [(r["sequence"], r["topic"], r["at"]) for r in kept] == [
        (1, "target.added", CLOCK), (2, "route.refused", CLOCK)]

    hub.close()
    hub.pool.add(_ap("AA:BB:CC:DD:EE:02"))

    assert _records(hub) == kept
    assert hub.bus.topics == []


def _everything(topic):
    """A payload of *topic* with each field the history reads and much that it must not."""
    payload = {
        "device_source": SOURCE, "target_type": "ap", "mac": "AA:BB:CC:DD:EE:01",
        "ssid": "lab-ap", "rssi": -50, "count": 3, "rule": "r", "port": PORT,
        "source": SOURCE, "target": {"type": "ap", "key": "AA:BB:CC:DD:EE:01",
                                     "nested": "marker-nested"},
        "reason": "the write raised", "words": "Rule 'r' sent its command.",
        "extra": {"doubt": "marker-doubt", "run": "marker-run", "index": "marker-index"},
        "vendor": "marker-vendor", "encryption": "marker-encryption", "channel": "marker-chan",
        "command": "marker-command", "line": "marker-line", "password": "marker-password",
        "timestamp": "marker-timestamp", "last_seen": "marker-last-seen",
        "deep": {"deeper": {"deepest": "marker-deep"}},
    }
    return topic, payload


def test_a_record_holds_only_the_fields_of_its_topic(hub):
    for topic in FIELDS:
        hub.bus.publish(*_everything(topic))

    kept = _records(hub)
    assert [r["topic"] for r in kept] == list(FIELDS)
    for record in kept:
        assert set(record) == {"sequence", "at", "topic", *FIELDS[record["topic"]]}, record
        assert _judge(record) == []
    assert "marker" not in json.dumps(kept)


def test_a_name_is_cut_kept_as_text_and_has_no_line_end(hub):
    name = "<b>x</b>\r\nAP: " + "A" * 70000
    hub.bus.publish("target.added", {"ssid": name, "rssi": True})
    hub.bus.publish("target.added", {"ssid": "\x00" + "é名\U0001f642" * 40,
                                     "rssi": "-50"})
    hub.bus.publish("target.added", {"ssid": "x" * (1 << 20), "rssi": -50})

    first, second, third = _records(hub)
    assert first["name"] == ("<b>x</b>AP: " + "A" * 70000)[:SHORT]
    assert second["name"] == ("é名\U0001f642" * 40)[:SHORT]
    assert third["name"] == "x" * SHORT
    assert [r["rssi"] for r in (first, second, third)] == [None, None, -50]
    assert [r["source"] for r in (first, second, third)] == ["", "", ""]


def test_a_long_rule_name_is_cut_and_its_words_too(hub):
    rule = "R" * 3000
    hub.bus.publish("route.fired", {"rule": rule, "port": PORT, "source": SOURCE,
                                    "target": {"type": "ap", "key": "ab"},
                                    "words": f"Rule '{rule}' sent its command."})

    [record] = _records(hub)
    assert record["rule"] == "R" * SHORT
    assert record["words"] == f"Rule '{rule}"[:LONG]


#: Characters that some readers take for the end of a line, beside the control characters.
BREAKS = "lab\x85one\u2028two\u2029three"


def _every_text(topic, text):
    """A payload of *topic* with *text* in each text field its record keeps."""
    payload = {}
    for field, bound in FIELDS[topic].items():
        if bound is not None:
            *outer, last = _path_of(topic, field)
            inner = payload
            for key in outer:
                inner = inner.setdefault(key, {})
            inner[last] = text
    return payload


def _texts(record):
    return {field: record[field] for field, bound in FIELDS[record["topic"]].items()
            if bound is not None}


def _assert_text_in_every_field(text_of_bound, expected_of_bound):
    for topic, fields in FIELDS.items():
        history = EventHistory(lambda: CLOCK)
        payload = {}
        for field, bound in fields.items():
            if bound is None:
                continue
            *outer, last = _path_of(topic, field)
            inner = payload
            for key in outer:
                inner = inner.setdefault(key, {})
            inner[last] = text_of_bound(bound)
        history.record(topic, payload)
        [record] = history.read(0)["records"]
        assert _texts(record) == {field: expected_of_bound(bound)
                                  for field, bound in fields.items() if bound is not None}
        json.dumps(record, ensure_ascii=False).encode("utf-8")


def test_a_preclean_cut_cannot_keep_one_half_of_a_pair():
    _assert_text_in_every_field(
        lambda bound: "\x00" * (READS * bound - 1) + "\ud83d\ude00",
        lambda _bound: "")


@pytest.mark.parametrize("half", ["\ud83d", "\ude00"])
@pytest.mark.parametrize("place", ["start", "middle", "end"])
def test_a_half_alone_is_removed_from_every_text_field(half, place):
    text = {"start": half + "ab", "middle": "a" + half + "b",
            "end": "ab" + half}[place]
    _assert_text_in_every_field(lambda _bound: text, lambda _bound: "ab")


def test_two_adjacent_halves_are_removed_even_without_a_cut():
    _assert_text_in_every_field(lambda _bound: "a\ud83d\ude00b", lambda _bound: "ab")


def test_a_half_at_the_exact_bound_is_removed():
    _assert_text_in_every_field(lambda bound: "a" * (bound - 1) + "\ud83d",
                                lambda bound: "a" * (bound - 1))


def test_removing_a_half_before_the_final_cut_keeps_the_full_bound():
    _assert_text_in_every_field(lambda bound: "\ud83d" + "a" * bound,
                                lambda bound: "a" * bound)


@pytest.mark.parametrize("seed", [199, 238])
def test_whole_non_bmp_characters_keep_the_same_records(seed):
    rng = random.Random(seed)
    for topic, fields in FIELDS.items():
        for _ in range(12):
            history = EventHistory(lambda: CLOCK)
            payload = {}
            expected = {}
            for field, bound in fields.items():
                if bound is None:
                    continue
                character = rng.choice(("\U0001f600", "\U00020000"))
                place = rng.choice(("start", "middle", "end", "across bound"))
                text = {"start": character + "a" * bound,
                        "middle": "a" * (bound // 2) + character + "b" * bound,
                        "end": "a" * (bound - 1) + character,
                        "across bound": "a" * (bound - 1) + character + "b"}[place]
                *outer, last = _path_of(topic, field)
                inner = payload
                for key in outer:
                    inner = inner.setdefault(key, {})
                inner[last] = text
                expected[field] = text[:bound]
            history.record(topic, payload)
            [record] = history.read(0)["records"]
            assert _texts(record) == expected
            json.dumps(record, ensure_ascii=False).encode("utf-8")


@pytest.fixture
def alone():
    """A history on a bus of its own, with no rule and no target list to read what it hears."""
    bus, history = EventBus(), EventHistory(lambda: CLOCK)
    for topic in EventHistory.TOPICS:
        bus.subscribe(topic, history.record)
    return SimpleNamespace(bus=bus, events=history)


def test_no_kind_of_line_break_is_in_any_text_a_record_keeps(alone):
    for topic in FIELDS:
        alone.bus.publish(topic, _every_text(topic, BREAKS))

    kept = _records(alone)
    assert [r["topic"] for r in kept] == list(FIELDS)
    for record in kept:
        assert set(_texts(record).values()) <= {"labonetwothree"}, record


def test_a_rule_s_command_still_carries_the_name_with_its_breaks(hub, monkeypatch):
    # On the wire they end no line, and taking them out would change which network a rule's
    # command names. Only what the history keeps is one line.
    sent = []
    monkeypatch.setattr(hub.dm, "send_text",
                        lambda _port, command, **_fields: sent.append(command))
    hub.router.add_rule(RoutingRule(name="r", device_port=PORT, cooldown=0.0, confirmed=True,
                                    command_template="join -s {ssid}"))

    hub.pool.add(Target(mac="AA:BB:CC:DD:EE:01", target_type=TargetType.AP, ssid=BREAKS,
                        rssi=-50, channel=6, device_source=SOURCE))

    assert cross_comm._sanitize_value(BREAKS) == BREAKS
    assert cross_comm._safe_render("join -s {ssid}", "", BREAKS, 6) == "join -s " + BREAKS
    assert sent == ["join -s " + BREAKS]
    assert [r["name"] for r in _records(hub) if r["topic"] == "target.added"] == [
        "labonetwothree"]


#: How far into a text the history reads, as a multiple of the field's bound.
READS = 4


def test_a_long_text_is_read_only_four_times_as_far_as_its_bound(alone, monkeypatch):
    given = []
    clean = cross_comm._sanitize_value

    def counted(value, bound):
        given.append((len(value), bound))
        return clean(value, bound)

    monkeypatch.setattr(cross_comm, "_sanitize_value", counted)
    long = "y\x00\u2028<é名>!" * (1 << 17)

    for topic in FIELDS:
        alone.bus.publish(topic, _every_text(topic, long))
    whole = [_texts(r) for r in _records(alone)]
    for topic in FIELDS:
        alone.bus.publish(topic, _every_text(topic, long[:READS * LONG]))

    assert len(long) == 1 << 20
    assert given and all(length <= READS * bound for length, bound in given)
    assert whole == [_texts(r) for r in _records(alone)[len(FIELDS):]]
    assert whole[0]["name"] == ("y<é名>!" * 20)[:SHORT]


def test_a_text_that_begins_with_much_that_is_taken_out_is_kept_shorter(alone):
    # What reading a bounded piece gives up: a reader of the history sees that it was cut.
    for topic in FIELDS:
        alone.bus.publish(topic, {key: "\x00" * (READS * bound - 10) + "z" * 100
                                  for key, bound in (("ssid", SHORT), ("words", LONG))})

    texts = [_texts(r) for r in _records(alone)]
    assert texts[0]["name"] == "z" * 10
    assert texts[-1]["words"] == "z" * 10


#: Names as people give them: letters of several scripts, blanks and punctuation.
LETTERS = ("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
           "абвгдеёжзийклмнопрстуфхцчшщыэюяАБВГД", "αβγδεζηθικλμνξοπρστυφχψωΩ",
           "あいうえおかきくけこさしすせそ", "名前無線網路研究室", "ابتثجحخدذرزسشصضطظعغ",
           "ąčęėįšųūžäöüßñçåø", "   ", "-_.'!?&()#@+,:;/")


def test_ordinary_names_are_kept_as_they_were_given(alone):
    rng = random.Random(20)
    topics = [topic for topic in FIELDS if topic != "target.cleared"]
    given = []
    for n in range(200):
        name = "".join(rng.choice(rng.choice(LETTERS)) for _ in range(rng.randrange(1, SHORT + 3)))
        topic = topics[n % len(topics)]
        alone.bus.publish(topic, _every_text(topic, name))
        given.append(name)

    for record, name in zip(_records(alone), given, strict=True):
        assert _texts(record) == {field: name[:bound] for field, bound
                                  in FIELDS[record["topic"]].items() if bound is not None}


class _Raises:
    """A value that raises whenever it is asked to be text, compared, hashed or measured."""

    def _no(self, *_args):
        raise RuntimeError("asked")

    __str__ = __repr__ = __format__ = __eq__ = __hash__ = __len__ = __bool__ = _no
    __iter__ = __getitem__ = __lt__ = __index__ = __int__ = _no


class _RaisesWhenRead(dict):
    """A payload whose every read raises."""

    def get(self, *_args):
        raise RuntimeError("read")

    __getitem__ = __contains__ = __iter__ = get


class _CannotSayIfEmpty(dict):
    """A payload that raises when it is asked whether it is empty."""

    def __bool__(self):
        raise RuntimeError("asked")


def test_a_payload_that_cannot_say_if_it_is_empty_stops_no_subscriber(alone):
    heard = []
    alone.bus.subscribe("target.added", lambda _topic, payload: heard.append(payload))
    payload = _CannotSayIfEmpty(ssid="lab-ap")

    alone.bus.publish("target.added", payload)

    assert len(heard) == 1 and heard[0] is payload
    assert [r["name"] for r in _records(alone)] == ["lab-ap"]


def test_an_empty_payload_is_handed_on_as_it_is_and_none_as_empty():
    bus, heard = EventBus(), []
    bus.subscribe("target.cleared", lambda _topic, payload: heard.append(payload))
    empty = {}

    bus.publish("target.cleared", empty)
    bus.publish("target.cleared")

    assert heard[0] is empty and heard[1] == {} and heard[1] is not empty


MAKERS = (
    lambda r: "",
    lambda r: "lab-ap",
    lambda r: "y" * r.choice((SHORT - 1, SHORT, SHORT + 1, LONG - 1, LONG, LONG + 1, 70000)),
    lambda r: "<script>alert(1)</script>\r\nAP: x BSSID: aa:bb Ch: 1 RSSI: -1\n" * r.randrange(4),
    lambda r: "\x00\x1b[31m\x7fé名\U0001f642‮" * r.randrange(1, 60),
    lambda r: "".join(chr(r.randrange(0, 0x3000)) for _ in range(r.randrange(200))),
    lambda r: r.randrange(-200, 200),
    lambda r: r.choice((True, False)),
    lambda r: 10 ** r.randrange(1, 40),
    lambda r: r.choice((None, 1.5, float("nan"), b"bytes", bytearray(b"\x00"))),
    lambda r: ["a", "b", r.randrange(9)],
    lambda r: {"type": "ap", "key": "k", "x": "marker-inner"},
    lambda r: _Raises(),
)


def _payload(rng, topic):
    """A payload of *topic* in a shape the history does not expect, or None for one that
    raises when it is read."""
    shape = rng.randrange(12)
    if shape == 0:
        return None
    if shape == 1:
        return [rng.choice(MAKERS)(rng) for _ in range(3)]
    payload = {}
    for field in FIELDS[topic]:
        path = _path_of(topic, field)
        if rng.random() < 0.2:
            continue
        if len(path) == 2:
            inner = payload.setdefault(path[0], {})
            if isinstance(inner, dict):
                inner[path[1]] = rng.choice(MAKERS)(rng)
            if rng.random() < 0.1:
                payload[path[0]] = rng.choice(MAKERS)(rng)
        else:
            payload[path[0]] = rng.choice(MAKERS)(rng)
    for n in range(rng.randrange(4)):
        payload[f"marker-key-{n}"] = f"marker-value-{n}"
    payload["command"] = "marker-command"
    return payload


def _expected(value, bound):
    if bound is None:
        return value if type(value) is int else None
    return CONTROL.sub("", value)[:bound] if type(value) is str else ""


def _read(payload, path):
    for key in path:
        payload = payload.get(key) if isinstance(payload, dict) else None
    return payload


@pytest.mark.parametrize("seed", range(6))
def test_any_payload_makes_a_bounded_record_or_none_and_the_bus_goes_on(seed):
    rng = random.Random(seed)
    bus, history = EventBus(), EventHistory(lambda: CLOCK)
    after: list[str] = []
    for topic in EventHistory.TOPICS:
        bus.subscribe(topic, history.record)
        bus.subscribe(topic, lambda topic, _payload: after.append(topic))

    published = []
    for _ in range(300):
        topic = rng.choice(EventHistory.TOPICS)
        payload = _payload(rng, topic)
        bus.publish(topic, _RaisesWhenRead(a=1) if payload is None else payload)
        published.append((topic, payload))

    assert after == [topic for topic, _payload in published]
    kept = history.read(0)["records"]
    held = [(topic, payload) for topic, payload in published if payload is not None]
    assert [r["sequence"] for r in kept] == list(range(1, len(held) + 1))
    for record, (topic, payload) in zip(kept, held, strict=True):
        assert record["topic"] == topic
        assert _judge(record) == [], record
        for field, bound in FIELDS[topic].items():
            assert record[field] == _expected(_read(payload, _path_of(topic, field)), bound)
    assert "marker" not in json.dumps(kept)


def test_a_rule_s_password_is_in_no_record_whether_its_send_is_refused_raises_or_goes(
        hub, monkeypatch):
    hub.router.add_rule(RoutingRule(name="armed", device_port=PORT, cooldown=0.0,
                                    command_template=f"join -a {{channel}} -p {PASSWORD}",
                                    confirmed=True))

    hub.pool.add(_ap("AA:BB:CC:DD:EE:01"))

    def raises(*_args, **_fields):
        raise OSError(f"the port went away writing join -p {PASSWORD}")

    monkeypatch.setattr(hub.dm, "send_text", raises)
    hub.pool.add(_ap("AA:BB:CC:DD:EE:02"))
    monkeypatch.setattr(hub.dm, "send_text", lambda *_args, **_fields: True)
    hub.pool.add(_ap("AA:BB:CC:DD:EE:03"))

    kept = _records(hub)
    assert [r["topic"] for r in kept if r["topic"].startswith("route.")] == [
        "route.refused", "route.uncertain", "route.fired"]
    assert _four_in_a_row(PASSWORD, json.dumps(kept)) == []


def test_a_target_action_s_password_and_a_cracked_network_s_are_in_no_record(hub):
    hub.pool.add(_ap("AA:BB:CC:DD:EE:01"))
    action = TargetAction(name="Join", description="", pre_commands=[f"ssid -a -n {PASSWORD}"],
                          command_template=f"join -s lab-ap -p {PASSWORD}")
    assert execute_action(action, PORT, StandIn(), hub.bus, origin=Origin.PERSON) is True
    capture = CaptureRecord(bssid="aa:bb:cc:dd:ee:01", capture_type="pmkid", ssid="lab-ap")
    hub.captures.add(capture)
    assert hub.captures.mark_cracked(capture.key, PASSWORD) is True
    hub.pool.clear()

    kept = _records(hub)
    assert [r["topic"] for r in kept] == ["target.added", "target.cleared"]
    assert _four_in_a_row(PASSWORD, json.dumps(kept)) == []


def _flood(hub, added=1001, refused=201, updated=5000):
    for n in range(added):
        hub.bus.publish("target.added", {"mac": f"key-{n}", "device_source": SOURCE})
    for n in range(refused):
        hub.bus.publish("route.refused", {"rule": f"rule-{n}", "port": PORT, "reason": "no"})
    for n in range(updated):
        hub.bus.publish("target.updated", {"mac": f"key-{n % 7}", "device_source": f"b{n}"})


def test_a_flood_of_targets_never_pushes_out_what_a_rule_did(hub):
    _flood(hub)

    everything = hub.events.read(0)
    kept = everything["records"]
    rules = [r for r in kept if r["topic"].startswith("route.")]
    targets = [r for r in kept if r["topic"].startswith("target.")]
    assert [r["rule"] for r in rules] == [f"rule-{n}" for n in range(1, 201)]
    assert [r["sequence"] for r in rules] == list(range(1003, 1203))
    assert [r["sequence"] for r in targets] == list(range(5203, 6203))
    assert targets[-1]["source"] == "b4999"
    assert everything["latest"] == 6202
    assert everything["targets"] == {"limit": 1000, "dropped": 5001, "gap": True}
    assert everything["rules"] == {"limit": 200, "dropped": 1, "gap": True}

    now = hub.events.read(6202)
    assert now["records"] == []
    assert now["targets"]["gap"] is False and now["rules"]["gap"] is False
    held = hub.events.read(1002)
    assert held["rules"]["gap"] is False and held["targets"]["gap"] is True
    assert hub.events.read(1001)["rules"]["gap"] is True


def test_a_full_list_takes_the_new_and_lets_one_go_and_no_more(hub):
    _flood(hub, added=1000, refused=200, updated=0)

    full = hub.events.read(0)
    assert len(full["records"]) == 1200 and full["message"] is None
    assert full["targets"] == {"limit": 1000, "dropped": 0, "gap": False}
    assert full["rules"] == {"limit": 200, "dropped": 0, "gap": False}

    hub.bus.publish("target.added", {"mac": "newest", "device_source": SOURCE})
    hub.bus.publish("route.refused", {"rule": "newest", "port": PORT, "reason": "no"})

    after = hub.events.read(0)
    assert len(after["records"]) == 1200
    assert after["records"][0]["sequence"] == 2 and after["records"][-1]["rule"] == "newest"
    assert after["targets"]["dropped"] == 1 and after["rules"]["dropped"] == 1


def test_a_cursor_past_the_newest_record_is_told_the_newest(hub):
    # A cursor from before a restart may exceed the latest sequence number. The page needs that
    # number to reset its cursor.
    _flood(hub, added=3, refused=1, updated=0)

    answer = hub.events.read(5000)

    assert answer["records"] == [] and answer["latest"] == 4


@pytest.mark.parametrize("added, refused, words", [
    (1000, 200, None),
    (1001, 200, "The event history keeps the newest 1,000 events of the target list and the "
                "newest 200 of the rules. Since the app started, 1 older event of the target "
                "list and 0 of the rules have gone from it."),
    (1000, 202, "The event history keeps the newest 1,000 events of the target list and the "
                "newest 200 of the rules. Since the app started, 0 older events of the target "
                "list and 2 of the rules have gone from it."),
    (3500, 201, "The event history keeps the newest 1,000 events of the target list and the "
                "newest 200 of the rules. Since the app started, 2,500 older events of the "
                "target list and 1 of the rules have gone from it."),
], ids=["none went", "one target event", "two rule events", "thousands"])
def test_the_history_says_how_many_went(hub, added, refused, words):
    _flood(hub, added=added, refused=refused, updated=0)

    assert hub.events.read(0)["message"] == words


class _Notes(dict):
    """A payload that notes whether the history's lock is held each time it is read."""

    def __init__(self, lock, **fields):
        super().__init__(**fields)
        self.lock, self.notes = lock, []

    def get(self, *args):
        self.notes.append(self.lock.locked())
        return super().get(*args)

    def __getitem__(self, key):
        self.notes.append(self.lock.locked())
        return super().__getitem__(key)


def test_a_record_is_made_before_the_history_s_lock_is_taken(hub):
    payload = _Notes(hub.events._lock, mac="AA:BB:CC:DD:EE:01", ssid="lab-ap", rssi=-50,
                     target_type="ap", device_source=SOURCE)

    hub.events.record("target.added", payload)

    assert payload.notes and not any(payload.notes)
    assert len(_records(hub)) == 1


@pytest.fixture
def web(hub, monkeypatch, tmp_path, request):
    """The real app with *hub* as the web runtime puts it, and a signed-in client."""
    from src.core.flash_engine import FlashEngine
    from src.core.lifecycle import CallbackScope
    from src.ui.web.app import create_app

    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    scope = CallbackScope()
    request.addfinalizer(scope.close)
    app, _sio = create_app(hub.dm, FlashEngine(), hub.bus, hub.pool, lifecycle=scope)
    app.config["cc_hub"] = hub
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
    return SimpleNamespace(app=app, client=client)


def test_a_signed_in_session_reads_the_history_after_its_cursor(hub, web, monkeypatch):
    hub.pool.add(_ap("AA:BB:CC:DD:EE:01"))
    hub.pool.add(_ap("AA:BB:CC:DD:EE:02"))
    heard = []
    hub.bus.subscribe("*", lambda topic, _payload: heard.append(topic))
    monkeypatch.setattr(hub.dm, "send_text",
                        lambda *_a, **_f: pytest.fail("a read of the history sent a line"))

    assert web.app.test_client().get("/api/event-log").status_code == 401
    whole = web.client.get("/api/event-log")
    assert whole.status_code == 200
    answer = whole.get_json()
    assert [(r["sequence"], r["topic"], r["key"]) for r in answer["records"]] == [
        (1, "target.added", "AA:BB:CC:DD:EE:01"), (2, "target.added", "AA:BB:CC:DD:EE:02")]
    assert answer == {"kept": True, "records": answer["records"], "latest": 2,
                      "targets": {"limit": 1000, "dropped": 0, "gap": False},
                      "rules": {"limit": 200, "dropped": 0, "gap": False}, "message": None}
    newer = web.client.get("/api/event-log?after=1").get_json()
    assert [r["sequence"] for r in newer["records"]] == [2]
    assert web.client.get("/api/event-log?after=" + "9" * 20).get_json()["records"] == []
    assert heard == []


@pytest.mark.parametrize("after", ["-1", "x", "1.5", "9" * 21, "", " 1", "1\n", "+1",
                                   "١"])
def test_a_cursor_that_is_not_a_whole_number_from_0_is_refused(web, after):
    answer = web.client.get("/api/event-log", query_string={"after": after})

    assert answer.status_code == 400
    assert answer.get_json() == {
        "error": "after is the number of the last record the page holds: a whole number from 0."}


def test_with_no_hub_the_route_says_nothing_is_kept(web):
    web.app.config["cc_hub"] = None

    assert web.client.get("/api/event-log").get_json() == {"kept": False}


def test_no_password_reaches_the_route_s_answer(hub, web, monkeypatch):
    hub.router.add_rule(RoutingRule(name="armed", device_port=PORT, cooldown=0.0,
                                    command_template=f"join -a {{channel}} -p {PASSWORD}",
                                    confirmed=True))
    hub.pool.add(_ap("AA:BB:CC:DD:EE:01"))
    monkeypatch.setattr(hub.dm, "send_text", lambda *_args, **_fields: True)
    hub.pool.add(_ap("AA:BB:CC:DD:EE:02"))
    action = TargetAction(name="Join", description="", command_template=f"join -p {PASSWORD}")
    execute_action(action, PORT, StandIn(), hub.bus, origin=Origin.PERSON)
    capture = CaptureRecord(bssid="aa:bb:cc:dd:ee:01", capture_type="pmkid", ssid="lab-ap")
    hub.captures.add(capture)
    hub.captures.mark_cracked(capture.key, PASSWORD)

    answer = web.client.get("/api/event-log")

    assert [r["topic"] for r in answer.get_json()["records"]] == [
        "target.added", "route.refused", "target.added", "route.fired"]
    assert _four_in_a_row(PASSWORD, answer.get_data(as_text=True)) == []


AP = "AP: {name} BSSID: {mac} Ch: 6 RSSI: -42"
FORGED = AP.format(name="forged", mac="DE:AD:BE:EF:00:99")


def _row(name, mac):
    return (AP.format(name=name, mac=mac) + "\r\n").encode()


@pytest.mark.parametrize("at", ["first", "middle", "last"])
def test_a_name_that_writes_a_row_is_kept_as_the_pool_took_it(hub, monkeypatch, at):
    monkeypatch.setattr(serial_handler, "time", SimpleNamespace(monotonic=lambda: 100.0))
    forging = _row("lab\r\n" + FORGED + "\r\nAP: tail", "DE:AD:BE:EF:00:11")
    rows = [_row("one", "DE:AD:BE:EF:00:21"), _row("two", "DE:AD:BE:EF:00:22")]
    rows.insert({"first": 0, "middle": 1, "last": 2}[at], forging)

    _print(hub, "marauder", get_protocol("marauder"), b"".join(rows))

    added = [r for r in _records(hub) if r["topic"] == "target.added"]
    assert sorted(r["key"] for r in added) == sorted(t.mac for t in hub.pool.all())
    assert "DE:AD:BE:EF:00:99" in {r["key"] for r in added}
    assert {r["source"] for r in added} == {SOURCE}
    assert all(_judge(r) == [] for r in _records(hub))
