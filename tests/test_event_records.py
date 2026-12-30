"""A record names its fields and their bounds, and nothing changes one once it is made. The rule
is held when a class is declared and again when a record is built, so a parser cannot hand on
a dict, an unknown reading as 0, or a number that means nothing without its list run.
"""
from __future__ import annotations

import dataclasses
import logging
from collections.abc import Mapping
from enum import Enum
from typing import Annotated, Any, ClassVar, get_args, get_type_hints

import pytest

from src.core.hearing import Standing
from src.protocols import events
from src.protocols.events import (
    AlprSeen,
    ApListed,
    ApSeen,
    ArmSaid,
    ArmWord,
    AttackStarted,
    AttackStopped,
    BleReport,
    BleSeen,
    BoardSaid,
    ClientSeen,
    Event,
    InfoSaid,
    Length,
    LineKind,
    Mac,
    NfcSeen,
    Range,
    ReportForm,
    RfidSeen,
    Sighting,
    StopAnswer,
    SubGhzSeen,
    TextLine,
    channel_of,
    number_of,
    record,
    rssi_of,
)
from src.ui.web.workspace.kit import commands

ADDRESS = Mac("AA:BB:CC:DD:EE:FF")
ROOTS = (Event, BoardSaid, Sighting)


def made_here() -> list[type]:
    """Every class under Event that events.py declares, but the three roots."""
    return [value for value in vars(events).values()
            if isinstance(value, type) and issubclass(value, Event)
            and value.__module__ == events.__name__ and value not in ROOTS]


#: One good record of each class, as the values it is built from.
GOOD = {
    TextLine: dict(text="hello", kind=LineKind.INFO),
    ApSeen: dict(address=ADDRESS, name="Net", channel=6, rssi=-42, auth="WPA2", band="",
                 run=None, number=None),
    ApListed: dict(run=1, number=4, name="Net", said_address="", channel=6, rssi=-42),
    ClientSeen: dict(address=ADDRESS, ap=None, channel=None, rssi=None, run=None, number=None),
    BleSeen: dict(address=ADDRESS, address_type="", name=None, label="", rssi=-55, company=None,
                  name_hex=None, appearance=None, seen_as=""),
    BleReport: dict(label="Watch", rssi=-60, form=ReportForm.LIVE, run=None, number=None,
                    label_truncated=False),
    AlprSeen: dict(address=ADDRESS, name="", method="", oui="", frequency="", channel=None,
                   rssi=None),
    SubGhzSeen: dict(frequency="433.92MHz", protocol="", code="", rssi=None),
    NfcSeen: dict(uid="04AB", tag_type="", atqa="", sak=""),
    RfidSeen: dict(serial="1234", tag_type="", contents=""),
    ArmSaid: dict(said="armed", token=None, window_s=None),
    AttackStarted: dict(name="the evil portal"),
    AttackStopped: dict(names=("the evil portal",)),
    StopAnswer: dict(words="badble stopped"),
    InfoSaid: dict(fw=None, board=None, chip=None, ui=None, panel=None, target_said=None,
                   ops_ready=None, ops_planned=None, ops_other=None, ops_attach=None, heap=None,
                   proto_version=None, tx=None, capabilities=None, arm=None),
}


def build(kind: type, /, **given):
    """One record of *kind*, good but for what the test gives."""
    return kind(**{**GOOD[kind], **given})


def ap(**given) -> ApSeen:
    return build(ApSeen, **given)


def report(**given) -> BleReport:
    return build(BleReport, **given)


def test_the_module_declares_these_records_under_their_roots():
    assert {kind.__name__ for kind in made_here()} == {
        "TextLine", "ApSeen", "ApListed", "ClientSeen", "BleSeen", "BleReport", "AlprSeen",
        "SubGhzSeen", "NfcSeen", "RfidSeen", "ArmSaid", "AttackStarted", "AttackStopped",
        "StopAnswer", "InfoSaid"}
    assert {kind for kind in made_here() if issubclass(kind, BoardSaid)} == {
        ArmSaid, AttackStarted, AttackStopped, StopAnswer, InfoSaid}
    assert {kind for kind in made_here() if not issubclass(kind, (Sighting, BoardSaid))} == {
        TextLine}


@pytest.mark.parametrize("kind", made_here(), ids=lambda kind: kind.__name__)
def test_every_event_class_in_the_module_was_made_by_record(kind):
    made = kind.__dataclass_params__
    assert (made.frozen, made.kw_only, made.slots) == (True, True, True)
    # The record rule checks what a field holds. A plain dataclass would take anything.
    anything = {field.name: object() for field in dataclasses.fields(kind)}
    with pytest.raises(TypeError, match=rf"^{kind.__name__}\.\w+ "):
        kind(**anything)


@pytest.mark.parametrize("kind", made_here(), ids=lambda kind: kind.__name__)
def test_no_record_has_a_dict_and_none_can_be_changed(kind):
    made = build(kind)

    assert not hasattr(made, "__dict__")
    name = dataclasses.fields(kind)[0].name
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(made, name, getattr(made, name))
    with pytest.raises((AttributeError, TypeError)):
        made.extra = 1
    assert hash(made) == hash(build(kind)) and made == build(kind)


def test_the_three_roots_hold_nothing_and_cannot_be_built():
    for root in ROOTS:
        assert vars(root)["__slots__"] == ()
        with pytest.raises(TypeError, match=root.__name__):
            root()


def test_a_class_under_a_root_that_record_did_not_make_cannot_be_built():
    class Loose(BoardSaid):
        pass

    with pytest.raises(TypeError, match="Loose"):
        Loose()


def test_a_record_takes_its_fields_by_name_only():
    with pytest.raises(TypeError):
        TextLine("hello", LineKind.INFO)


class Colour(Enum):
    RED = "red"


@record
class Inner(Event):
    word: Annotated[str, Length(0, 8)]


def test_a_class_with_a_dict_field_fails_when_it_is_declared():
    with pytest.raises(TypeError, match=r"WithDict\.extra"):
        @record
        class WithDict(Sighting):
            extra: dict


@pytest.mark.parametrize("hint", [
    dict[str, int], list, list[int], set[str], frozenset[str], Any, object, Mapping[str, int],
    tuple, tuple[()], tuple[dict, ...], int | list[int], Annotated[list[int], Range(0, 3)],
    None, complex, type,
], ids=repr)
def test_a_field_built_from_anything_else_fails_when_it_is_declared(hint):
    namespace = {"__annotations__": {"extra": hint}, "__module__": __name__}
    with pytest.raises(TypeError, match=r"Refused\.extra"):
        record(type("Refused", (Sighting,), namespace))


def test_every_kind_of_field_the_rule_takes_can_be_declared_and_built():
    @record
    class Whole(Event):
        text: Annotated[str, Length(1, 4)]
        count: Annotated[int, Range(-9, 9)]
        level: Annotated[int, Range(0, 9)] | None
        ratio: float
        flag: bool
        blob: Annotated[bytes, Length(0, 4)]
        address: Mac
        colour: Colour
        inner: Inner
        words: Annotated[tuple[Annotated[str, Length(0, 4)], ...], Length(0, 3)]
        pair: tuple[Annotated[int, Range(0, 9)], Mac]
        either: Mac | Colour | None
        fixed: ClassVar[int] = 3

    made = Whole(text="abcd", count=-5, level=None, ratio=0.5, flag=True, blob=b"\0",
                 address=ADDRESS, colour=Colour.RED, inner=Inner(word="in"),
                 words=("a", "b"), pair=(1, ADDRESS), either=Colour.RED)

    assert made.inner.word == "in" and made.either is Colour.RED and Whole.fixed == 3
    assert [field.name for field in dataclasses.fields(Whole)] == [
        "text", "count", "level", "ratio", "flag", "blob", "address", "colour", "inner",
        "words", "pair", "either"]
    for wrong in (dict(words=["a"]), dict(words=("a", 5)), dict(pair=(1,)),
                  dict(pair=(1, "AA:BB:CC:DD:EE:FF")), dict(inner=Colour.RED),
                  dict(either="red"), dict(ratio=1), dict(blob="text"), dict(count=None)):
        with pytest.raises(TypeError, match=r"^Whole\.\w+ "):
            dataclasses.replace(made, **wrong)
    with pytest.raises(ValueError, match=r"^Whole\.words "):
        dataclasses.replace(made, words=("abcde",))


@pytest.mark.parametrize("hint", [
    int, int | None, bytes, bytes | None, Annotated[bytes, "a note is not a length"],
    tuple[Annotated[int, Range(0, 9)], ...], tuple[Mac, ...] | None, tuple[int, Mac],
    Annotated[tuple[int, ...], Length(0, 4)], Annotated[tuple[bytes, ...], Length(0, 4)],
    tuple[tuple[Mac, ...], Mac],
], ids=repr)
def test_a_field_that_can_grow_and_states_no_bound_fails_when_it_is_declared(hint):
    namespace = {"__annotations__": {"extra": hint}, "__module__": __name__}
    with pytest.raises(TypeError, match=r"Unbounded\.extra .*(Range|Length)"):
        record(type("Unbounded", (Sighting,), namespace))


def test_bytes_and_a_tuple_of_any_number_hold_no_more_than_they_state():
    @record
    class Bounded(Sighting):
        blob: Annotated[bytes, Length(1, 4)]
        places: Annotated[tuple[Mac, ...], Length(0, 2)]

    assert Bounded(blob=b"abcd", places=(ADDRESS, ADDRESS)).places == (ADDRESS, ADDRESS)
    for given in (dict(blob=b"", places=()), dict(blob=b"abcde", places=()),
                  dict(blob=b"a", places=(ADDRESS,) * 3)):
        with pytest.raises(ValueError, match=r"^Bounded\.(blob|places) "):
            Bounded(**given)
    assert Bounded.of("a_parser", blob=b"a" * 4096, places=()) is None


def test_a_bare_str_field_fails_when_it_is_declared():
    with pytest.raises(TypeError, match=r"Bare\.name .*Length"):
        @record
        class Bare(Sighting):
            name: str

    with pytest.raises(TypeError, match=r"Bare\.name .*Length"):
        @record
        class Bare(Sighting):  # noqa: F811
            name: Annotated[str, "a note is not a length"] | None


@pytest.mark.parametrize("hint", [
    Annotated[str, Range(0, 3)], Annotated[int, Length(0, 3)], Annotated[bool, Range(0, 1)],
    Annotated[Mac, Length(17, 17)], Annotated[int | None, Range(0, 3)],
    Annotated[tuple[int, ...], Range(0, 3)], Annotated[str, Length(0, 3), Length(0, 4)],
    Annotated[bytes, Range(0, 3)], Annotated[float, Length(0, 3)],
    Annotated[tuple[Mac, Mac], Length(0, 2)], Annotated[int, Range(0, 3), Range(0, 4)],
], ids=repr)
def test_a_bound_on_a_field_it_cannot_bound_fails_when_it_is_declared(hint):
    namespace = {"__annotations__": {"extra": hint}, "__module__": __name__}
    with pytest.raises(TypeError, match=r"Bound\.extra"):
        record(type("Bound", (Sighting,), namespace))


def test_a_class_with_a_field_named_data_fails_when_it_is_declared():
    with pytest.raises(TypeError, match=r"Named\.data"):
        @record
        class Named(Sighting):
            data: Annotated[str, Length(0, 8)]


@pytest.mark.parametrize("name", ["event_type", "raw", "OLD", "OLD_KEYS", "check", "of"])
def test_a_field_with_a_name_the_old_view_or_the_rule_uses_fails(name):
    namespace = {"__annotations__": {name: "int"}, "__module__": __name__}
    with pytest.raises(TypeError, match=rf"Named\.{name}"):
        record(type("Named", (Sighting,), namespace))


def _text_fields_named_kind() -> list[str]:
    found = []
    for kind in made_here():
        hint = get_type_hints(kind).get("kind")
        if hint is str or str in get_args(hint):
            found.append(f"{kind.__name__}.kind")
    return found


def test_no_record_says_what_kind_it_is_in_text():
    assert _text_fields_named_kind() == []
    assert BleSeen(**{**GOOD[BleSeen], "seen_as": "airtag"}).data["kind"] == "airtag"
    assert "kind" in {field.name for field in dataclasses.fields(TextLine)}, "an enum may"


@pytest.mark.parametrize("hint", [
    Annotated[str, Length(0, 8)], Annotated[str, Length(0, 8)] | None,
    tuple[Annotated[str, Length(0, 8)], ...], Colour | Annotated[str, Length(0, 8)],
], ids=repr)
def test_a_text_field_named_kind_fails_when_it_is_declared(hint):
    namespace = {"__annotations__": {"kind": hint}, "__module__": __name__}
    with pytest.raises(TypeError, match=r"Kinded\.kind "):
        record(type("Kinded", (Sighting,), namespace))


def test_the_old_names_may_be_stated_as_class_attributes_with_their_types():
    @record
    class Stated(Event):
        OLD: ClassVar[str] = "stated"
        OLD_KEYS: ClassVar[dict] = {"word": "w"}
        word: Annotated[str, Length(0, 8)]

    assert Stated(word="x").event_type == "stated" and Stated(word="x").data == {"w": "x"}


def test_a_class_with_both_roots_above_it_fails_when_it_is_declared():
    with pytest.raises(TypeError, match=r"Both .*Sighting.*BoardSaid"):
        @record
        class Both(Sighting, BoardSaid):
            pass

    @record
    class Said(BoardSaid):
        pass

    with pytest.raises(TypeError, match=r"Later .*Sighting.*BoardSaid"):
        @record
        class Later(Said, Sighting):
            pass


def test_a_class_that_is_not_under_event_fails_when_it_is_declared():
    with pytest.raises(TypeError, match=r"Apart .*Event"):
        @record
        class Apart:
            count: Annotated[int, Range(0, 9)]


def test_old_keys_that_name_no_field_fail_when_the_class_is_declared():
    with pytest.raises(TypeError, match=r"Keyed\.OLD_KEYS .*nmae"):
        @record
        class Keyed(Sighting):
            OLD_KEYS = {"nmae": "ssid"}
            name: Annotated[str, Length(0, 8)]

    with pytest.raises(TypeError, match=r"Keyed\.OLD_KEYS"):
        @record
        class Keyed(Sighting):  # noqa: F811
            OLD_KEYS = [("name", "ssid")]
            name: Annotated[str, Length(0, 8)]


def test_an_annotation_that_names_nothing_fails_when_the_class_is_declared():
    with pytest.raises(TypeError, match=r"Lost"):
        @record
        class Lost(Sighting):
            count: NoSuchType  # noqa: F821


def test_a_record_states_a_rule_between_fields_in_check_and_nowhere_else():
    with pytest.raises(TypeError, match=r"Own .*check"):
        @record
        class Own(Sighting):
            count: Annotated[int, Range(0, 9)]

            def __post_init__(self):
                pass


def test_a_method_that_calls_super_with_no_arguments_fails_when_the_class_is_declared():
    # A slotted dataclass is a new class, so such a call would fail when it is made.
    with pytest.raises(TypeError, match=r"Calls\.check .*super"):
        @record
        class Calls(Sighting):
            count: Annotated[int, Range(0, 9)]

            def check(self):
                super().__init__()

    with pytest.raises(TypeError, match=r"Calls\.words .*super"):
        @record
        class Calls(Sighting):  # noqa: F811
            count: Annotated[int, Range(0, 9)]

            @property
            def words(self):
                return super().__repr__()


def test_a_subclass_of_a_record_is_checked_with_its_fields():
    @record
    class Base(Sighting):
        OLD = "base"
        OLD_KEYS = {"count": "n"}
        count: Annotated[int, Range(0, 9)]

        def check(self):
            if self.count == 7:
                raise ValueError("Base takes no 7")

    @record
    class More(Base):
        OLD = "more"
        word: Annotated[str, Length(0, 4)]

    assert More(count=1, word="a").data == {"n": 1} and More(count=1, word="a").event_type == "more"
    with pytest.raises(ValueError, match=r"^More\.count "):
        More(count=10, word="a")
    with pytest.raises(ValueError, match=r"^More\.check\(\) ") as refused:
        More(count=7, word="a")
    assert "no 7" in str(refused.value.__cause__)
    with pytest.raises(TypeError, match=r"^More\.word "):
        More(count=1, word=None)


@pytest.mark.parametrize("field, value", [
    ("rssi", True), ("rssi", -42.0), ("rssi", "-42"), ("channel", False), ("number", True),
    ("run", 1.0),
])
def test_a_bool_or_anything_not_exactly_an_int_is_refused_where_a_number_is_expected(field, value):
    given = {"run": 1, "number": 1, field: value}
    with pytest.raises(TypeError, match=rf"^ApSeen\.{field} "):
        ap(**given)


@pytest.mark.parametrize("given", [
    dict(address="AA:BB:CC:DD:EE:FF"), dict(address=None), dict(name=5), dict(name=ADDRESS),
    dict(name_incomplete=1), dict(rogue=None), dict(auth=None), dict(band=b""),
])
def test_a_field_holds_exactly_its_type(given):
    (field,) = given
    with pytest.raises(TypeError, match=rf"^ApSeen\.{field} "):
        ap(**given)


def test_an_enum_field_holds_its_enum_and_not_the_value_of_one():
    with pytest.raises(TypeError, match=r"^TextLine\.kind "):
        TextLine(text="x", kind="info")
    with pytest.raises(TypeError, match=r"^BleReport\.form "):
        report(form=LineKind.INFO)


@pytest.mark.parametrize("given", [
    dict(rssi=128), dict(rssi=-129), dict(channel=0), dict(channel=1_000_000_000),
    dict(run=-1, number=1), dict(run=1, number=1_000_000_000), dict(name="x" * 65),
    dict(auth="x" * 161), dict(band="x" * 33),
])
def test_a_value_outside_its_range_or_length_is_refused(given):
    with pytest.raises(ValueError, match=r"^ApSeen\.\w+ "):
        ap(**given)


def test_the_bounds_of_the_first_records_are_the_stated_ones():
    assert ap(rssi=-128, channel=999_999_999, name="x" * 64, auth="x" * 160).rssi == -128
    assert TextLine(text="x" * 65536, kind=LineKind.ERROR).event_type == "error"
    with pytest.raises(ValueError, match=r"^TextLine\.text "):
        TextLine(text="x" * 65537, kind=LineKind.INFO)
    with pytest.raises(ValueError, match=r"^BleReport\.label "):
        report(label="")
    with pytest.raises(ValueError, match=r"^BleReport\.label "):
        report(label="x" * 257)
    with pytest.raises(ValueError, match=r"^BleSeen\.company "):
        build(BleSeen, company=65536)
    with pytest.raises(ValueError, match=r"^BleSeen\.appearance "):
        build(BleSeen, appearance=-1)
    with pytest.raises(ValueError, match=r"^BleSeen\.seen_as "):
        build(BleSeen, seen_as="x" * 33)
    with pytest.raises(ValueError, match=r"^ApListed\.said_address "):
        build(ApListed, said_address="x" * 33)
    for kind, field in ((SubGhzSeen, "frequency"), (NfcSeen, "uid"), (RfidSeen, "serial")):
        with pytest.raises(ValueError, match=rf"^{kind.__name__}\.{field} "):
            build(kind, **{field: ""})


def lengths(hint: object):
    """Each Length a field of type *hint* states for its text."""
    stated = get_args(hint)
    if stated and stated[0] is str:
        yield from (note for note in stated[1:] if isinstance(note, Length))
    else:
        for part in stated:
            yield from lengths(part)


#: The fields whose value is what a whole line carried, so the line's own bound is theirs.
WHOLE_LINE = {("TextLine", "text"), ("SubGhzSeen", "code"), ("RfidSeen", "serial"),
              ("RfidSeen", "contents")}


def test_only_a_field_that_takes_what_a_whole_line_carried_has_the_bound_of_a_line():
    most = {(kind.__name__, field): length.hi for kind in made_here()
            for field, hint in get_type_hints(kind, include_extras=True).items()
            for length in lengths(hint)}

    assert {where for where, hi in most.items() if hi > 256} == WHOLE_LINE
    assert {most[where] for where in WHOLE_LINE} == {65536}


@pytest.mark.parametrize("kind, field, most", [
    (ApSeen, "auth", 160), (ApSeen, "band", 32), (AlprSeen, "name", 64),
    (AlprSeen, "method", 64), (AlprSeen, "oui", 32), (AlprSeen, "frequency", 32),
    (SubGhzSeen, "frequency", 32), (SubGhzSeen, "protocol", 64), (NfcSeen, "uid", 32),
    (NfcSeen, "tag_type", 64), (NfcSeen, "atqa", 32), (NfcSeen, "sak", 32),
    (RfidSeen, "tag_type", 64),
])
def test_a_field_that_is_no_whole_line_takes_what_its_kind_of_value_needs(kind, field, most):
    assert getattr(build(kind, **{field: "x" * most}), field) == "x" * most
    with pytest.raises(ValueError, match=rf"^{kind.__name__}\.{field} "):
        build(kind, **{field: "x" * (most + 1)})


def test_what_a_refusal_says_holds_nothing_of_the_value():
    for given in (dict(name="Secret Net" * 7), dict(auth=["Secret Net"]), dict(rssi=4242)):
        with pytest.raises((TypeError, ValueError)) as refused:
            ap(**given)
        assert "Secret" not in str(refused.value) and "4242" not in str(refused.value)
    said = set()
    for name in ("n" * 65, "n" * 6500):
        with pytest.raises(ValueError) as refused:
            ap(name=name)
        said.add(str(refused.value))
    assert len(said) == 1, "what a refusal says changes with the value it refuses"


class Refusals:
    """What the records module has logged as refused while a test ran."""

    def __init__(self, caplog) -> None:
        self._caplog = caplog
        #: Set by the test that makes a record refuse on purpose.
        self.meant = False

    def __call__(self) -> list[str]:
        return [entry.getMessage() for entry in self._caplog.get_records("call")
                if entry.name == events.__name__]


@pytest.fixture
def refusals(monkeypatch, caplog):
    """The refusals logged in this test alone: none counts as already said."""
    monkeypatch.setattr(events, "_told", set())
    caplog.set_level(logging.ERROR, logger=events.__name__)
    return Refusals(caplog)


@pytest.mark.parametrize("kind", [ApSeen, ApListed, ClientSeen, BleSeen, BleReport, TextLine,
                                  ArmSaid, AttackStarted, AttackStopped, StopAnswer, InfoSaid])
def test_of_gives_the_record_its_class_builds_and_logs_nothing(kind, refusals):
    made = kind.of("a_parser", **GOOD[kind])

    assert type(made) is kind and made == kind(**GOOD[kind])
    assert refusals() == []


def test_of_gives_none_for_what_a_record_refuses_and_says_each_refusal_once(refusals, caplog):
    long = {**GOOD[ApSeen], "name": "Secret Marker " * 5}

    assert ApSeen.of("ap_found", **long) is None
    assert ApSeen.of("ap_found", **{**long, "name": "another name " * 9}) is None
    said = refusals()
    assert len(said) == 1, "a board that repeats one line filled the log"
    assert "ap_found" in said[0] and "ApSeen.name" in said[0]

    assert ApSeen.of("rogue_ap", **long) is None
    assert len(refusals()) == 1, "one refusal was said again for each builder that met it"
    assert ApSeen.of("ap_found", **{**GOOD[ApSeen], "auth": ["Secret Marker"]}) is None
    assert ApSeen.of("ap_found", **{**GOOD[ApSeen], "rssi": 4242}) is None
    assert ApSeen.of("ap_found", **{**GOOD[ApSeen], "run": 4}) is None
    assert ApSeen.of("ap_found", **{**GOOD[ApSeen], "run": 5}) is None
    assert [line.partition(": ")[2].split()[0] for line in refusals()] == [
        "ApSeen.name", "ApSeen.auth", "ApSeen.rssi", "ApSeen.check()"]
    assert all(entry.levelno == logging.ERROR for entry in caplog.records)
    assert "Secret" not in caplog.text and "4242" not in caplog.text


def test_of_lets_a_fault_of_its_caller_raise_as_python_raises_it(refusals):
    with pytest.raises(TypeError, match="unexpected keyword argument 'nmae'") as fault:
        ApSeen.of("a_parser", **GOOD[ApSeen], nmae="Net")
    assert type(fault.value) is TypeError
    without = {field: value for field, value in GOOD[ApSeen].items() if field != "rssi"}
    with pytest.raises(TypeError, match="missing 1 required keyword-only argument: 'rssi'"):
        ApSeen.of("a_parser", **without)
    with pytest.raises(TypeError, match="was not made by record"):
        Sighting.of("a_parser")

    assert refusals() == [] and events._told == set()


def test_a_keyword_made_from_what_a_board_gave_raises_and_none_is_remembered(refusals):
    for at in range(40):
        with pytest.raises(TypeError) as fault:
            ApSeen.of("a_parser", **GOOD[ApSeen], **{f"Secret Marker {at}": at})
        assert type(fault.value) is TypeError

    assert refusals() == [] and events._told == set()


@pytest.mark.parametrize("fault", [TypeError, KeyError, AttributeError, RuntimeError])
def test_of_lets_a_fault_inside_a_check_raise(fault, refusals):
    @record
    class Faulty(Sighting):
        count: Annotated[int, Range(0, 9)]

        def check(self):
            raise fault("the check itself is wrong")

    with pytest.raises(fault, match="the check itself is wrong"):
        Faulty.of("a_parser", count=1)
    assert refusals() == [] and events._told == set()


def test_what_of_remembers_is_the_class_the_field_and_the_rule(refusals):
    assert ApSeen.of("ap_found", **{**GOOD[ApSeen], "name": "Secret Marker " * 5}) is None
    assert ApSeen.of("ap_found", **{**GOOD[ApSeen], "auth": ["Secret Marker"]}) is None
    assert ApSeen.of("ap_found", **{**GOOD[ApSeen], "rssi": 4242}) is None
    assert ApSeen.of("ap_found", **{**GOOD[ApSeen], "run": 4}) is None

    assert events._told == {("ApSeen", "name", "length"), ("ApSeen", "auth", "kind"),
                            ("ApSeen", "rssi", "range"), ("ApSeen", "check()", "check")}


def test_the_name_a_builder_gives_itself_cannot_grow_what_of_remembers(refusals):
    long = {**GOOD[ApSeen], "name": "n" * 65}
    for at in range(40):
        assert ApSeen.of(f"parser_{at}", **long) is None

    assert len(events._told) == 1, "each name a builder gave was kept for the life of the process"
    assert len(refusals()) == 1 and "parser_0" in refusals()[0]


@pytest.mark.parametrize("source", [
    "", "Ap Found", "ap found", "AP_FOUND", "9lives", "ap\nfound", "x" * 33,
    "[WIFI] SSID: Secret Marker", b"ap_found", None, 4, type("Named", (str,), {})("ap_found"),
], ids=repr)
def test_of_raises_for_a_name_of_its_builder_that_is_no_short_plain_word(source, refusals):
    for fields in (GOOD[ApSeen], {**GOOD[ApSeen], "name": "n" * 65}):
        with pytest.raises(ValueError) as fault:
            ApSeen.of(source, **fields)
        assert "Secret" not in str(fault.value)

    assert refusals() == [] and events._told == set()


def test_a_check_that_quotes_what_it_refuses_leaves_the_log_and_the_door_clean(refusals, caplog):
    @record
    class Quoting(Sighting):
        word: Annotated[str, Length(0, 64)]

        def check(self):
            if "Secret" in self.word:
                raise ValueError(f"Quoting takes no {self.word!r}")

    assert Quoting.of("a_parser", word="Secret Marker") is None
    assert Quoting.of("a_parser", word="Secret Marker, again") is None

    assert events._told == {("Quoting", "check()", "check")}
    assert len(refusals()) == 1 and "a_parser" in refusals()[0] and "Quoting" in refusals()[0]
    assert "Secret" not in caplog.text
    assert not any("Secret" in repr(vars(entry)) for entry in caplog.records)
    with pytest.raises(ValueError, match=r"^Quoting\.check\(\) ") as refused:
        Quoting(word="Secret Marker")
    assert "Secret" not in str(refused.value)
    assert "Secret Marker" in str(refused.value.__cause__), "a traceback still says which rule"


def test_what_a_refusal_says_holds_nothing_of_the_kind_of_value_it_refused(refusals, caplog):
    kind = type("SecretMarker", (), {})

    assert ApSeen.of("ap_found", **{**GOOD[ApSeen], "auth": kind()}) is None
    assert len(refusals()) == 1 and "Secret" not in caplog.text
    for given in (dict(auth=kind()), dict(name=kind()), dict(address=kind()), dict(rssi=kind())):
        with pytest.raises(TypeError, match=r"^ApSeen\.\w+ ") as refused:
            ap(**given)
        assert "Secret" not in str(refused.value)


def test_an_unknown_reading_is_none_and_never_a_stand_in():
    seen = ap(name=None, channel=None, rssi=None)

    assert (seen.name, seen.channel, seen.rssi, seen.run, seen.number) == (None,) * 5
    assert seen.data == {"bssid": "AA:BB:CC:DD:EE:FF", "name_incomplete": False,
                         "encryption": "WPA2", "band": ""}
    assert ap(name="").name == "", "a network that hides its name is not an unknown one"
    assert ap(rssi=0).data["rssi"] == 0, "a reading of nought is a reading"


@pytest.mark.parametrize("kind", [ApSeen, ClientSeen])
@pytest.mark.parametrize("given", [dict(run=None, number=3), dict(run=2, number=None)])
def test_a_number_without_its_run_is_refused_and_so_is_a_run_alone(kind, given):
    with pytest.raises(ValueError, match=rf"^{kind.__name__}\.check\(\) ") as refused:
        build(kind, **given)
    assert "a run and a number together" in str(refused.value.__cause__)
    assert build(kind, run=2, number=3).number == 3
    assert build(kind, run=None, number=None).number is None


def test_a_listed_access_point_needs_both_its_run_and_its_number():
    for given in (dict(run=None), dict(number=None)):
        with pytest.raises(TypeError, match=r"^ApListed\.(run|number) "):
            build(ApListed, **given)
    assert "address" not in {field.name for field in dataclasses.fields(ApListed)}


@pytest.mark.parametrize("given", [
    dict(form=ReportForm.LIST, run=None, number=None), dict(form=ReportForm.LIST, run=4),
    dict(form=ReportForm.LIST, number=0), dict(form=ReportForm.LIVE, run=4, number=0),
    dict(form=ReportForm.LIVE, number=0), dict(form=ReportForm.LIVE, run=4),
])
def test_a_list_report_needs_both_and_a_live_one_takes_neither(given):
    with pytest.raises(ValueError, match=r"^BleReport\.check\(\) "):
        report(**given)


def test_a_report_has_no_address_and_needs_its_signal():
    assert "address" not in {field.name for field in dataclasses.fields(BleReport)}
    with pytest.raises(TypeError, match=r"^BleReport\.rssi "):
        report(rssi=None)
    assert report(form=ReportForm.LIST, run=4, number=0).number == 0


def test_mac_of_gives_one_form_for_the_three_spellings():
    spelled = ("aa:bb:cc:dd:ee:ff", "AA-BB-CC-DD-EE-FF", "aabbccDDEEFF", "  Aa:bB:cc:dd:ee:ff\t",
               "AA:BB:CC:DD:EE:FF")

    assert {Mac.of(text) for text in spelled} == {ADDRESS}
    assert all(type(Mac.of(text)) is Mac for text in spelled)
    assert Mac.of(ADDRESS) == ADDRESS


@pytest.mark.parametrize("value", [
    "aa:bb:cc:dd:ee", "aa:bb:cc:dd:ee:ff:00", "aa:bb:cc-dd-ee-ff", "aabb.ccdd.eeff",
    "aabbccddeef", "aa:bb:cc:dd:ee:fg", "", "   ", "aa:bb:cc:dd:ee:f", "a:bb:cc:dd:ee:ff",
    "aa bb cc dd ee ff", "٠٠:٠٠:٠٠:٠٠:٠٠:٠٠", "AABBCCDDEEFF12345", None, 0, 187723572702975,
    b"aa:bb:cc:dd:ee:ff", ["aa:bb:cc:dd:ee:ff"], 1.5, True,
])
def test_mac_of_gives_none_for_anything_else_and_never_raises(value):
    assert Mac.of(value) is None


@pytest.mark.parametrize("value", [
    "aa:bb:cc:dd:ee:ff", "AA-BB-CC-DD-EE-FF", "AABBCCDDEEFF", " AA:BB:CC:DD:EE:FF",
    "AA:BB:CC:DD:EE:FF\n", "AA:BB:CC:DD:EE", "", None, 5,
])
def test_a_mac_is_built_only_from_its_one_form(value):
    with pytest.raises(ValueError):
        Mac(value)


def test_a_mac_is_text_with_no_dict():
    assert ADDRESS == "AA:BB:CC:DD:EE:FF" and isinstance(ADDRESS, str)
    assert not hasattr(ADDRESS, "__dict__")
    assert {ADDRESS: 1}["AA:BB:CC:DD:EE:FF"] == 1


@pytest.mark.parametrize("read, value, expected", [
    (rssi_of, -42, -42), (rssi_of, -128, -128), (rssi_of, 127, 127), (rssi_of, 0, 0),
    (rssi_of, -42.0, -42), (rssi_of, " -42 ", -42), (rssi_of, "+7", 7), (rssi_of, "007", 7),
    (channel_of, 1, 1), (channel_of, 999_999_999, 999_999_999), (channel_of, "149", 149),
    (number_of, 0, 0), (number_of, 999_999_999, 999_999_999), (number_of, "0", 0),
    (number_of, 12.0, 12),
])
def test_a_whole_number_in_range_is_read(read, value, expected):
    assert read(value) == expected and type(read(value)) is int


@pytest.mark.parametrize("read, value", [
    (rssi_of, True), (rssi_of, False), (rssi_of, -42.5), (rssi_of, "-42.0"), (rssi_of, "-42dBm"),
    (rssi_of, ""), (rssi_of, None), (rssi_of, 128), (rssi_of, -129), (rssi_of, float("nan")),
    (rssi_of, float("inf")), (rssi_of, 1e300), (rssi_of, [1]), (rssi_of, {"rssi": 1}),
    (rssi_of, b"-42"), (rssi_of, "٤٢"), (rssi_of, "1e2"), (rssi_of, "0x10"),
    (rssi_of, "9" * 5000), (rssi_of, "- 42"), (rssi_of, "4 2"),
    (channel_of, 0), (channel_of, -1), (channel_of, 1_000_000_000), (channel_of, True),
    (channel_of, "0"), (channel_of, 6.5),
    (number_of, -1), (number_of, 1_000_000_000), (number_of, True), (number_of, "-0.5"),
])
def test_a_bool_a_fraction_other_text_and_a_value_out_of_range_read_as_none(read, value):
    assert read(value) is None


def _refuses(*args, **kwargs):
    raise RuntimeError("a method of the value's own class was called")


def odd(base: type, *methods: str) -> type:
    """A class under *base* whose *methods* raise, with the comparisons and the ways of
    reading one as text, as a number or as a flag raising too."""
    always = ("__eq__", "__ne__", "__lt__", "__le__", "__gt__", "__ge__", "__bool__", "__str__",
              "__repr__", "__format__", "__int__", "__index__", "__float__", "__len__")
    return type("Odd" + base.__name__.title(), (base,), dict.fromkeys(always + methods, _refuses))


OddText = odd(str, "strip", "lower", "upper", "replace", "isprintable", "__getitem__",
              "__iter__", "__contains__")
OddWhole = odd(int, "__abs__", "__neg__", "__trunc__")
OddFraction = odd(float, "is_integer", "__abs__", "__neg__", "__trunc__")


@pytest.mark.parametrize("read", [Mac.of, rssi_of, channel_of, number_of],
                         ids=["Mac.of", "rssi_of", "channel_of", "number_of"])
@pytest.mark.parametrize("make", [
    lambda: OddText("AA:BB:CC:DD:EE:FF"), lambda: OddText("7"), lambda: OddWhole(7),
    lambda: OddFraction(7.0),
], ids=["an address of its own class", "text of its own class", "a number of its own class",
        "a fraction of its own class"])
def test_a_value_of_a_class_of_its_own_reads_as_none_and_none_of_its_methods_is_called(
        read, make):
    assert read(make()) is None


def test_the_old_view_gives_each_field_with_an_old_key_under_it():
    seen = ap(run=2, number=5, name_incomplete=True)

    assert seen.event_type == "ap_found"
    assert seen.data == {"bssid": "AA:BB:CC:DD:EE:FF", "ssid": "Net", "name_incomplete": True,
                         "channel": 6, "rssi": -42, "encryption": "WPA2", "band": "", "run": 2,
                         "index": 5}
    assert type(seen.data["bssid"]) is str, "a Mac is given as plain text"
    assert "rogue" not in seen.data


def test_data_is_a_new_dict_on_each_read():
    seen = ap()
    first = seen.data
    first["bssid"] = "changed"
    first["more"] = 1

    assert seen.data == ap().data and seen.address == ADDRESS


def test_old_keys_cannot_be_changed_on_the_class():
    with pytest.raises(TypeError):
        ApSeen.OLD_KEYS["rogue"] = "rogue"


def test_data_leaves_out_a_none_field():
    seen = build(ClientSeen)

    assert seen.data == {"client_mac": "AA:BB:CC:DD:EE:FF"}
    assert build(ClientSeen, ap=Mac("11:22:33:44:55:66"), rssi=-50).data == {
        "client_mac": "AA:BB:CC:DD:EE:FF", "ap_mac": "11:22:33:44:55:66", "rssi": -50}


def test_a_report_gives_addressable_as_false_and_its_form_by_value():
    assert report().data == {"label": "Watch", "rssi": -60, "format": "live",
                             "label_truncated": False, "addressable": False}
    listed = report(form=ReportForm.LIST, run=4, number=0)
    assert listed.event_type == "ble_observation"
    assert listed.data == {"label": "Watch", "rssi": -60, "format": "list", "reported_index": 0,
                           "label_truncated": False, "addressable": False}


def test_a_rogue_access_point_gives_the_old_name_rogue_ap():
    assert ap(rogue=True).event_type == "rogue_ap"
    assert ap(rogue=False).event_type == "ap_found"
    assert ap(rogue=True).data == ap().data


def test_a_text_line_gives_the_old_name_of_its_kind():
    assert [TextLine(text="x", kind=kind).event_type for kind in LineKind] == [
        "info", "status", "warning", "error"]
    assert TextLine(text="x", kind=LineKind.STATUS).data == {"message": "x"}


def test_subghz_and_rfid_give_the_old_key_data():
    signal = SubGhzSeen(frequency="433.92MHz", protocol="ASK", code="AA BB", rssi=None)
    tag = RfidSeen(serial="1234", tag_type="EM4100", contents="DE AD")

    assert signal.event_type == "subghz_found"
    assert signal.data == {"frequency": "433.92MHz", "modulation": "ASK", "data": "AA BB"}
    assert tag.event_type == "rfid_found"
    assert tag.data == {"uid": "1234", "rfid_type": "EM4100", "data": "DE AD"}


def test_the_other_first_records_give_their_old_names_and_keys():
    listed = ApListed(run=1, number=4, name="Net", said_address="aa:bb", channel=6, rssi=None)
    device = BleSeen(address=ADDRESS, address_type="random", name=None, label="", rssi=-55,
                     name_hex=None, company=76, appearance=64, seen_as="airtag", tracker=True)
    camera = AlprSeen(address=ADDRESS, name="Flock-1", method="oui", oui="B4:1E:52",
                      frequency="2412", channel=1, rssi=-70)
    tag = NfcSeen(uid="04AB", tag_type="NTAG215", atqa="0044", sak="00")

    assert (listed.event_type, device.event_type, camera.event_type, tag.event_type) == (
        "ap_found", "ble_found", "alpr_found", "nfc_found")
    assert listed.data == {"run": 1, "index": 4, "ssid": "Net", "name_incomplete": False,
                           "said_bssid": "aa:bb", "channel": 6}
    assert device.data == {"mac": "AA:BB:CC:DD:EE:FF", "type": "random",
                           "name_incomplete": False, "label": "", "label_incomplete": False,
                           "rssi": -55, "company": 76, "appr": 64, "kind": "airtag",
                           "tracker": True}
    assert camera.data == {"mac": "AA:BB:CC:DD:EE:FF", "ssid": "Flock-1",
                           "detection_method": "oui", "oui": "B4:1E:52", "frequency": "2412",
                           "channel": 1, "rssi": -70}
    assert tag.data == {"uid": "04AB", "nfc_type": "NTAG215", "atqa": "0044", "sak": "00"}


def test_only_the_stated_flags_and_a_standing_have_a_default():
    defaults = {(kind.__name__, field.name): field.default for kind in made_here()
                for field in dataclasses.fields(kind) if field.default is not dataclasses.MISSING}

    assert defaults == {("ApSeen", "name_incomplete"): False, ("ApSeen", "rogue"): False,
                        ("ApListed", "name_incomplete"): False,
                        ("BleSeen", "name_incomplete"): False,
                        ("BleSeen", "label_incomplete"): False, ("BleSeen", "tracker"): False,
                        ("ArmSaid", "standing"): Standing.UNASKED,
                        ("AttackStopped", "standing"): Standing.UNASKED,
                        ("StopAnswer", "standing"): Standing.UNASKED,
                        ("InfoSaid", "standing"): Standing.UNASKED}


MOST = 999_999_999
OPS = ("ops_ready", "ops_planned", "ops_other")


@pytest.mark.parametrize("kind, field, least, most", [
    (ArmSaid, "said", 1, 32), (AttackStarted, "name", 1, 64), (StopAnswer, "words", 1, 256),
    *((InfoSaid, field, 0, 64)
      for field in ("fw", "board", "chip", "ui", "panel", "target_said")),
    (InfoSaid, "arm", 1, 32)])
def test_the_text_of_what_a_board_says_is_held_at_its_bounds(kind, field, least, most):
    for size in (least, most):
        assert getattr(build(kind, **{field: "x" * size}), field) == "x" * size
    for size in {least - 1, most + 1} - {-1}:
        with pytest.raises(ValueError, match=rf"^{kind.__name__}\.{field} "):
            build(kind, **{field: "x" * size})


@pytest.mark.parametrize("kind, field, least, most", [
    (ArmSaid, "token", 0, MOST), (ArmSaid, "window_s", 1, 86_400),
    *((InfoSaid, field, 0, MOST) for field in (*OPS, "ops_attach", "heap", "proto_version"))])
def test_the_numbers_a_board_says_are_held_at_their_bounds(kind, field, least, most):
    beside = dict.fromkeys(OPS, 1) if field in OPS else {}
    for number in (least, most):
        assert getattr(build(kind, **{**beside, field: number}), field) == number
    for number in (least - 1, most + 1):
        with pytest.raises(ValueError, match=rf"^{kind.__name__}\.{field} "):
            build(kind, **{**beside, field: number})
    with pytest.raises(TypeError, match=rf"^{kind.__name__}\.{field} "):
        build(kind, **{**beside, field: True})


@pytest.mark.parametrize("kind, field, least, most, longest", [
    (AttackStopped, "names", 1, 16, 64), (InfoSaid, "capabilities", 0, 64, 32)])
def test_the_lists_a_board_says_are_held_at_their_bounds(kind, field, least, most, longest):
    for given in (("x",) * least, ("x" * longest,) * most):
        assert getattr(build(kind, **{field: given}), field) == given
    for given in (("x",) * (most + 1), ("",), ("x" * (longest + 1),), *([()] if least else [])):
        with pytest.raises(ValueError, match=rf"^{kind.__name__}\.{field} "):
            build(kind, **{field: given})


@pytest.mark.parametrize("said, word", [
    ("safe", ArmWord.SAFE), ("pending", ArmWord.PENDING), ("armed", ArmWord.ARMED),
    ("tx_disabled", ArmWord.TX_DISABLED), ("cooling", ArmWord.OTHER), ("ARMED", ArmWord.OTHER),
    ("other", ArmWord.OTHER)])
def test_the_word_of_the_gate_is_read_from_what_the_board_printed(said, word):
    made = build(ArmSaid, said=said)
    assert (made.word, made.said) == (word, said)


@pytest.mark.parametrize("kind", [ArmSaid, AttackStopped, StopAnswer, InfoSaid])
def test_a_standing_is_the_enum_and_no_word_a_line_could_hold(kind, refusals):
    for given in ("taken", None, True, {"answer": {}}):
        assert kind.of("a_parser", **GOOD[kind], standing=given) is None
    assert events._told == {(kind.__name__, "standing", "kind")}
    assert build(kind, standing=Standing.TAKEN).standing is Standing.TAKEN


@pytest.mark.parametrize("given", [
    dict(zip(OPS, row, strict=True)) for row in (
        (1, None, None), (None, 1, None), (None, None, 1), (1, 1, None), (1, None, 1),
        (None, 1, 1))], ids=str)
def test_the_three_counts_of_operations_come_together_or_not_at_all(given, refusals):
    assert InfoSaid.of("a_parser", **{**GOOD[InfoSaid], **given}) is None
    assert events._told == {("InfoSaid", "check()", "check")}


def test_what_a_board_says_of_itself_gives_its_old_names_and_keys():
    armed = ArmSaid(said="pending", token=1234, window_s=30, standing=Standing.TAKEN)
    stopped = AttackStopped(names=("the evil portal", "the karma access point"))

    assert (armed.event_type, armed.data) == (
        "arm_state", {"state": "pending", "token": 1234, "window": 30})
    assert build(ArmSaid).data == {"state": "armed"}
    assert (build(AttackStarted).event_type, build(AttackStarted).data) == (
        "attack_seen", {"started": "the evil portal"})
    assert (stopped.event_type, stopped.data) == (
        "attack_seen", {"stopped": ("the evil portal", "the karma access point")})
    assert (build(StopAnswer).event_type, build(StopAnswer).data) == (
        "info", {"message": "badble stopped"})


def test_what_a_board_says_it_is_gives_the_old_keys_and_leaves_out_what_it_did_not_say():
    whole = InfoSaid(fw="1.4.0", board="cyd", chip="esp32", ui="lvgl", panel="ili9341",
                     target_said="marauder", ops_ready=0, ops_planned=2, ops_other=3,
                     ops_attach=1, heap=0, proto_version=1, tx=False,
                     capabilities=("wifi", "ble"), arm="safe", standing=Standing.AIR)

    assert whole.event_type == "device_info"
    assert whole.data == {
        "fw": "1.4.0", "board": "cyd", "chip": "esp32", "ui": "lvgl", "panel": "ili9341",
        "target_said": "marauder",
        "ops": {"ready": 0, "planned": 2, "attachable_unavailable": 3}, "ops_attach": 1,
        "heap": 0, "proto_version": 1, "tx": False, "caps_tokens": ("wifi", "ble"),
        "arm": "safe"}
    assert build(InfoSaid).data == {}
    assert build(InfoSaid, capabilities=()).data == {"caps_tokens": ()}, "it said it has none"


@pytest.mark.parametrize("value", ["0", "xy", "00 01", "ff" * 65])
def test_bluetooth_name_bytes_must_be_whole_and_bounded(value):
    with pytest.raises(ValueError):
        build(BleSeen, name_hex=value)


def test_a_bluetooth_device_says_when_its_name_or_its_label_is_not_whole():
    whole = BleSeen(**GOOD[BleSeen])
    short = BleSeen(**{**GOOD[BleSeen], "name": "n" * 64, "name_incomplete": True,
                       "label": "l" * 64, "label_incomplete": True})

    assert (whole.name_incomplete, whole.label_incomplete) == (False, False)
    assert (short.data["name_incomplete"], short.data["label_incomplete"]) == (True, True)
    with pytest.raises(TypeError, match=r"^BleSeen\.name_incomplete "):
        build(BleSeen, name_incomplete=1)
    with pytest.raises(TypeError, match=r"^BleSeen\.label_incomplete "):
        build(BleSeen, label_incomplete=None)


def _star(module) -> set[str]:
    """What ``from module import *`` brings."""
    return set(getattr(module, "__all__", [name for name in vars(module)
                                           if not name.startswith("_")]))


def test_no_public_name_is_a_public_name_of_the_panel_kit():
    own = {name for name, value in vars(events).items()
           if not name.startswith("_") and getattr(value, "__module__", None) == events.__name__}

    assert _star(events) == own, "__all__ is what the module declares"
    assert "Line" in _star(commands)
    assert _star(events) & _star(commands) == set()
    assert not {"Delivered", "Refused", "Uncertain"} & set(vars(events))
    assert "Standing" not in _star(events), "it is the hearing record's"


#: A name whose text does not say what it resolves to.
Whatever = Any


def test_a_field_type_is_read_from_what_its_annotation_resolves_to():
    # The module postpones its annotations, so the annotation's text is not the type.
    with pytest.raises(TypeError, match=r"Aliased\.extra"):
        record(type("Aliased", (Sighting,), {
            "__annotations__": {"extra": "Whatever"}, "__module__": __name__}))
