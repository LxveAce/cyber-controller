import json

import pytest

from tests.rows_loader import Rows


def _load(tmp_path):
    rows = Rows(tmp_path / "test_routes.py", routes="route method")
    return rows.additions("routes", {"home"}, "route")


def test_missing_folder_and_disjoint_files(tmp_path):
    assert _load(tmp_path) == {}
    folder = tmp_path / "rows/routes"
    folder.mkdir(parents=True)
    for name in ("first", "second"):
        row = {"table": "routes", "route": name, "method": "POST"}
        (folder / f"{name}.json").write_text(json.dumps([row]), encoding="utf-8")
    assert set(_load(tmp_path)) == {"first", "second"}


@pytest.mark.parametrize("bad", [
    "{", "{}", "[]", "[null]", '[{"table":"other"}]',
    '[{"table":"routes","route":"a","method":"GET","extra":1}]',
    '[{"table":"routes","route":"a","method":"GET","method":"POST"}]',
    '[{"table":"routes","route":"a","method":false}]',
])
def test_bad_rows_name_the_file(tmp_path, bad):
    folder = tmp_path / "rows/routes"
    folder.mkdir(parents=True)
    (folder / "broken.json").write_text(bad, encoding="utf-8")
    with pytest.raises(AssertionError, match=r"broken\.json"):
        _load(tmp_path)


@pytest.mark.parametrize("first", ["routes", "a.json", "b.json"])
def test_duplicates_identify_both_rows(tmp_path, first):
    folder = tmp_path / "rows/routes"
    folder.mkdir(parents=True)
    row = {"table": "routes", "route": "home" if first == "routes" else "new", "method": "GET"}
    if first == "a.json":
        (folder / first).write_text(json.dumps([row]), encoding="utf-8")
    (folder / "b.json").write_text(json.dumps([row, row] if first == "b.json" else [row]),
                                   encoding="utf-8")
    with pytest.raises(AssertionError) as error:
        _load(tmp_path)
    assert first in str(error.value) and "b.json" in str(error.value)


def test_missing_row_suggestion_round_trips_and_stale_row_fails(tmp_path):
    rows = Rows(tmp_path / "test_routes.py", routes="route method")
    hint = rows.hint("sample.py", "routes", route="example", method="GET")
    assert "tests/rows/routes/sample.json" in hint
    folder = tmp_path / "rows/routes"
    folder.mkdir(parents=True)
    (folder / "sample.json").write_text(hint.splitlines()[-1], encoding="utf-8")
    added = _load(tmp_path)
    assert added["example"]["method"] == "GET"
    with pytest.raises(AssertionError, match="obsolete.*example"):
        rows.check(set(), added, lambda key: "")
