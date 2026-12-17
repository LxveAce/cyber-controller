"""Read-only display queries over authorized, immutable table snapshots."""

import hashlib
import json
import math
import operator
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from ipaddress import ip_address

from flask import abort, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge, UnprocessableEntity

from src.core.toolkit.display_query import DisplayQuery, QueryError

type Row = Mapping[str, object]
type Predicate = Callable[[Row], bool | None]
MAX_TABLE_ROWS = 10_000


@dataclass(frozen=True)
class Table:
    """The provider supplies a new revision whenever rows or their order change."""

    schema_version: int
    revision: int
    row_key: str
    fields: Sequence[dict]
    rows: Sequence[Row]
    filter_limit_message: str | None = None


_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*+"?|==|!=|<=|>=|[^\s"(),{}\[\]<>!=]+|\S|\Z')
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z")
_ORDERED = {"number", "timestamp"}
_INTEGER_LIMIT = 10**128
_COMPARE = {
    "==": operator.eq, "!=": operator.ne, "<": operator.lt, ">": operator.gt,
    "<=": operator.le, ">=": operator.ge,
}


def _scalar(kind, value):
    if kind == "number":
        if type(value) is int and abs(value) < _INTEGER_LIMIT:
            return value
        if type(value) is float and math.isfinite(value):
            return value
    elif kind == "boolean":
        if type(value) is bool:
            return value
    elif isinstance(value, str):
        if kind == "string":
            return value
        if kind == "ip" and "%" not in value and str(ip_address(value)) == value:
            return value
        if kind == "timestamp" and _UTC.fullmatch(value):
            stamp = datetime.fromisoformat(value)
            seconds = stamp.toordinal() * 86400 + stamp.hour * 3600 + stamp.minute * 60
            return (seconds + stamp.second) * 1_000_000 + stamp.microsecond
    raise ValueError("Invalid field value")


def _combine(terms: list[Predicate], decisive: bool) -> Predicate:
    if len(terms) == 1:
        return terms[0]

    def evaluate(row):
        result = not decisive
        for term in terms:
            value = term(row)
            if value is decisive:
                return decisive
            if value is None:
                result = None
        return result

    return evaluate


def _comparison(symbol, target):
    literal = json.dumps(target, ensure_ascii=False)
    # The engine accepts fixed-point literals only. Expanding an exponent can
    # exceed its 128-character limit even for a finite three-digit mantissa.
    if type(target) is float and "e" in literal:
        compare = _COMPARE[symbol]
        reduce_values = all if symbol == "!=" else any
        return lambda values: reduce_values(compare(v, target) for v in values)
    engine = DisplayQuery(f"v{symbol}{literal}")
    return lambda values: engine.matches({"v": values})


class _Parser:
    def __init__(self, expression, fields):
        if len(expression) > 4096:
            raise QueryError("Shorten the expression.", 4096, 4097)
        self.fields = {field["id"]: field for field in fields}
        self.uses = Counter()
        self.tokens = _TOKEN.finditer(expression)
        self.token = next(self.tokens)

    def error(self, message):
        return QueryError(message, *self.token.span())

    def take(self):
        token = self.token.group()
        self.token = next(self.tokens)
        return token

    def accept(self, text):
        if self.token.group() != text:
            return False
        self.take()
        return True

    def expect(self, text):
        if not self.accept(text):
            raise self.error(f"Expected '{text}'.")

    def parse(self) -> Predicate:
        if not self.token.group():
            return lambda row: True
        test = self.expression(0)
        if self.token.group():
            raise self.error("Expected 'and', 'or' or the end of the expression.")
        return test

    def expression(self, depth):
        terms = [self.conjunction(depth)]
        while self.accept("or"):
            terms.append(self.conjunction(depth))
        return _combine(terms, True)

    def conjunction(self, depth):
        terms = [self.unary(depth)]
        while self.accept("and"):
            terms.append(self.unary(depth))
        return _combine(terms, False)

    def unary(self, depth):
        if depth >= 32 and self.token.group() in ("not", "("):
            raise self.error("Reduce nesting to 32 levels.")
        if self.accept("not"):
            term = self.unary(depth + 1)

            def negate(row):
                value = term(row)
                return None if value is None else not value

            return negate
        if self.accept("("):
            term = self.expression(depth + 1)
            self.expect(")")
            return term
        return self.predicate()

    def predicate(self):
        presence = self.accept("exists")
        if presence:
            self.expect("(")
        name = self.token.group()
        if name not in self.fields or not re.fullmatch(r"[a-zA-Z_]\w*(?:\.\w+)*", name, re.ASCII):
            raise self.error("Choose a registered field.")
        self.take()
        self.uses[name] += 1
        field = self.fields[name]
        if presence:
            self.expect(")")
        else:
            compare = self.operator(field)

        def evaluate(row):
            raw = row.get(name)
            if raw is None or (isinstance(raw, (list, tuple)) and not raw):
                return False if presence else None
            if presence:
                return True
            values = raw if field["cardinality"] == "many" else (raw,)
            return compare(tuple(_scalar(field["type"], v) for v in values))

        return evaluate

    def operator(self, field):
        ordered = field["type"] in _ORDERED
        if self.accept("in"):
            if self.accept("{"):
                members = {self.literal(field)}
                count = 1
                while self.accept(","):
                    if count == 128:
                        raise self.error("Use at most 128 set members.")
                    members.add(self.literal(field))
                    count += 1
                self.expect("}")
                return lambda values: not members.isdisjoint(values)
            if not ordered:
                raise self.error("Use a set for this type.")
            self.expect("[")
            low = self.literal(field)
            self.expect(",")
            position = self.token.span()
            high = self.literal(field)
            if high < low:
                raise QueryError("The upper bound is below the lower bound.", *position)
            self.expect("]")
            return lambda values: any(low <= value <= high for value in values)

        symbol = self.token.group()
        if symbol not in _COMPARE:
            raise self.error("Expected a comparison or 'in'.")
        if symbol not in ("==", "!=") and not ordered:
            raise self.error("Only numbers and timestamps support ordering.")
        self.take()
        position = self.token.span()
        target = self.literal(field)
        try:
            return _comparison(symbol, target)
        except QueryError:
            raise QueryError("Shorten the literal.", *position) from None

    def literal(self, field):
        token = self.token.group()
        kind = field["type"]
        try:
            if kind == "number":
                unit = field["unit"]
                if unit:
                    token = token.removesuffix(unit)
                if len(token) > 128 or not _NUMBER.fullmatch(token):
                    raise self.error("Use a decimal number in the field's unit.")
                value = json.loads(token)
                if value == 0 and re.search("[1-9]", token.lower().partition("e")[0]):
                    raise self.error("The number is too small.")
            elif kind == "ip":
                value = token
            elif kind == "boolean":
                if token not in ("true", "false"):
                    raise self.error("Use true or false.")
                value = token == "true"
            else:
                if not token.startswith('"'):
                    raise self.error("Use a double-quoted literal.")
                value = json.loads(token)
            result = _scalar(kind, value)
        except QueryError:
            raise
        except ValueError:
            raise self.error(f"Invalid {kind} literal.") from None
        self.take()
        return result


def compile_query(expression: str, fields: Sequence[dict]) -> Predicate:
    """Return True, False or None (unknown) for each row."""
    return _Parser(expression, fields).parse()


_REQUEST = {"tableRef", "schemaVersion", "expression", "sort", "cursor", "limit", "revision"}


def _read_request():
    if request.content_length is None or request.content_length > 64 * 1024:
        abort(413)
    try:
        body = request.get_json(silent=True)
    except RecursionError:
        abort(400)
    if not isinstance(body, dict) or body.keys() != _REQUEST:
        abort(400)
    for key, minimum, maximum in (
        ("revision", 0, 2**53 - 1), ("schemaVersion", 1, 2**53 - 1), ("limit", 1, 500)
    ):
        if type(body[key]) is not int or not minimum <= body[key] <= maximum:
            abort(400)
    ref = body["tableRef"]
    if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9_:-][A-Za-z0-9_.:-]{0,127}", ref):
        abort(400)
    cursor = body["cursor"]
    if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 80):
        abort(400)
    if not isinstance(body["expression"], str):
        abort(400)
    sort = body["sort"]
    if not isinstance(sort, list) or len(sort) > 4:
        abort(400)
    seen = set()
    for key in sort:
        if not isinstance(key, dict) or key.keys() != {"field", "direction"}:
            abort(400)
        name = key["field"]
        if not isinstance(name, str) or name in seen or key["direction"] not in ("asc", "desc"):
            abort(400)
        seen.add(name)
    return body


def _cursor(body, table, offset):
    binding = [body["tableRef"], table.schema_version, table.revision, body["expression"],
               body["sort"], offset]
    digest = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
    return f"{offset}.{digest}"


def _matching_rows(table, parser, test):
    budget = 1_000_000
    if len(table.rows) > MAX_TABLE_ROWS:
        abort(413)
    if table.row_key not in parser.fields:
        abort(422)
    keys = set()
    for row in table.rows:
        key = row.get(table.row_key)
        if type(key) not in (int, str) or key in keys:
            abort(422)
        keys.add(key)
        for name, field in parser.fields.items():
            value = row.get(name)
            many = field["cardinality"] == "many"
            values = value if many and value is not None else (value,)
            if not isinstance(values, (list, tuple)):
                abort(422)
            if len(values) > 256:
                abort(413)
            cost = 1 + len(values) + sum(len(v) for v in values if isinstance(v, str))
            budget -= cost * (1 + parser.uses[name])
            if budget < 0:
                if parser.uses and table.filter_limit_message:
                    raise QueryError(table.filter_limit_message, 0, parser.token.start())
                abort(413)
            if value is None and field["nullable"]:
                continue
            try:
                for v in values:
                    _scalar(field["type"], v)
            except ValueError:
                abort(422)
        if test(row) is True:
            yield row


def table_fits(table: Table) -> bool:
    """Check the same limits as the first, unfiltered page before offering a table."""
    parser = _Parser("", table.fields)
    try:
        for _ in _matching_rows(table, parser, parser.parse()):
            pass
    except (RequestEntityTooLarge, UnprocessableEntity):
        return False
    return True


def _page(body, table, parser, test):
    for key in body["sort"]:
        field = parser.fields.get(key["field"])
        if not field or field["cardinality"] != "one":
            abort(400)
    offset = 0
    cursor = body["cursor"]
    seek = re.fullmatch(r"seek:([1-9][0-9]{0,3})", cursor or "")
    if seek:
        if body["revision"] != table.revision:
            abort(409)
        offset = int(seek[1])
    elif cursor is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,4}\.[a-f0-9]{64}", cursor):
            abort(409)
        offset = int(cursor.split(".")[0])
        if cursor != _cursor(body, table, offset):
            abort(409)

    matches = list(_matching_rows(table, parser, test))
    for key in reversed(body["sort"]):
        name = key["field"]
        kind = parser.fields[name]["type"]
        present = [row for row in matches if row.get(name) is not None]
        present.sort(key=lambda row: _scalar(kind, row[name]), reverse=key["direction"] == "desc")
        matches = present + [row for row in matches if row.get(name) is None]

    if not seek and offset and offset >= len(matches):
        abort(409)
    end = offset + body["limit"]
    page = [{k: row[k] for k in parser.fields if k in row} for row in matches[offset:end]]
    next_cursor = _cursor(body, table, end) if end < len(matches) else None
    response = jsonify(revision=body["revision"], valid=True, diagnostic=None,
                       total=len(table.rows), matched=len(matches), page=page,
                       nextCursor=next_cursor)
    response.headers["X-Workspace-Offset"] = str(offset)
    return response


def register(app, *, requires_auth, requires_csrf, resolve_table: Callable[[str], Table | None]):
    """resolve_table must return only snapshots authorized for the current session."""

    @app.post("/api/work/query")
    @requires_auth
    @requires_csrf
    def work_query():
        body = _read_request()
        table = resolve_table(body["tableRef"])
        if table is None:
            abort(403)
        if table.schema_version != body["schemaVersion"]:
            abort(409)
        return evaluate(body, table)


def evaluate(body, table):
    """Run a validated display request against an authorized snapshot."""
    try:
        parser = _Parser(body["expression"], table.fields)
        test = parser.parse()
        return _page(body, table, parser, test)
    except QueryError as error:
        diagnostic = dict(message=str(error), start=error.start, end=error.end)
        return jsonify(revision=body["revision"], valid=False, diagnostic=diagnostic,
                       matched=None, total=None, page=[], nextCursor=None)
