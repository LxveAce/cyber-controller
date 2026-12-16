"""Compile display filters for mappings of field names to typed values.

A bare field tests presence. Compare with ==, !=, <, <=, > or >=, or use
membership such as `size in {0, 4..8, 12}`. Numeric intervals include both ends.
Text uses JSON double quotes. Boolean literals are true and false.
In descending precedence, use not (!), and (&&), or (||), and group with ().
"""

import json
import operator
import re
from collections.abc import Callable, Mapping
from typing import TypeGuard

type Scalar = bool | int | float | str
type Fields = Mapping[str, Scalar | list[Scalar] | tuple[Scalar, ...]]
type _Predicate = Callable[[Fields], bool]
type _Test = Callable[[Scalar], bool]

_MAX_LENGTH = 4096
_MAX_DEPTH = 32
_COMPARE = {
    "==": operator.eq,
    "!=": operator.ne,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
}
_TOKEN = re.compile(
    r'(?P<name>[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_0-9]+)*)'
    r'|(?P<number>-?(?:0[xX][0-9a-fA-F]+|[0-9]+(?:\.[0-9]+)?))\b'
    r'|(?P<string>"(?:[^"\\]|\\.)*")'
    r'|==|!=|<=|>=|\.\.|&&|\|\||\S|\Z'
)


class QueryError(ValueError):
    """A diagnostic with a half-open character span, empty at end of input."""

    def __init__(self, message: str, start: int, end: int):
        super().__init__(message)
        self.start = start
        self.end = min(end, start + 32)


class DisplayQuery:
    """Parse once and match many records. Invalid expressions raise QueryError."""

    def __init__(self, expression: str):
        if len(expression) > _MAX_LENGTH:
            raise QueryError("Expression is too long", _MAX_LENGTH, _MAX_LENGTH + 1)
        parser = _Parser(expression)
        self._predicate = parser.disjunction(0)
        if parser.current.group():
            raise parser.error("Expected a Boolean operator or the end of the expression")

    def matches(self, fields: Fields) -> bool:
        """Match any occurrence, except != requires all occurrences to differ.

        Missing fields and empty sequences fail every field test. Numbers,
        text and booleans are distinct, even for inequality.
        """
        return self._predicate(fields)


def _numeric(value: Scalar) -> TypeGuard[int | float]:
    return type(value) in (int, float)


def _comparison(symbol: str, target: Scalar) -> _Test:
    compare = _COMPARE[symbol]
    if _numeric(target):
        return lambda value: _numeric(value) and compare(value, target)
    return lambda value: type(value) is type(target) and compare(value, target)


class _Parser:
    def __init__(self, expression: str):
        self.tokens = _TOKEN.finditer(expression)
        self.current = next(self.tokens)

    def error(self, message: str) -> QueryError:
        return QueryError(message, *self.current.span())

    def advance(self) -> None:
        self.current = next(self.tokens)

    def accept(self, *choices: str) -> bool:
        if self.current.group() not in choices:
            return False
        self.advance()
        return True

    def disjunction(self, depth: int) -> _Predicate:
        terms = [self.conjunction(depth)]
        while self.accept("or", "||"):
            terms.append(self.conjunction(depth))
        if len(terms) == 1:
            return terms[0]
        return lambda fields: any(term(fields) for term in terms)

    def conjunction(self, depth: int) -> _Predicate:
        terms = [self.factor(depth)]
        while self.accept("and", "&&"):
            terms.append(self.factor(depth))
        if len(terms) == 1:
            return terms[0]
        return lambda fields: all(term(fields) for term in terms)

    def factor(self, depth: int) -> _Predicate:
        if depth >= _MAX_DEPTH and self.current.group() in ("not", "!", "("):
            raise self.error("Expression is nested too deeply")
        if self.accept("not", "!"):
            term = self.factor(depth + 1)
            return lambda fields: not term(fields)
        if self.accept("("):
            term = self.disjunction(depth + 1)
            if not self.accept(")"):
                raise self.error("Expected ')'")
            return term
        return self.field()

    def field(self) -> _Predicate:
        name = self.current.group()
        if self.current.lastgroup != "name" or name in ("and", "or", "in", "true", "false"):
            raise self.error("Expected a field name")
        self.advance()
        symbol = self.current.group()
        if self.accept("in"):
            test = self.membership()
        elif symbol in _COMPARE:
            self.advance()
            target = self.literal()
            if symbol not in ("==", "!=") and not _numeric(target):
                raise self.error("Expected a number for ordered comparison")
            self.advance()
            test = _comparison(symbol, target)
        else:
            test = None

        def matches(fields: Fields) -> bool:
            value = fields.get(name)
            if value is None:
                return False
            values = value if isinstance(value, (list, tuple)) else (value,)
            if not values or test is None:
                return bool(values)
            if symbol == "!=":
                return all(test(item) for item in values)
            return any(test(item) for item in values)

        return matches

    def membership(self) -> _Test:
        if not self.accept("{"):
            return self.member(require_range=True)
        items = [self.member()]
        while self.accept(","):
            items.append(self.member())
        if not self.accept("}"):
            raise self.error("Expected ',' or '}'")
        return lambda value: any(item(value) for item in items)

    def member(self, *, require_range: bool = False) -> _Test:
        start = self.current.span()
        low = self.literal()
        self.advance()
        if self.current.group() != "..":
            if require_range:
                raise self.error("Expected '..' for a range or braces around a set")
            return _comparison("==", low)
        if not _numeric(low):
            raise QueryError("A range must start with a number", *start)
        self.advance()
        high = self.literal()
        if not _numeric(high) or high < low:
            raise self.error("Expected a number at least as large as the start of the range")
        self.advance()
        return lambda value: _numeric(value) and low <= value <= high

    def literal(self) -> Scalar:
        token = self.current.group()
        if token in ("true", "false"):
            return token == "true"
        if self.current.lastgroup == "string":
            try:
                return json.loads(token)
            except json.JSONDecodeError:
                raise self.error("Invalid quoted text") from None
        if self.current.lastgroup == "number":
            if len(token) > 128:
                raise self.error("Number is too long")
            if "." in token:
                return float(token)
            return int(token, 16 if "x" in token.lower() else 10)
        raise self.error("Expected a number, quoted text, true or false")
