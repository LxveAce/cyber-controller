import json
from dataclasses import replace
from functools import wraps
from itertools import product
from pathlib import Path

import pytest
from flask import Flask, abort, request

from src.ui.web.workspace.kit import query

KIT = Path(query.__file__).parent
CONTRACT = json.loads((KIT / "query.json").read_text(encoding="utf-8"))
CORPUS = json.loads((KIT / CONTRACT["corpus"]).read_text(encoding="utf-8"))
TABLE = query.Table(
    schema_version=CORPUS["schemaVersion"], revision=7, row_key=CORPUS["rowKey"],
    fields=CORPUS["fields"], rows=CORPUS["rows"],
)
REQUEST = dict(tableRef="sample", schemaVersion=1, expression="", sort=[], cursor=None,
               limit=10, revision=2)
HEADERS = {"X-Fixture": "signed-in", CONTRACT["csrfHeader"]: "fixture"}


@pytest.fixture
def client():
    app = Flask(__name__)
    app.testing = True

    def guard(header, status):
        def decorate(view):
            @wraps(view)
            def checked():
                if request.headers.get(header) != HEADERS[header]:
                    abort(status)
                return view()
            return checked
        return decorate

    tables = {"sample": TABLE}
    query.register(
        app, requires_auth=guard("X-Fixture", 401),
        requires_csrf=guard(CONTRACT["csrfHeader"], 403), resolve_table=tables.get,
    )
    return app.test_client(), tables


def post(client, status=200, **changes):
    reply = client[0].post(CONTRACT["path"], headers=HEADERS, json=REQUEST | changes)
    assert reply.status_code == status, reply.data
    return reply.get_json()


def test_contract_and_guards(client):
    http, _ = client
    assert CORPUS["fixture"] == "synthetic"
    assert CONTRACT["version"] == CORPUS["version"] == 1
    assert CONTRACT["method"] == "POST"
    assert REQUEST.keys() == CONTRACT["request"].keys()
    assert http.get(CONTRACT["path"]).status_code == 405
    assert http.post(CONTRACT["path"]).status_code == 401
    assert http.post(CONTRACT["path"], headers={"X-Fixture": "signed-in"}).status_code == 403
    assert http.post(CONTRACT["path"], headers=HEADERS, data="bad").status_code == 400
    assert post(client, 403, tableRef="private") == post(client, 403, tableRef="unknown")
    post(client, 409, schemaVersion=2)


@pytest.mark.parametrize("case", CORPUS["cases"], ids=lambda c: c["expression"])
def test_truth_and_page(client, case):
    test = query.compile_query(case["expression"], TABLE.fields)
    assert [test(row) for row in TABLE.rows] == case["truth"]
    page = [row for row, keep in zip(TABLE.rows, case["truth"], strict=True) if keep is True]
    result = post(client, expression=case["expression"])
    assert result.keys() == CONTRACT["response"].keys()
    assert result == dict(revision=2, valid=True, diagnostic=None, matched=len(page),
                          total=4, page=page, nextCursor=None)


@pytest.mark.parametrize("case", CORPUS["invalid"], ids=lambda c: c["expression"])
def test_invalid_span(client, case):
    result = post(client, expression=case["expression"])
    assert result["valid"] is False and result["matched"] is None
    assert result["page"] == [] and result["nextCursor"] is None
    diagnostic = result["diagnostic"]
    assert 0 < len(diagnostic["message"]) <= 100
    assert [diagnostic["start"], diagnostic["end"]] == case["span"]


def test_full_three_valued_truth_table():
    fields = [dict(TABLE.fields[2], id=name) for name in ("a", "b")]
    conjunction = query.compile_query("a == true and b == true", fields)
    disjunction = query.compile_query("a == true or b == true", fields)
    negate = query.compile_query("not a == true", fields)
    for a, b in product((False, None, True), repeat=2):
        row = {"a": a, "b": b}
        assert conjunction(row) is (False if False in (a, b) else None if None in (a, b) else True)
        assert disjunction(row) is (True if True in (a, b) else None if None in (a, b) else False)
        assert negate(row) is (None if a is None else not a)


@pytest.mark.parametrize("changes", [
    {"revision": True}, {"revision": -1}, {"schemaVersion": 1.0}, {"tableRef": "../sample"},
    {"limit": 0}, {"limit": True}, {"limit": 501}, {"cursor": 0}, {"expression": []},
    {"sort": {}}, {"sort": [{"field": "item.ms", "direction": "asc"}]},
    {"sort": [{"field": "private", "direction": "asc"}]},
    {"sort": [{"field": "name", "direction": "other"}]},
    {"sort": [{"field": "name", "direction": "asc"}] * 2},
    {"rows": [{"id": "x"}]}, {"fields": []}, {"scope": "changed"},
])
def test_reject_request(client, changes):
    post(client, 400, **changes)


def test_cursor_binds_snapshot_filter_and_sort_and_rechecks_access(client):
    params = dict(sort=[dict(field="name", direction="desc")], limit=2)
    first = post(client, **params)
    assert [row["id"] for row in first["page"]] == ["c", "b"]
    cursor = first["nextCursor"]
    assert cursor
    last = post(client, **params, cursor=cursor, revision=3)
    assert [row["id"] for row in last["page"]] == ["a", "d"]
    assert last["nextCursor"] is None and last["revision"] == 3
    post(client, 409, **params, cursor=cursor, expression="exists(id)")
    post(client, 409, cursor=cursor)
    post(client, 409, **params, cursor=cursor + "x")
    client[1]["sample"] = replace(TABLE, revision=8)
    post(client, 409, **params, cursor=cursor)
    client[1].clear()
    post(client, 403, **params, cursor=cursor)


def test_only_registered_values_leave_the_server(client):
    client[1]["sample"] = replace(TABLE, rows=[{"id": "x", "private": "hidden"}])
    assert post(client)["page"] == [{"id": "x"}]
    assert not post(client, expression="exists(private)")["valid"]


def test_parser_limits(client):
    limits = CONTRACT["limits"]
    post(client, 413, expression=" " * limits["requestBytes"])
    assert post(client, limit=limits["page"])["valid"]
    number = "1" * limits["numericLiteral"]
    assert post(client, expression="item.ms == " + number)["valid"]
    assert not post(client, expression="item.ms == " + number + "1")["valid"]
    for prefix, suffix in [("(", ")"), ("not ", "")]:
        at_limit = prefix * limits["depth"] + "exists(ok)" + suffix * limits["depth"]
        assert post(client, expression=at_limit)["valid"]
        error = post(client, expression=prefix + at_limit + suffix)["diagnostic"]
        assert error["start"] == len(prefix) * limits["depth"]
    assert post(client, expression=" " * limits["expression"])["valid"]
    assert post(client, expression=" " * (limits["expression"] + 1))["diagnostic"]["start"] == 4096
    error = post(client, expression="x" * 200)["diagnostic"]
    assert error["end"] - error["start"] == limits["span"]
    members = ",".join(map(str, range(limits["members"])))
    assert post(client, expression=f"item.ms in {{{members}}}")["valid"]
    assert not post(client, expression=f"item.ms in {{{members},200}}")["valid"]


def test_refuse_excess_work_without_partial_counts(client):
    limits = CONTRACT["limits"]
    for rows in [
        [{"id": "x"}] * (limits["rows"] + 1),
        [{"id": "x", "item.ms": [1] * (limits["occurrences"] + 1)}],
        [{"id": str(i), "item.ms": [1] * 200} for i in range(100)],
    ]:
        client[1]["sample"] = replace(TABLE, rows=rows)
        post(client, 413, expression=" or ".join(["item.ms == 0"] * 60))
    fields = [TABLE.fields[0], dict(TABLE.fields[3], cardinality="many")]
    rows = [{"id": str(i), "name": [""] * 200} for i in range(100)]
    client[1]["sample"] = replace(TABLE, fields=fields, rows=rows)
    post(client, 413, expression=" or ".join(['name == "x"'] * 60))


@pytest.mark.parametrize("rows", [
    [{"id": "x"}, {"id": "x"}], [{}], [{"id": "x", "ok": 0}],
    [{"id": "x", "item.ms": 1}], [{"id": "x", "item.ms": [False]}],
    [{"id": "x", "item.ms": [float("nan")]}],
])
def test_invalid_snapshot_never_returns_misleading_counts(client, rows):
    client[1]["sample"] = replace(TABLE, rows=rows)
    post(client, 422)


def test_blank_no_matches_and_empty_table(client):
    assert post(client, expression="item.ms == 99")["matched"] == 0
    client[1]["sample"] = replace(TABLE, rows=[])
    empty = post(client)
    assert empty["valid"] and empty["matched"] == empty["total"] == 0


def test_long_flat_expression_and_unicode_spans(client):
    chain = " or ".join(["ok == false"] * 250)
    assert post(client, expression=chain)["page"] == [TABLE.rows[0]]
    expression = 'name == "🌱" and ?'
    diagnostic = post(client, expression=expression)["diagnostic"]
    assert expression[diagnostic["start"]:diagnostic["end"]] == "?"


def test_exponent_comparisons_keep_the_original_value(client):
    client[1]["sample"] = replace(TABLE, rows=[{"id": "a", "item.ms": [1e-300, 1e300]}])
    for operator, count in [("==", 1), ("!=", 0), (">", 0), (">=", 1), ("<", 1), ("<=", 1)]:
        assert post(client, expression=f"item.ms {operator} 1e300")["matched"] == count
