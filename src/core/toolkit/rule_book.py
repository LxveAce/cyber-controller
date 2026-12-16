"""Ordered display colours and named column layouts for decoded fields."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass

from .display_query import _TOKEN, DisplayQuery, Fields, QueryError, Scalar

_KEYWORDS = {"not", "and", "or", "in", "true", "false"}
type Cell = Scalar | tuple[Scalar, ...] | None


@dataclass(frozen=True, slots=True)
class Style:
    label: str
    colour: str


@dataclass(frozen=True, slots=True)
class ColourRule:
    name: str
    expression: str
    colour: str
    enabled: bool = True

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.colour.strip():
            raise ValueError("A rule needs a visible name and colour")


@dataclass(frozen=True, slots=True)
class Column:
    title: str
    expression: str


@dataclass(frozen=True, slots=True)
class ColumnProfile:
    name: str
    columns: tuple[Column, ...]

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.columns:
            raise ValueError("A profile needs a name and at least one column")
        titles = {column.title for column in self.columns}
        if len(titles) != len(self.columns) or any(not title.strip() for title in titles):
            raise ValueError("Column titles must be visible and unique")

    def to_json(self) -> dict:
        return {"name": self.name, "columns": [asdict(column) for column in self.columns]}

    @classmethod
    def from_json(cls, data: object) -> ColumnProfile:
        if not isinstance(data, dict) or not isinstance(data.get("name"), str):
            raise ValueError("Expected a profile name")
        items = data.get("columns")
        if not isinstance(items, list):
            raise ValueError("Expected a list of columns")
        columns = []
        for item in items:
            match item:
                case {"title": str(title), "expression": str(expression)}:
                    columns.append(Column(title, expression))
                case _:
                    raise ValueError("Expected a column title and display expression")
        return cls(data["name"], tuple(columns))


@dataclass(frozen=True, slots=True)
class Compiled[T: ColourRule | Column]:
    source: T
    query: DisplayQuery | None
    reason: str = ""
    field_name: str | None = None

    @property
    def enabled(self) -> bool:
        return self.query is not None


def _compile[T: ColourRule | Column](source: T, known: frozenset[str]) -> Compiled[T]:
    if isinstance(source, ColourRule) and not source.enabled:
        return Compiled(source, None, "Disabled by user")
    try:
        query = DisplayQuery(source.expression)
    except QueryError as error:
        return Compiled(source, None, f"{error} at character {error.start + 1}")

    # Check every branch with the query lexer, including names skipped by short circuiting.
    expression = source.expression.strip()
    for token in _TOKEN.finditer(expression):
        name = token.group()
        if token.lastgroup != "name" or name in _KEYWORDS:
            continue
        if name not in known:
            return Compiled(source, None, f"Unknown field '{name}'")
        if name == expression:
            return Compiled(source, query, field_name=name)
    return Compiled(source, query)


class RuleBook:
    """Compile against the available field names, independent of any one record."""

    def __init__(
        self,
        known_fields: Iterable[str],
        rules: Iterable[ColourRule] = (),
        profiles: Iterable[ColumnProfile] = (),
    ) -> None:
        known = frozenset(known_fields)
        self._rules = tuple(_compile(rule, known) for rule in rules)
        if len({rule.source.name for rule in self._rules}) != len(self._rules):
            raise ValueError("Rule names must be unique")
        self.profiles: dict[str, tuple[Compiled[Column], ...]] = {}
        for profile in profiles:
            if profile.name in self.profiles:
                raise ValueError("Profile names must be unique")
            self.profiles[profile.name] = tuple(_compile(c, known) for c in profile.columns)

    @property
    def rules(self) -> tuple[Compiled[ColourRule], ...]:
        return self._rules

    def reorder(self, names: Iterable[str]) -> None:
        order = tuple(names)
        by_name = {rule.source.name: rule for rule in self._rules}
        if len(order) != len(by_name) or set(order) != by_name.keys():
            raise ValueError("Include every rule name exactly once")
        self._rules = tuple(by_name[name] for name in order)

    def match(self, fields: Fields) -> Style | None:
        for rule in self._rules:
            if rule.query is not None and rule.query.matches(fields):
                return Style(rule.source.name, rule.source.colour)
        return None

    def columns(self, profile: str, fields: Fields) -> dict[str, Cell]:
        """Bare fields show their values. Other expressions show a Boolean result."""
        cells: dict[str, Cell] = {}
        for column in self.profiles[profile]:
            title = column.source.title
            if column.query is None:
                cells[title] = None
                continue
            matched = column.query.matches(fields)
            if column.field_name is not None:
                value = fields[column.field_name] if matched else None
                cells[title] = tuple(value) if isinstance(value, list) else value
            else:
                cells[title] = matched
        return cells
