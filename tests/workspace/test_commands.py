import json
import re
import sys
import textwrap
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

import pytest

from src.ui.web.workspace.kit import commands
from src.ui.web.workspace.kit.commands import (
    Board,
    Consent,
    Key,
    Limit,
    Line,
    Named,
    Offer,
    Panel,
    Reply,
    Secret,
    Text,
    kind_of,
    lane_of,
    serialize,
    wire_name,
)

HERE = Path(__file__).parent
PRELUDE = """
from __future__ import annotations
import re
from dataclasses import dataclass
from typing import Annotated, Literal
from src.ui.web.workspace.kit.commands import *

panel = Panel("broadcast", "broken", "Broken")

@dataclass(frozen=True)
class Empty:
    pass

@dataclass(frozen=True)
class Done:
    ok: bool
"""


@pytest.fixture
def declare(monkeypatch):
    def load(source):
        module = types.ModuleType("broken_specimen")
        monkeypatch.setitem(sys.modules, module.__name__, module)
        exec(compile(PRELUDE + textwrap.dedent(source), "broken_specimen", "exec"),
             module.__dict__)
        return commands.collect(module)
    return load


def test_a_good_declaration_loads(declare):
    (found,) = declare("""
        @panel.query("specimen.fine", label="Fine", menu=("Tools",))
        def fine(call, request: Empty) -> Done:
            return Done(True)
    """)
    assert found.ids == ("specimen.fine",)
    assert commands.item_of(found, "specimen.fine")["menuPath"] == ["Tools", "Fine"]


IMPORT_CHECKS = {
    "a request class is a frozen dataclass": ("request", """
        class Loose:
            pass
        @panel.query("specimen.x", label="X", menu=("Tools",))
        def x(call, request: Loose) -> Done: ...
    """),
    "a result class is a frozen dataclass": ("result", """
        @dataclass
        class Thawed:
            ok: bool
        @panel.query("specimen.x", label="X", menu=("Tools",))
        def x(call, request: Empty) -> Thawed: ...
    """),
    "no bare str in a request": ("name", """
        @dataclass(frozen=True)
        class Ask:
            name: str
        @panel.query("specimen.x", label="X", menu=("Tools",))
        def x(call, request: Ask) -> Done: ...
    """),
    "no bare str in a list": ("names", """
        @dataclass(frozen=True)
        class Ask:
            names: list[str]
        @panel.query("specimen.x", label="X", menu=("Tools",))
        def x(call, request: Ask) -> Done: ...
    """),
    "a Line needs a Board": ("command", """
        @dataclass(frozen=True)
        class Ask:
            command: Line
        @panel.action("specimen.x", "TX", label="X", menu=("Tools",),
                      classify=lambda call, request: ({"TX"}, set()))
        def x(call, request: Ask) -> Done: ...
    """),
    "a Line needs a classify": ("command", """
        @dataclass(frozen=True)
        class Ask:
            command: Line
            port: Board
        @panel.action("specimen.x", "TX", label="X", menu=("Tools",))
        def x(call, request: Ask) -> Done: ...
    """),
    "a Text needs a classify": ("note", """
        @dataclass(frozen=True)
        class Ask:
            note: Text
        @panel.action("specimen.x", "WRITES", label="X", menu=("Tools",))
        def x(call, request: Ask) -> Done: ...
    """),
    "a Key needs a pattern": ("runId", """
        @dataclass(frozen=True)
        class Ask:
            run_id: Key
        @panel.query("specimen.x", label="X", menu=("Tools",))
        def x(call, request: Ask) -> Done: ...
    """),
    "graded needs a classify": ("graded", """
        @panel.action("specimen.x", "TX", label="X", menu=("Tools",), graded=True)
        def x(call, request: Empty) -> Done: ...
    """),
    "graded needs TX": ("graded", """
        @panel.action("specimen.x", "WRITES", label="X", menu=("Tools",), graded=True,
                      classify=lambda call, request: Grade.PLAIN)
        def x(call, request: Empty) -> Done: ...
    """),
    "TX is never unreviewed": ("confirmation", """
        @panel.action("specimen.x", "TX", label="X", menu=("Tools",), confirmation="none")
        def x(call, request: Empty) -> Done: ...
    """),
    "ERASES is never unreviewed": ("confirmation", """
        @panel.action("specimen.x", "ERASES", label="X", menu=("Tools",), confirmation="none")
        def x(call, request: Empty) -> Done: ...
    """),
    "a READ action writes a line": ("output", """
        @panel.action("specimen.x", "READ", label="X", menu=("Tools",))
        def x(call, request: Empty) -> Done: ...
    """),
    "a query writes no line": ("output", """
        @panel.query("specimen.x", label="X", menu=("Tools",), output="serial-line")
        def x(call, request: Empty) -> Done: ...
    """),
    "withheld names a wire name of the result": ("withheld", """
        @panel.query("specimen.x", label="X", menu=("Tools",), withheld=("secret",))
        def x(call, request: Empty) -> Done: ...
    """),
    "two request fields cannot share a wire name": ("runId", """
        @dataclass(frozen=True)
        class Ask:
            run_id: int
            other: Annotated[int, Named("runId")]
        @panel.query("specimen.x", label="X", menu=("Tools",))
        def x(call, request: Ask) -> Done: ...
    """),
    "two result fields cannot share a wire name": ("ok", """
        @dataclass(frozen=True)
        class Twice:
            ok: bool
            fine: Annotated[bool, Named("ok")]
        @panel.query("specimen.x", label="X", menu=("Tools",))
        def x(call, request: Empty) -> Twice: ...
    """),
    "a Secret is never in a result": ("password", """
        @dataclass(frozen=True)
        class Leak:
            password: Secret
        @panel.query("specimen.x", label="X", menu=("Tools",))
        def x(call, request: Empty) -> Leak: ...
    """),
    "an id used twice": ("id", """
        @panel.query("specimen.x", label="X", menu=("Tools",))
        def x(call, request: Empty) -> Done: ...
        @panel.query("specimen.x", label="Y", menu=("Tools",))
        def y(call, request: Empty) -> Done: ...
    """),
    "a menu path used twice": ("menu", """
        @panel.query("specimen.x", label="X", menu=("Tools",))
        def x(call, request: Empty) -> Done: ...
        @panel.query("specimen.y", label="x", menu=("Tools",))
        def y(call, request: Empty) -> Done: ...
    """),
    "a shortcut used twice": ("shortcut", """
        @panel.query("specimen.x", label="X", menu=("Tools",), shortcut="F5")
        def x(call, request: Empty) -> Done: ...
        @panel.query("specimen.y", label="Y", menu=("Tools",), shortcut="F5")
        def y(call, request: Empty) -> Done: ...
    """),
}


@pytest.mark.parametrize("field, source", IMPORT_CHECKS.values(), ids=IMPORT_CHECKS)
def test_each_import_check_names_the_module_the_command_and_the_field(declare, field, source):
    # A command used twice is named at its second use.
    with pytest.raises(ValueError, match=rf"^broken_specimen: specimen\.[xy]: {field}: "):
        declare(source)


def test_a_key_needs_a_classify_only_when_the_open_decision_says_so(declare, monkeypatch):
    source = """
        @dataclass(frozen=True)
        class Ask:
            run_id: Annotated[Key, re.compile("r-[0-9]{4}")]
        @panel.query("specimen.x", label="X", menu=("Tools",))
        def x(call, request: Ask) -> Done: ...
    """
    (found,) = declare(source)
    assert commands.free_text(found) == {"runId"}
    monkeypatch.setattr(commands, "KEY_NEEDS_CLASSIFY", True)
    with pytest.raises(ValueError, match="broken_specimen: specimen.x: runId: a Key needs"):
        declare(source)


def test_wire_names_and_kinds():
    assert wire_name("run_id", None) == "runId"
    assert wire_name("freq_hz", Named("freq_hz")) == "freq_hz"
    assert wire_name("value", None) == "value"

    @dataclass(frozen=True)
    class Nested:
        level: int

    pattern = re.compile("k")
    for annotation, kind in [
        (bool, "boolean"), (Consent, "boolean"), (int, "integer"), (float, "number"),
        (Board, "string"), (Line, "string"), (Text, "string"), (Secret, "string"),
        (Annotated[Key, pattern], "string"), (Literal["a", "b"], "string"),
        (list[Literal["a"]], "list"), (list[Board], "list"), (Nested, "record"),
        (Annotated[float, Limit(above=0)], "number"), (int | None, "integer?"),
        (Annotated[Nested | None, Named("n")], "record?"), (list[int] | None, "list?"),
    ]:
        assert kind_of(annotation) == kind, annotation
    for annotation in (str, dict, int | str):
        with pytest.raises(ValueError):
            kind_of(annotation)


def test_a_line_or_secret_that_reaches_a_result_is_an_error():
    panel = Panel("broadcast", "leaks", "Leaks")

    @dataclass(frozen=True)
    class Empty:
        pass

    @dataclass(frozen=True)
    class Said:
        text: str
        offer: Offer | None = None

    @panel.query("specimen.leak", label="Leak", menu=("Tools",))
    def leak(call, request: Empty) -> Said: ...

    assert serialize(leak, Reply(Said("fine"), again=2.0)) == (
        {"text": "fine", "offer": None}, {"type": "said", "again": 2.0})
    for value in (Line("ping"), Secret("hunter2")):
        with pytest.raises(TypeError, match=type(value).__name__):
            serialize(leak, Said(value))
    with pytest.raises(TypeError, match="declared Said"):
        serialize(leak, Empty())


LANES = json.loads((HERE / "lane_cases.json").read_text("utf-8"))


@pytest.mark.parametrize("case", LANES, ids=[case["name"] for case in LANES])
def test_lane_of_follows_the_shared_table(case):
    assert lane_of(case["item"]) == case["lane"]


NESTINGS = {
    "a record": "Inner", "a list": "list[{kind}]", "an optional record": "Inner | None",
    "an optional list": "list[{kind}] | None", "a list of records": "list[Inner]",
}


@pytest.mark.parametrize("kind", ["Secret", "Line"])
@pytest.mark.parametrize("form", NESTINGS.values(), ids=NESTINGS)
def test_a_secret_or_line_is_only_a_direct_field_of_the_request(declare, kind, form):
    with pytest.raises(ValueError, match=r"^broken_specimen: specimen\.x: outer: a Line or Secret"):
        declare(f"""
            @dataclass(frozen=True)
            class Inner:
                value: {kind}

            @dataclass(frozen=True)
            class Ask:
                port: Board
                outer: {form.format(kind=kind)}

            @panel.action("specimen.x", "TX", label="X", menu=("Tools",),
                          classify=lambda call, request: ({{"TX"}}, set()))
            def x(call, request: Ask) -> Done: ...
        """)


@pytest.mark.parametrize("kind", ["Secret", "Line"])
def test_a_direct_secret_or_line_still_loads(declare, kind):
    (found,) = declare(f"""
        @dataclass(frozen=True)
        class Ask:
            port: Board
            value: {kind}
            spare: {kind} | None

        @panel.action("specimen.x", "TX", label="X", menu=("Tools",),
                      classify=lambda call, request: ({{"TX"}}, set()))
        def x(call, request: Ask) -> Done: ...
    """)
    assert commands.item_of(found, "specimen.x")["requestSchema"]["spare"] == "string?"


def test_a_declared_classify_is_attached_without_free_text(declare):
    (found,) = declare("""
        @dataclass(frozen=True)
        class Ask:
            level: float
        @panel.action("specimen.x", "TX", label="X", menu=("Tools",), graded=True,
                      classify=lambda call, request: Grade.PLAIN)
        def x(call, request: Ask) -> Done: ...
    """)
    assert commands.free_text(found) == frozenset()
    assert callable(commands.legacy_callable(found, None).classify)


def test_a_graded_command_checks_its_grade_even_outside_the_free_text_set(declare):
    from flask import Flask

    (found,) = declare("""
        @dataclass(frozen=True)
        class Ask:
            level: float
            band: Literal["plain", "lab"]
        ran = []
        @panel.action("specimen.x", "TX", label="X", menu=("Tools",), graded=True,
                      classify=lambda call, request:
                          Grade.LAB_ONLY if request.band == "lab" else Grade.PLAIN)
        def x(call, request: Ask) -> Done:
            ran.append(request)
            return Done(True)
    """)
    run = commands.legacy_callable(found, types.SimpleNamespace(boards_of=lambda document: ()))

    def pressed(id, band):
        invocation = types.SimpleNamespace(
            user="ace", document_id="doc", document=types.SimpleNamespace(revision=1),
            scope="broadcast", access=None, command=commands.item_of(found, id),
            request={"level": 1.0, "band": band}, subjects=(), network_stops=None)
        with Flask(__name__).test_request_context():
            return run(invocation)

    with pytest.raises(commands.Refused) as refusal:
        pressed("specimen.x", "lab")
    assert refusal.value.why == "regraded" and refusal.value.code == 409
    with pytest.raises(commands.Refused):
        pressed("specimen.xLab", "plain")
    assert sys.modules["broken_specimen"].ran == []
    assert pressed("specimen.xLab", "lab") == {"ok": True}
    assert pressed("specimen.x", "plain") == {"ok": True}
