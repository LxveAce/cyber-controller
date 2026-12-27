"""A declared command's registry item equals the row it replaces, field for field."""

import json
from pathlib import Path

from src.ui.web.workspace.kit import bindings, commands, routes
from src.ui.web.workspace.kit.registry import Access, Registry

HERE = Path(__file__).parent
RECORD = json.loads((HERE / "declared_items.json").read_text("utf-8"))
DIFFERENCES = {(row["id"], row["field"]) for row in
               json.loads((HERE / "declared_differences.json").read_text("utf-8"))}
BASE = {item["id"]: item for item in RECORD["commands"]}


def derived():
    book = bindings.catalogue(routes.ROOT)
    return book, {key: commands.item_of(declared, key)
                  for found in book.declared.values() for declared in found
                  for key in declared.ids}


def test_each_derived_item_equals_the_recorded_row_but_for_the_listed_differences():
    _, items = derived()
    assert "calculator.calculate" in items
    compared = items.keys() & BASE.keys()
    assert compared, "no derived command replaces a recorded one"
    for key in compared:
        for field, value in items[key].items():
            if (key, field) in DIFFERENCES:
                assert value != BASE[key][field], f"{key}.{field} no longer differs"
            else:
                assert value == BASE[key][field], f"{key}.{field}"
    assert {key for key, _ in DIFFERENCES} <= compared


def test_the_production_command_list_is_the_recorded_one_in_order():
    book, _ = derived()

    def applied(item):
        return {field: (book.registry._commands[item["id"]][field]
                        if (item["id"], field) in DIFFERENCES else value)
                for field, value in item.items()}

    names = {key: set(value) for key, value in book.names.items()}
    names["handlers"] |= {item["handler"] for item in RECORD["commands"]}
    recorded = Registry([{"version": RECORD["version"], "commands": [applied(i) for i in RECORD["commands"]]}],
                        **names)
    for access in (Access("operator", "browser", {}), Access("viewer", "browser", {}),
                   Access("operator", "qtwebengine", {})):
        tip = book.registry.snapshot(access)
        assert tip["version"] == RECORD["version"] == 2
        assert tip["commands"] == recorded.snapshot(access)["commands"]
    assert list(book.registry._commands) == [item["id"] for item in RECORD["commands"]]
