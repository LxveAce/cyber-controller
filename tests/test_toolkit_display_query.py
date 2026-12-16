import pytest

from src.core.toolkit.display_query import DisplayQuery, QueryError


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("count", True),
        ("count == 0", True),
        ("enabled", True),
        ("enabled == false", True),
        ('label == ""', True),
        ("label", True),
        ("absent", False),
        ("absent == 0", False),
        ("absent != 0", False),
        ("not absent", True),
        ("empty", False),
        ("empty != 0", False),
        ("enabled == 0", False),
        ("enabled != 0", False),
        ("count in {false, true}", False),
        ('count == "0"', False),
        ("enabled < 1", False),
    ],
)
def test_presence_and_typed_literals(expression, expected):
    fields = {"count": 0, "enabled": False, "label": "", "empty": []}
    assert DisplayQuery(expression).matches(fields) is expected


def test_boolean_precedence_and_grouping():
    fields = {"a": 0, "c": 1}
    assert DisplayQuery("a or b and c == 2").matches(fields)
    assert not DisplayQuery("(a or b) and c == 2").matches(fields)
    assert not DisplayQuery("not b and not a").matches(fields)
    assert DisplayQuery("not (b and not a)").matches(fields)
    assert DisplayQuery("!b && (c == 1 || !a)").matches(fields)


def test_reuse_query_with_repeated_fields():
    query = DisplayQuery('item.id in {0, 4..6, 10} and tag in {"blue", "red"}')
    assert query.matches({"item.id": [3, 4], "tag": ("green", "blue")})
    assert query.matches({"item.id": 6, "tag": "red"})
    assert query.matches({"item.id": 10, "tag": "blue"})
    assert not query.matches({"item.id": [3, 7], "tag": "red"})
    assert not query.matches({"item.id": 5, "tag": "redder"})
    assert not query.matches({})


def test_repeated_inequality_requires_every_value_to_differ():
    fields = {"item.id": (1, 2, 3)}
    assert DisplayQuery("item.id == 2").matches(fields)
    assert not DisplayQuery("item.id != 2").matches(fields)
    assert DisplayQuery("item.id != 4").matches(fields)


def test_numeric_bounds():
    query = DisplayQuery("offset >= -1.5 and offset < 0x10")
    assert query.matches({"offset": -1.5})
    assert not query.matches({"offset": 16})
    assert DisplayQuery("offset > -2 and offset <= 0").matches({"offset": 0})
    interval = DisplayQuery("offset in -2..2")
    assert interval.matches({"offset": [-4, 0.5]})
    assert not interval.matches({"offset": [-4, 4]})


def test_quoted_text_and_field_names_are_data():
    query = DisplayQuery(r'order.name == "a \"quote\" or (b)" and android')
    assert query.matches({"order.name": 'a "quote" or (b)', "android": False})
    assert not query.matches({"order": 'a "quote" or (b)', "android": True})


@pytest.mark.parametrize(
    "expression",
    [
        "",
        "  ",
        "x and",
        "a b",
        "(x",
        "x)",
        "x == 1 == 1",
        "x == 1and y",
        "x == value",
        "x in {}",
        "x in {1,}",
        "x in {1 2}",
        "x in 1",
        "x in {3..2}",
        "x in 1..true",
        'x < "1"',
        'x == "unfinished',
        r'x == "\q"',
        'open("file")',
        "x[0]",
        "x or (y + 1)",
        "x == " + "z" * 500,
        "x == " + "9" * 200,
    ],
)
def test_invalid_input_has_bounded_diagnostic(expression):
    with pytest.raises(QueryError) as raised:
        DisplayQuery(expression)
    error = raised.value
    assert 0 <= error.start <= error.end <= len(expression)
    assert error.end - error.start <= 32
    assert 0 < len(str(error)) < 100


@pytest.mark.parametrize(
    ("expression", "unexpected"),
    [('  label == "é" and (x >= )', ")"), ("x in false..1", "false")],
)
def test_error_marks_the_unexpected_token_in_the_original_text(expression, unexpected):
    with pytest.raises(QueryError) as raised:
        DisplayQuery(expression)
    error = raised.value
    assert expression[error.start:error.end] == unexpected


@pytest.mark.parametrize(("prefix", "suffix"), [("(", ")"), ("not ", "")])
def test_nesting_limit_marks_the_first_excess_operator(prefix, suffix):
    assert DisplayQuery(prefix * 32 + "x" + suffix * 32).matches({"x": 0})
    with pytest.raises(QueryError) as raised:
        DisplayQuery(prefix * 100 + "x" + suffix * 100)
    error = raised.value
    assert error.start == 32 * len(prefix)
    assert error.end == error.start + len(prefix.strip())


def test_large_input_marks_the_first_excess_character():
    with pytest.raises(QueryError) as raised:
        DisplayQuery("x" * 100_000)
    assert (raised.value.start, raised.value.end) == (4096, 4097)


def test_flat_chains_do_not_consume_nesting_depth():
    query = DisplayQuery(" or ".join(["missing"] * 300 + ["x"]))
    assert query.matches({"x": 0})
