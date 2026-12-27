import json
import re
import sys
import textwrap
import types
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal
from unittest.mock import patch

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
from unittest.mock import patch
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

        @panel.action("specimen.x", "TX", label="X", menu=("Tools",),
                      classify=lambda call, request: ({{"TX"}}, set()))
        def x(call, request: Ask) -> Done: ...
    """)
    assert commands.item_of(found, "specimen.x")["requestSchema"]["value"] == "string"


OPTIONAL = {
    "X | None": "{kind} | None", "None | X": "None | {kind}", "Optional[X]": "Optional[{kind}]",
    "Union[X, None]": "Union[{kind}, None]", "a default of None": "{kind} = None",
    "annotated and optional": "Annotated[{kind}, Limit(high=9)] | None",
}


@pytest.mark.parametrize("kind", ["Secret", "Line"])
@pytest.mark.parametrize("form", OPTIONAL.values(), ids=OPTIONAL)
def test_a_secret_or_line_is_never_optional(declare, kind, form):
    with pytest.raises(ValueError, match=r"^broken_specimen: specimen\.x: spare: a Line or Secret "
                                         r"is never optional"):
        declare(f"""
            from typing import Optional, Union

            @dataclass(frozen=True)
            class Ask:
                port: Board
                spare: {form.format(kind=kind)}

            @panel.action("specimen.x", "TX", label="X", menu=("Tools",),
                          classify=lambda call, request: ({{"TX"}}, set()))
            def x(call, request: Ask) -> Done: ...
        """)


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


# Every specimen command through POST /api/work/invoke on the app's own registry.

ECHO = dict(flag=True, count=2, level=0.5, mode="loud", spare=None, tags=["red"],
            shape={"width": 2, "tall": False})


@pytest.fixture
def bench():
    from tests.workspace.bench import signed_in, workspace_app

    with workspace_app() as app:
        yield signed_in(app, "broadcast")


def refused(outcome, code, field=None):
    assert outcome.state == "refused", outcome
    assert (outcome.code, outcome.field) == (code, field), outcome
    return outcome


def test_echo_reads_every_request_kind_and_returns_every_result_kind(bench):
    done = bench.send("specimen.echo", **ECHO)
    assert done.state == "done" and len(done.request_id) == 16
    assert (done.again, done.expires) == (5.0, 60.0)
    result = done.result
    assert result["text"] == "loud 2" and result["words"] == ["red"]
    assert result["shape"] == {"width": 2, "tall": False}
    assert result["rows"] == [{"name": "row 1", "size": 10}, {"name": "row 2", "size": 20}]
    assert result["fetch"] == {"$offer": "specimen.key", "label": "Open run",
                               "fixed": {"runId": "r-0001"}, "blocked": "", "grade": "",
                               "select": False, "current": False}
    assert result["choose"]["select"] and result["choose"]["current"]
    assert result["run"]["$run"] == "r-0001" and result["run"]["stop"]["$offer"] == "specimen.stop"
    assert bench.send("specimen.echo", **ECHO | {"spare": 3, "tags": []}).state == "done"


@pytest.mark.parametrize("change, field", [
    ({"count": 11}, "count"), ({"count": -1}, "count"), ({"level": 0}, "level"),
    ({"level": 1.5}, "level"), ({"mode": "other"}, "mode"), ({"tags": ["purple"]}, "tags.0"),
    ({"shape": {"width": 0, "tall": False}}, "shape.width"),
    ({"shape": {"width": 1}}, "shape.tall"), ({"shape": {"width": 1, "tall": 1}}, "shape.tall"),
])
def test_echo_refuses_a_value_its_parser_cannot_take(bench, change, field):
    refused(bench.send("specimen.echo", **ECHO | change), "invalid", field)


@pytest.mark.parametrize("change", [
    {"flag": 1}, {"count": 1.5}, {"count": True}, {"level": "a"}, {"mode": 3},
    {"spare": "x"}, {"tags": "red"}, {"shape": []},
])
def test_echo_refuses_a_value_of_the_wrong_registry_kind(bench, change):
    # The registry refuses these before the parser sees them, with the core's own reply.
    outcome = refused(bench.send("specimen.echo", **ECHO | change), "conflict")
    assert outcome.reason == "Invalid command." and outcome.status == 409


def test_page_returns_rows_and_an_offer_for_the_next(bench):
    first = bench.send("specimen.page", start=0).result
    assert [row["name"] for row in first["rows"]] == ["row 1", "row 2"] and first["total"] == 5
    second = bench.send(first["next"])
    assert second.sources == {"start": "fixed"} and second.result["rows"][0]["name"] == "row 3"
    assert bench.send("specimen.page", start=4).result["next"] is None
    refused(bench.send("specimen.page", start=-1), "invalid", "start")
    with pytest.raises(TypeError):
        bench.send(first["next"], start=1)


def test_boards_resolve_connected_boards_of_the_document(bench):
    ids = {device["port"]: device["id"] for device in bench.boot["devices"]}
    done = bench.send("specimen.boards", port="USB-A", ports=["USB-A"])
    assert done.result == {"port": ids["USB-A"], "ports": [ids["USB-A"]]}
    refused(bench.send("specimen.boards", port="USB-B", ports=[]), "missing", "port")
    refused(bench.send("specimen.boards", port="USB-A", ports=["USB-A", "COM99"]), "missing",
            "ports.1")
    refused(bench.send("specimen.boards", port=3, ports=[]), "conflict")


def test_a_file_is_one_this_user_staged_in_this_document(bench):
    refused(bench.send("specimen.file", file="k1"), "missing", "file")
    seen = []

    class Staged:
        def find(self, user, document_id, key, **scope):
            seen.append((user, document_id, key))
            return commands.FileRef(key, "capture.pcap", 42) if key == "k1" else None

    with patch.object(bench.client.application.extensions["cc_staged"], "find", Staged().find):
        assert bench.send("specimen.file", file="k1").result == {"name": "capture.pcap", "size": 42}
        assert seen[-1][1:] == (bench.document, "k1")
        refused(bench.send("specimen.file", file="k2"), "missing", "file")
        refused(bench.send("specimen.file", file=""), "invalid", "file")


def test_a_key_is_filled_by_an_offer_and_checked_by_its_pattern(bench):
    offer = bench.send("specimen.echo", **ECHO).result["fetch"]
    done = bench.send(offer)
    assert done.result == {"runId": "r-0001", "state": "running"}
    assert done.sources == {"runId": "fixed"}
    refused(bench.send("specimen.key", runId="../etc"), "invalid", "runId")
    refused(bench.send("specimen.key", runId="r-9999"), "missing", "runId")


def test_a_note_is_reviewed_and_written(bench):
    from src.ui.web.workspace.handlers import specimen

    specimen.NOTES.clear()
    done = bench.send("specimen.note", note="hello")
    assert done.result == {"count": 1} and "Keeps a note of 5 characters" in done.review
    assert list(specimen.NOTES.values()) == [["hello"]]
    refused(bench.send("specimen.note", note=""), "invalid", "note")
    refused(bench.send("specimen.note", note="x" * 201), "invalid", "note")
    assert bench.send("specimen.note", note="kept", confirm=False).review
    assert sum(map(len, specimen.NOTES.values())) == 1


def test_a_line_is_graded_reviewed_and_never_written(bench):
    done = bench.send("specimen.line", command="scan", port="USB-A", consent=True)
    assert done.result == {"lines": "[withheld]", "written": 0} and done.review
    lab = bench.send("specimen.lineLab", command="scan lab", port="USB-A", consent=True)
    assert lab.state == "done" and "LAB-ONLY" in lab.review
    outcome = refused(bench.send("specimen.line", command="scan lab", port="USB-A",
                                 consent=True), "regraded")
    assert outcome.status == 403 and not outcome.review
    refused(bench.send("specimen.lineIllegal", command="scan", port="USB-A", consent=True),
            "regraded")
    refused(bench.send("specimen.line", command="scan", port="USB-A", consent=False),
            "invalid", "consent")
    refused(bench.send("specimen.line", command="a\nb", port="USB-A", consent=True),
            "invalid", "command")
    refused(bench.send("specimen.line", command="scan", port="USB-B", consent=True),
            "missing", "port")


def test_a_graded_command_with_no_free_text_is_still_graded(bench):
    # A number and a choice only: the core grades it because the catalogue lists it.
    outcome = refused(bench.send("specimen.tone", level=1.0, band="lab-only"), "regraded")
    assert outcome.status == 403 and not outcome.review
    assert outcome.reason == "Command classification missing or inconsistent."
    refused(bench.send("specimen.toneLab", level=1.0, band="illegal-tx"), "regraded")
    assert bench.send("specimen.toneLab", level=1.0, band="lab-only").result == {"level": 1.0}
    refused(bench.send("specimen.tone", level=0, band=""), "invalid", "level")
    refused(bench.send("specimen.tone", level=1.0, band="lab"), "invalid", "band")


def test_the_grade_vocabulary_comes_from_the_grade_type(bench):
    tone = next(command for panel in bench.description()["panels"]
                for command in panel["commands"] if command["id"] == "specimen.tone")
    (band,) = [field for field in tone["request"] if field["name"] == "band"]
    assert band["type"] == "choice" and band["choices"] == [grade.value for grade in commands.Grade]
    assert [grade.suffix for grade in commands.Grade] == ["", "Lab", "Illegal"]


def test_a_secret_is_checked_and_never_echoed(bench, monkeypatch, caplog):
    from src.ui.web.workspace.handlers import specimen

    done = bench.send("specimen.secret", password="correct horse")
    assert done.result == {"accepted": True, "length": 13}
    assert "correct horse" not in json.dumps(done.result) + done.review

    def fails(password):
        raise RuntimeError(f"could not check {password}")

    monkeypatch.setattr(specimen, "_check", fails)
    failed = bench.send("specimen.secret", password="hunter2-battery")
    assert failed.state == "unknown" and failed.status == 503
    assert "could not check" not in caplog.text and "hunter2-battery" not in caplog.text
    assert "src.ui.web.workspace.handlers.specimen:" in caplog.text


LEAK = dict(command="scan the bay", password="hunter2-battery", port="USB-A")


def withheld_words(line):
    inner = line if len(line) < commands.FLOOR else "[withheld]"
    return ("[withheld] with [withheld]; sent [withheld] to the board; ([withheld]), "
            f"word{inner}word, last [withheld]")


def holds(text, value):
    """Whether *value* stands in *text* where the boundary must have withheld it."""
    if len(value) >= commands.FLOOR:
        return value in text
    return re.search(rf"(?<!\w){re.escape(value)}(?!\w)", text) is not None


@pytest.mark.parametrize("line", ["y", "ls", "ATZ", "scan the bay"])
@pytest.mark.parametrize("echo", ["result", "offer", "refusal", "raise"])
def test_a_line_or_secret_never_leaves_a_declared_command(bench, caplog, echo, line):
    from unittest.mock import patch

    field = bench.client.application.extensions["cc_field"]
    audit, entries = field.audit, []

    def kept(*args, **facts):
        entries.append((args, facts))
        return audit(*args, **facts)

    with patch.object(field, "audit", kept):
        outcome = bench.send("specimen.leak", echo=echo, **LEAK | {"command": line})
    reply = json.dumps([outcome.result, outcome.reason, outcome.code, outcome.field])
    texts = {"reply": reply, "review": outcome.review, "audit": json.dumps(entries),
             "outcome": json.dumps([entry["reason"] for entry in bench.unseen()]),
             "log": caplog.text}
    for name, text in texts.items():
        assert not holds(text, line) and LEAK["password"] not in text, (name, text)
    marked = {"review", "audit"} | {"result": {"reply"}, "offer": {"reply"},
                                    "refusal": {"reply", "outcome"}, "raise": set()}[echo]
    for name in marked:
        assert withheld_words(line) in texts[name], (name, texts[name])
    if echo == "offer":
        assert outcome.result["again"]["fixed"]["command"] == "[withheld]"
    if echo == "result":
        assert [args[0] for args, _ in entries][-1] == "specimen_leak [withheld]"
    if echo == "raise":
        assert "src.ui.web.workspace.handlers.specimen:" in texts["log"]
    assert outcome.state == {"refusal": "refused", "raise": "unknown"}.get(echo, "done")


def test_a_secret_below_the_floor_is_refused_before_anything_runs(bench):
    outcome = refused(bench.send("specimen.leak", echo="result", **LEAK | {"password": "abc"}),
                      "invalid", "password")
    assert not outcome.review and "abc" not in outcome.reason


def test_withhold_replaces_each_value_at_any_depth():
    held = ("hunter2", "scan the bay")
    value = {"a hunter2 b": ["scan the bay now", ("x", {"k": "hunter2hunter2"})], "n": 3}
    assert commands.withhold(value, held) == {
        "a [withheld] b": ["[withheld] now", ("x", {"k": "[withheld][withheld]"})], "n": 3}


@pytest.mark.parametrize("text, kept", [
    ("ls", "[withheld]"), ("ls -la", "[withheld] -la"), ("run ls", "run [withheld]"),
    ("(ls),", "([withheld]),"), ("ran ls now", "ran [withheld] now"), ("tools", "tools"),
    ("a_ls", "a_ls"), ("ls2", "ls2"), ("lsé", "lsé"),
])
def test_a_short_line_is_withheld_as_a_whole_token_only(text, kept):
    assert commands.withhold(text, ("ls",)) == kept


def test_stop_refuse_and_unsure(bench):
    assert bench.send("specimen.stop").result == {"stopped": True}
    for code, status in commands.envelope.WHY.items():
        outcome = refused(bench.send("specimen.refuse", code=code), code, "code")
        assert outcome.status == status and outcome.reason == f"Refused as {code}."
    unsure = bench.send("specimen.unsure")
    assert unsure.state == "unknown" and unsure.status == 503 and unsure.review


def test_the_description_lists_the_specimen_in_declaration_order(bench):
    description = bench.description()
    assert description["version"] == 1 and description["page"] == "broadcast"
    assert description["registryRevision"] == bench.snapshot()["revision"]
    (panel,) = description["panels"]
    assert (panel["name"], panel["title"], panel["dock"], panel["views"]) == (
        "specimen", "Specimen", "main", ["gauge"])
    ids = [command["id"] for command in panel["commands"]]
    assert ids[:4] == ["specimen.echo", "specimen.page", "specimen.boards", "specimen.file"]
    assert ids[6:9] == ["specimen.line", "specimen.lineLab", "specimen.lineIllegal"]
    echo = panel["commands"][0]
    assert {field["name"]: field["type"] for field in echo["request"]} == {
        "flag": "boolean", "count": "integer", "level": "number", "mode": "choice",
        "spare": "integer", "tags": "list", "shape": "record"}
    assert echo["result"]["type"] == "record" and echo["result"]["name"] == "Echoed"
    assert bench.get("/api/work/describe?page=nowhere").status_code == 404


def test_a_production_view_holds_no_specimen_command():
    from tests.workspace.bench import signed_in, workspace_app

    with workspace_app(specimen=False) as app:
        bench = signed_in(app, "broadcast")
        snapshot = bench.snapshot()
        assert snapshot["version"] == 2
        assert not [c["id"] for c in snapshot["commands"] if c["id"].startswith("specimen.")]
        assert bench.description()["panels"] == []
        refused(bench.send("specimen.echo", **ECHO), "denied")


@pytest.mark.parametrize("propagate", [True, False])
def test_a_failed_audit_while_handling_a_failure_prints_no_request_value(bench, caplog, propagate):
    import logging
    import traceback
    from unittest.mock import patch

    app = bench.client.application
    app.config["PROPAGATE_EXCEPTIONS"] = propagate
    field = app.extensions["cc_field"]
    audit = field.audit

    def failing(action, **facts):
        if action == "workspace_failed":
            raise RuntimeError("the audit is down")
        return audit(action, **facts)

    printed = ""
    with caplog.at_level(logging.DEBUG), patch.object(field, "audit", failing):
        try:
            outcome = bench.send("specimen.leak", echo="raise", **LEAK)
            printed = json.dumps([outcome.result, outcome.reason])
        except Exception as error:
            assert propagate
            printed = "".join(traceback.format_exception(error))
    assert "the audit is down" in printed + caplog.text
    for value in (LEAK["command"], LEAK["password"]):
        assert value not in printed and value not in caplog.text


def test_the_failure_log_still_says_where_a_declared_handler_failed(bench, caplog):
    assert bench.send("specimen.leak", echo="raise", **LEAK).state == "unknown"
    (line,) = [entry.getMessage() for entry in caplog.records
               if entry.getMessage().startswith("Workspace command specimen.leak failed")]
    assert re.search(r"\nRuntimeError\n(  .*\n)*  src\.ui\.web\.workspace\.handlers\.specimen:\d+\n",
                     line), line
    assert LEAK["command"] not in line and LEAK["password"] not in line


def test_an_error_carries_where_its_cause_failed_and_not_the_cause():
    import traceback

    from src.ui.web.workspace.kit import failure_text

    try:
        raise ValueError("words from the request")
    except ValueError as error:
        cause = error
    try:
        raise failure_text.carrying(RuntimeError("withheld"), cause) from None
    except RuntimeError as error:
        carried = error
    text = failure_text.where(carried)
    assert re.fullmatch(r"RuntimeError\n  [\w.]+:\d+\nraised while handling\n"
                        r"ValueError\n  [\w.]+:\d+\n", text), text
    assert carried.__cause__ is None and carried.__suppress_context__
    assert "words from the request" not in "".join(traceback.format_exception(carried)) + text


def test_a_handler_error_with_a_text_where_the_carrier_goes_is_not_written(
        bench, monkeypatch, caplog):
    from src.ui.web.workspace.handlers import specimen

    def fails(password):
        error = RuntimeError("could not check")
        error._workspace_failure_where = f"  planted {password}:1\n"
        raise error

    monkeypatch.setattr(specimen, "_check", fails)
    failed = bench.send("specimen.secret", password="hunter2-battery")
    assert failed.state == "unknown"
    assert "Workspace command specimen.secret failed" in caplog.text
    assert "hunter2-battery" not in caplog.text and "planted" not in caplog.text


def test_where_ignores_a_plain_string_where_the_carrier_goes():
    from src.ui.web.workspace.kit import failure_text

    try:
        raise ValueError("inner")
    except ValueError as error:
        plain = error
    plain._workspace_failure_where = "  planted request text:1\n"
    text = failure_text.where(plain)
    assert "planted" not in text and re.fullmatch(r"ValueError\n  [\w.]+:\d+\n", text), text


@pytest.mark.parametrize(("risk", "review", "words"), [
    ("WRITES", "none", "always"), ("ADMIN", "none", "always"), ("SHARES", "none", "always"),
    ("STOP", "required", "never"), ("READ", "required", "never"),
])
def test_review_follows_class(declare, risk, review, words):
    with pytest.raises(ValueError, match=f"broken_specimen: sample.act: confirmation: {risk} is {words}"):
        declare(f"""
            @panel.action("sample.act", "{risk}", label="Act", menu=("Tools",),
                          confirmation="{review}")
            def act(call, request: Empty) -> Done: ...
        """)


@pytest.mark.parametrize(("field", "spec"), [
    ("hosts", 'hosts=("unknown",)'), ("roles", 'roles=("",)'),
    ("menuPath", 'menu_path=("Tools", "")'), ("context", 'context=("?",)'),
    ("prerequisites", 'needs=(Need("sample", "Needed", 1),)'),
])
def test_registry_refusal_at_import(declare, field, spec):
    with pytest.raises(ValueError, match=f"broken_specimen: sample.read: {field}:"):
        declare(f"""
            @panel.query("sample.read", label="Read", menu=("Tools",), {spec})
            def read(call, request: Empty) -> Done: ...
        """)


@pytest.mark.parametrize(("fields", "words"), [
    ("open: Offer", "id: str"), ("job: Run | None", "id: str"),
    ("id: int; open: Offer", "id: str"), ("id: str | None; open: Offer", "id: str"),
    ("facts: Done", "Give its facts"), ("facts: list[Done]", "Give its facts"),
])
def test_no_undrawable_row(declare, fields, words):
    source = f"""
        @dataclass(frozen=True)
        class Row:
            {fields}
        @panel.query("sample.rows", label="Rows", menu=("Tools",))
        def rows(call, request: Empty) -> Paged[Row]: ...
    """
    with pytest.raises(ValueError, match=f"broken_specimen: sample.rows: .*{words}"):
        declare(source)
    declare("panel.drawn = 'page'\n" + textwrap.dedent(source))


def test_hidden_request_fields(declare):
    source = """
        @dataclass(frozen=True)
        class Ask:
            size: Annotated[int | None, Shown(hidden=True)]
            age: Annotated[int, Shown(unit="s")]
        @panel.query("sample.read", label="Read", menu=("Tools",))
        def read(call, request: Ask) -> Done: ...
    """
    with pytest.raises(ValueError, match="sample.read: size:"):
        declare(source.replace("int | None", "int"))
    (read,) = declare(source)
    size, age = commands.describe(read, read.id)["request"]
    assert size["hidden"] and age["unit"] == "s"


SIFT = """
@dataclass(frozen=True)
class Ask:
    sift: Sift | None

@dataclass(frozen=True)
class Results:
    rows: Paged[Done]

@panel.query("sample.sift", label="Rows", menu=("Tools",))
def rows(call, request: Ask) -> Results: ...
"""


@pytest.mark.parametrize(("old", "new"), [
    ("Sift | None", "Sift"), ("Sift | None", "list[Sift]"),
    ("Sift | None", "Sift | None; other: Sift | None"),
    ("query(\"sample.sift\",", "action(\"sample.sift\", WRITES,"),
    ("-> Results", "-> Done"), ("-> Results", "-> Paged[bool]"),
    ("-> Results", "-> Paged[Offer]"), ("-> Results", "-> Paged[Run]"),
    ("rows: Paged[Done]", "rows: Paged[Done]; more: Paged[Done]"),
])
def test_sift_placement(declare, old, new):
    with pytest.raises(ValueError, match="broken_specimen: sample.sift: .*Sift"):
        declare(SIFT.replace(old, new))


def test_sift_wire(declare):
    (command,) = declare(SIFT)
    assert commands.item_of(command, command.id)["requestSchema"] == {"sift": "record?"}
    assert not commands.free_text(command)
    assert commands.describe(command, command.id)["request"][0]["type"] == "sift"
    assert commands.parse(command, {"sift": None}, None).sift is None
    raw = dict(sort="ok", down=True, find="😀" * 200)
    assert commands.parse(command, {"sift": raw}, None).sift == commands.Sift(**raw)
    for bad in [1, {}, raw | {"extra": 0}, raw | {"sort": "no"}, raw | {"sort": 1},
                raw | {"down": 1}, raw | {"find": False}, raw | {"find": "😀" * 201}]:
        with pytest.raises(commands.Refused) as caught:
            commands.parse(command, {"sift": bad}, None)
        assert caught.value.field == "sift"
    for all_rows in (None, 50):
        value = command.result(commands.Paged([], 0, all=all_rows))
        page = commands.serialize(command, value)[0]["rows"]
        assert ("all" in page) == (all_rows is not None)
        assert page.get("all") == all_rows


def test_sift_is_only_for_requests(declare):
    with pytest.raises(ValueError, match="sample.sift: .*Sift"):
        declare(SIFT.replace("rows: Paged[Done]", "rows: Paged[Done]; extra: Sift"))

def test_words_belong_to_the_choice(declare):
    (cmd,) = declare("""
        class Radio(Enum):
            WIFI = "wifi"
            OTHER = "other"
        Link = Annotated[Radio, Words({"wifi": "Wi-Fi"})]
        @dataclass(frozen=True)
        class Ask:
            link: Annotated[Link | None, Shown(label="Radio link")]
            links: list[Link]
        @panel.query("specimen.words", label="Words", menu=("Tools",))
        def read(call, request: Ask) -> Ask: ...
    """)
    desc = commands.describe(cmd, cmd.id)
    assert desc["request"][0]["label"] == "Radio link"
    for field in [*desc["request"], *(f["of"] for f in desc["result"]["fields"])]:
        choice = field.get("of", field)
        assert choice["words"] == {"wifi": "Wi-Fi"}
        assert choice["choices"] == ["wifi", "other"]
    ask = commands.parse(cmd, {"link": "wifi", "links": ["wifi"]}, None)
    assert serialize(cmd, ask)[0] == {"link": "wifi", "links": ["wifi"]}


@pytest.mark.parametrize(("hint", "message"), [
    ("Annotated[int, Words({})]", "Only a closed list of values can have words."),
    ('Annotated[Literal["x"], Words({"y": "Y"})]', "y is not one of its values."),
    ('list[Annotated[Literal["x"], Words({"x": ""})]]', "x needs a word."),
])
@pytest.mark.parametrize("request_side", [True, False])
def test_wrong_words(declare, hint, message, request_side):
    with pytest.raises(ValueError) as caught:
        declare(f"""
            @dataclass(frozen=True)
            class Bad:
                field: {hint}
            @panel.query("specimen.words", label="Words", menu=("Tools",))
            def read(call, request: {"Bad" if request_side else "Empty"}) -> {"Done" if request_side else "Bad"}: ...
        """)
    assert str(caught.value) == "broken_specimen: specimen.words: field: " + message

@pytest.mark.parametrize(("hint", "why"), [
    ("int", "fixed is for a command with a Secret."),
    ("Line", "A Line is echoed by its nature. Leave fixed out."),
])
def test_fixed_needs_a_secret_without_lines(declare, hint, why):
    with pytest.raises(ValueError) as caught:
        declare(f"""
            @dataclass(frozen=True)
            class Ask:
                value: {hint}
                port: Board
            @panel.action("specimen.fixed", WRITES, fixed=True, label="Check", menu=("Tools",),
                          classify=lambda call, request: ({{WRITES}}, set()))
            def check(call, request: Ask) -> Done: ...
        """)
    assert str(caught.value) == "broken_specimen: specimen.fixed: fixed: " + why


def test_an_offer_checks_the_field_type_even_for_plain_strings(declare):
    (cmd,) = declare("""
        @dataclass(frozen=True)
        class Ask:
            value: Secret
            line: Line
            port: Board
        @panel.action("specimen.ask", WRITES, label="Check", menu=("Tools",),
                      classify=lambda call, request: ({WRITES}, set()))
        def check(call, request: Ask) -> Done: ...
    """)
    for name, value in [("value", "text"), ("value", None), ("line", ""), ("line", "text")]:
        with pytest.raises(ValueError, match=f"specimen.ask: {name} cannot be offered, it is never echoed"):
            cmd.offer(**{name: value})
    assert cmd.offer(value="").fixed == {"value": ""}
    with pytest.raises(commands.Refused):
        commands.parse(cmd, {"value": "", "line": "text", "port": "sample"}, None)


def test_fixed_only_accepts_empty_when_explicit(declare):
    (cmd,) = declare("""
        @dataclass(frozen=True)
        class Ask:
            value: Annotated[Secret, Limit(0, 20)]
        @panel.action("specimen.fixed", WRITES, label="Check", menu=("Tools",), fixed=True)
        def check(call, request: Ask) -> Done: ...
    """)
    assert commands.describe(cmd, cmd.id)["fixed"] is True
    assert commands.secret_fields(cmd) == ("value",)
    assert commands.held_of(cmd, {"value": "a"}) == ()
    assert type(commands.parse(cmd, {"value": ""}, None).value) is Secret
    for raw in [{}, {"value": None}, {"value": "x" * 21}]:
        with pytest.raises(commands.Refused) as caught:
            commands.parse(cmd, raw, None)
        assert caught.value.field == "value"
        assert "xxx" not in caught.value.description


def test_fixed_failure_text_keeps_only_locations(declare, monkeypatch):
    from src.ui.web.workspace.kit import web_context

    (cmd,) = declare("""
        @dataclass(frozen=True)
        class Ask:
            password: Annotated[Secret, Limit(1, 20)]
        @panel.action("specimen.fixed", WRITES, label="Check", menu=("Tools",), fixed=True)
        def check(call, request: Ask) -> Done:
            try:
                raise ValueError(request.password)
            except ValueError as cause:
                raise RuntimeError(request.password) from cause
    """)
    monkeypatch.setattr(web_context, "call_of", lambda *args: None)
    run = commands.legacy_callable(cmd, None)
    for value in ["a", "password", "invalid", "01234567890123456789"]:
        with pytest.raises(commands.Failed) as caught:
            run(types.SimpleNamespace(request={"password": value}))
        assert re.fullmatch(r"RuntimeError\n(  [\w.]+:\d+\n)+  other code\nraised while handling\n"
                            r"ValueError\n  other code\n", str(caught.value))


def test_fixed_words_are_independent_of_the_password(monkeypatch, caplog):
    from unittest.mock import patch

    from tests.workspace import bench as rig

    panel = Panel("broadcast", "fixed", "Fixed")

    @dataclass(frozen=True)
    class Ask:
        password: Annotated[Secret, Limit(1, 20)]
        mode: Literal["ok", "refuse", "error"]

    @dataclass(frozen=True)
    class Said:
        words: str

    @panel.action("specimen.fixed", commands.WRITES, fixed=True, label="Check", menu=("Tools",),
                  subjects=lambda call, req: (commands.Subject("sample", "item"),),
                  review=lambda call, req: "Check the password.")
    def action(call, request: Ask) -> Said:
        assert not call.held
        call.audit("password check", result="invalid password")
        if request.mode == "refuse":
            raise commands.Refused("invalid", "The password was refused.", field="password")
        if request.mode == "error":
            raise RuntimeError(request.password)
        return Said("The password was checked.")

    original = rig._open_specimen

    def collect(module):
        return original(module) + ((action,) if module.__name__.endswith(".specimen") else ())

    monkeypatch.setattr(rig, "_open_specimen", collect)
    with rig.workspace_app() as app:
        bench = rig.signed_in(app, "broadcast")
        field = app.extensions["cc_field"]

        def capture(value, mode):
            caplog.clear()
            post, replies = bench.client.post, []

            def record(*args, **kwargs):
                reply = post(*args, **kwargs)
                replies.append((reply.status_code, {k: v for k, v in reply.json.items()
                                                    if k not in {"decision", "requestId"}}))
                return reply

            with patch.object(field, "audit", wraps=field.audit) as audit, patch.object(bench.client, "post", record):
                out = bench.send(action.id, password=value, mode=mode)
            assert replies[0][0] == 428 and replies[0][1]["withheld"] == ["password"]
            assert out.review.endswith("Check the password.")
            assert out.state == {"ok": "done", "refuse": "refused", "error": "unknown"}[mode]
            entries = [row for row in bench.unseen() if row["requestId"] == out.request_id]
            notes = [(args, facts) for args, facts in audit.call_args_list]
            assert any(args[0] == "password check" and facts["result"] == "invalid password"
                       for args, facts in notes)
            if mode == "refuse":
                assert out.reason == "The password was refused." and out.code == "invalid"
                assert entries and entries[0]["reason"] == out.reason
            if mode == "error":
                assert "RuntimeError" in caplog.text
            messages = [record.getMessage().replace(out.request_id, "id") for record in caplog.records]
            records = [{k: v for k, v in row.items() if k not in {"requestId", "started", "finished"}}
                       for row in entries]
            text = json.dumps([replies, records, notes, messages])
            reference = re.search(r"Reference ([a-f0-9]{8})\.", out.reason)
            return text.replace(reference[1], "reference") if reference else text

        for mode in ["ok", "refuse", "error"]:
            for word in ["a", "password", "invalid", "01234567890123456789"]:
                assert capture(word, mode) == capture("z" * len(word), mode)


def test_once_is_an_action_result_field(declare):
    (cmd,) = declare("""
        @dataclass(frozen=True)
        class Code:
            words: Once
        @panel.action("specimen.code", WRITES, label="Issue", menu=("Tools",))
        def issue(call, request: Empty) -> Code:
            return Code(Once("sample"))
    """)
    desc = commands.describe(cmd, cmd.id)
    assert desc["result"]["fields"][0]["of"]["type"] == "once"
    assert serialize(cmd, cmd.fn(None, None))[0] == {"words": "sample"}


@pytest.mark.parametrize(("req", "result", "action"), [
    ("Code", "Done", True), ("Empty", "Code", False), ("Empty", "Nested", True),
    ("Empty", "Many", True), ("Empty", "list[Code]", True), ("Empty", "Once", True),
    ("Empty", "Paged[Code]", True),
])
def test_once_is_not_a_request_query_or_nested_value(declare, req, result, action):
    with pytest.raises(ValueError) as caught:
        declare(f"""
            @dataclass(frozen=True)
            class Code:
                words: Once
            @dataclass(frozen=True)
            class Nested:
                inner: Code
            @dataclass(frozen=True)
            class Many:
                words: list[Once]
            @panel.{"action" if action else "query"}("specimen.code", {"WRITES," if action else ""}
                label="Issue", menu=("Tools",))
            def issue(call, request: {req}) -> {result}: ...
        """)
    assert str(caught.value).startswith("broken_specimen: specimen.code: ")
    assert str(caught.value).endswith("A text shown one time is a direct field of an action's result.")
