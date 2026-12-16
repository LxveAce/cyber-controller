import json

import pytest

from src.core.toolkit.display_query import DisplayQuery
from src.core.toolkit.rule_book import ColourRule, Column, ColumnProfile, RuleBook, Style

FIELDS = {"size", "tag", "item.id", "complete"}
LARGE = ColourRule("Large", "size >= 100", "#ffaa00")
GROUP = ColourRule("Group", "item.id in {1, 4..6}", "#0088ff")
SUMMARY = ColumnProfile("Summary", (Column("IDs", "item.id"), Column("Large?", "size >= 100")))


def test_first_enabled_match_and_reordering_only_change_style():
    off = ColourRule("Hidden", "size", "#000000", enabled=False)
    book = RuleBook(FIELDS, [off, LARGE, GROUP], [SUMMARY])
    fields = {"size": 100, "item.id": [3, 6]}
    group = book.rules[2]
    assert book.match(fields) == Style("Large", "#ffaa00")
    assert book.columns("Summary", fields) == {"IDs": (3, 6), "Large?": True}

    book.reorder(["Hidden", "Group", "Large"])
    assert book.rules[1] is group
    assert book.match(fields) == Style("Group", "#0088ff")
    assert book.columns("Summary", fields) == {"IDs": (3, 6), "Large?": True}
    assert fields == {"size": 100, "item.id": [3, 6]}
    assert book.match({"size": 100}) == Style("Large", "#ffaa00")
    assert book.match({"size": 1}) is None


def test_unknown_field_disables_only_its_rule_even_in_a_short_circuited_branch():
    bad = ColourRule("Typo", "size or not item.missing", "#999999")
    book = RuleBook(FIELDS, [bad, LARGE])
    assert not book.rules[0].enabled
    assert "Unknown field" in book.rules[0].reason
    assert "item.missing" in book.rules[0].reason
    assert book.rules[1].enabled
    assert book.match({"size": 101}) == Style("Large", "#ffaa00")
    assert book.match({"item.missing": 1}) is None


def test_syntax_error_keeps_reason_and_does_not_hide_a_later_match():
    broken = ColourRule("Incomplete", "size >", "#112233")
    valid = ColourRule("Marked", r'tag == "unknown.name \"or\"" and !complete', "#445566")
    book = RuleBook(FIELDS, [broken, valid])
    assert "Expected" in book.rules[0].reason
    assert book.match({"tag": 'unknown.name "or"'}) == Style("Marked", "#445566")
    assert book.match({"tag": 'unknown.name "or"', "complete": False}) is None


def test_saved_profiles_keep_column_order_values_and_filter_semantics():
    expression = "item.id != 4 and complete == false"
    detail = ColumnProfile(
        "Detail",
        (
            Column("Matches?", expression),
            Column("Complete", "complete"),
            Column("Size", "size"),
            Column("Tag", "tag"),
        ),
    )
    restored = ColumnProfile.from_json(json.loads(json.dumps(detail.to_json(), sort_keys=True)))
    assert restored == detail
    book = RuleBook(FIELDS, [ColourRule("Selected", expression, "#abcdef")], [SUMMARY, restored])
    for ids in [(3, 4), (3, 5), (), (True,)]:
        fields = {"complete": False, "size": 0, "item.id": ids}
        expected = DisplayQuery(expression).matches(fields)
        cells = book.columns("Detail", fields)
        assert list(cells) == ["Matches?", "Complete", "Size", "Tag"]
        assert cells["Matches?"] is expected
        assert (book.match(fields) is not None) is expected
        assert cells["Complete"] is False
        assert cells["Size"] == 0
        assert cells["Tag"] is None
    assert book.columns("Summary", {"item.id": []}) == {"IDs": None, "Large?": False}
    assert book.columns("Summary", {}) == {"IDs": None, "Large?": False}


def test_stale_column_keeps_its_place_and_reason_without_disabling_the_profile():
    profile = ColumnProfile("Old", (Column("Old ID", "legacy.id"), Column("Tag", " tag ")))
    book = RuleBook(FIELDS, [GROUP], [profile])
    assert "legacy.id" in book.profiles["Old"][0].reason
    assert book.columns("Old", {"tag": ""}) == {"Old ID": None, "Tag": ""}
    assert book.match({"item.id": 1}) == Style("Group", "#0088ff")


def test_reordering_rejects_lost_repeated_or_unknown_names_without_changing_priority():
    book = RuleBook(FIELDS, [LARGE, GROUP])
    for order in (["Group"], ["Group", "Group"], ["Group", "Other"]):
        with pytest.raises(ValueError):
            book.reorder(order)
        assert book.match({"size": 110, "item.id": 4}).label == "Large"


def test_names_must_be_visible_and_unique():
    with pytest.raises(ValueError):
        RuleBook(FIELDS, [ColourRule("   ", "size", "#000000")])
    with pytest.raises(ValueError):
        RuleBook(FIELDS, [GROUP, GROUP])
    with pytest.raises(ValueError):
        RuleBook(FIELDS, profiles=[SUMMARY, SUMMARY])
    with pytest.raises(ValueError):
        ColumnProfile("Detail", (Column("ID", "item.id"), Column("ID", "size")))


@pytest.mark.parametrize(
    "columns", [None, "size", [None], [{}], [{"title": "Size", "expression": 0}]]
)
def test_invalid_saved_columns_are_rejected(columns):
    with pytest.raises(ValueError):
        ColumnProfile.from_json({"name": "Detail", "columns": columns})
