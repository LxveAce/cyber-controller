import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Annotated, Literal

import pytest

from src.ui.web.workspace.kit.commands import Named, Offer, Paged, Refused, Shown, Sift, Words
from src.ui.web.workspace.kit.listing import listed

CASES = json.loads(Path(__file__).with_name("list_cases.json").read_text("utf-8"))


Radio = Annotated[Literal["wifi", "bluetooth"], Words({"wifi": "Wi-Fi"})]


class Grade(Enum):
    EMPTY = ""
    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True)
class Row:
    id: str
    name: str = ""
    title: str = ""
    label: str = ""
    description: str = ""
    size: Annotated[float | None, Shown(unit="ms", empty="missing")] = None
    on: bool | None = None
    tags: list[str] | None = None
    radio: Radio | None = None
    radios: list[Radio] | None = None
    rank: Literal["none", "low", "medium", "high"] = "none"
    grade: Grade = Grade.NONE
    secret: Annotated[str, Shown(hidden=True)] = "hidden"
    open: Offer = Offer("offer", {})
    port: Annotated[str, Named("device"), Shown(view="bars")] = ""


@pytest.mark.parametrize("case", CASES["cases"])
def test_order(case):
    name = case["name"]
    rows = [Row(str(i), **{name: Grade(v) if name == "grade" else v})
            for i, v in enumerate(case["values"])]
    for direction in ("up", "down"):
        if direction in case:
            sift = Sift(name, direction == "down", "match")
            matched = [Row(**{**vars(row), "port": "match"}) for row in rows]
            assert listed([*matched, Row("extra")], sift, limit=len(rows)) == Paged(
                [matched[i] for i in case[direction]], len(rows), all=len(rows) + 1)


@pytest.mark.parametrize(("find", "ids"), CASES["filters"])
def test_filter(find, ids):
    rows = [Row(**raw) for raw in CASES["rows"]]
    page = listed(rows, Sift(None, False, find), limit=1)
    assert page == Paged([rows[i] for i in ids[:1]], len(ids), all=2)


@pytest.mark.parametrize(("number", "text"), CASES["fractions"])
def test_filter_fraction(number, text):
    row = Row("a", size=number)
    assert listed([row, Row("b")], Sift(None, False, text), limit=1).rows == [row]


def test_long_filter():
    rows = [Row(str(i), radio="wifi" if i == 2555 else "bluetooth",
                radios=["wifi"] if i == 2999 else []) for i in range(3000)]
    assert listed(rows, Sift(None, False, "Wi-Fi")) == Paged([rows[2555], rows[-1]], 2, all=3000)


def test_limit_and_column_names():
    rows = [Row("a", port="COM9"), Row("b", port="COM2")]
    sift = Sift("device", False, "")
    assert listed(rows, sift) == Paged(rows, 2)
    assert listed(rows, sift, limit=1) == Paged(rows[1:], 2, all=2)
    for name in ("id", "secret", "open", "port", "bad"):
        with pytest.raises(Refused) as caught:
            listed(rows, Sift(name, False, ""))
        assert (caught.value.why, caught.value.field) == ("invalid", "sift")


def test_bound():
    rows = [Row(str(i), f"COM{5000 - i}", size=i, on=True, tags=["one", "two"]) for i in range(5000)]
    times = []
    for _ in range(9):
        start = perf_counter()
        page = listed(rows, Sift("name", False, "com yes"))
        times.append((perf_counter() - start) * 1000)
        assert (len(page.rows), page.total, page.rows[0].name) == (500, 5000, "COM1")
    print(f"listed median {median(times):.2f} worst {max(times):.2f} ms")
    assert median(times) < 240


def test_limits_never_send_more_than_500():
    rows = [Row(str(i)) for i in range(800)]
    assert len(listed(rows, None, limit=800).rows) == 500
    with pytest.raises(ValueError):
        listed(rows, None, limit=-1)


def test_view_can_show_a_record():
    @dataclass(frozen=True)
    class Value:
        code: str

    @dataclass(frozen=True)
    class Reading:
        value: Annotated[Value, Shown(view="reading")]

    rows = [Reading(Value("COM10")), Reading(Value("COM9"))]
    assert listed(rows, Sift("value", False, "com"), limit=1).rows == rows[1:]
