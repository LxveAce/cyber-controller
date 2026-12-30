"""What the loader is told about declared panels, and what stops the start."""

from dataclasses import replace

import pytest

from src.ui.web.workspace.handlers import specimen
from src.ui.web.workspace.kit import bindings, commands, routes
from tests.workspace import bench

FOLDER = "pages/operate/broadcast"


def page(**extra):
    return {"slug": "broadcast", "page": "broadcast", "script": "pages/operate/broadcast.js",
            "extensions": [f"{FOLDER}/wire-receipts.js"], "style": None,
            "panels": [{"name": "wire-receipts", "title": "Receipts"}], **extra}


def tree(tmp_path, *names):
    folder = tmp_path / FOLDER
    folder.mkdir(parents=True)
    for name in names:
        (folder / name).write_text("", encoding="utf-8")
    return tmp_path


def served():
    return {"specimen": bench._open_specimen(specimen)}


def test_a_served_panel_is_listed_with_its_files(tmp_path):
    root = tree(tmp_path, "specimen.panel.js", "gauge.view.js")
    (module,) = routes.described(root, [page()], served())
    assert module["panels"][-1] == {"name": "specimen", "title": "Specimen", "described": True}
    assert module["extensions"][-2:] == [f"{FOLDER}/specimen.panel.js", f"{FOLDER}/gauge.view.js"]
    assert routes._local(root, f"{FOLDER}/specimen.panel.js").is_file()


def test_converted_extension_supplies_views_without_a_second_heading(tmp_path):
    root = tree(tmp_path, "specimen.js")
    manifest = root / FOLDER / "specimen.json"
    manifest.write_text('{"version":1,"extends":"broadcast","name":"specimen","layout":true}')
    module = {FOLDER + ".json"}
    (root / (FOLDER + ".json")).write_text('{"version":1,"slug":"broadcast","page":"broadcast"}')
    (root / (FOLDER + ".js")).write_text("")
    with pytest.raises(ValueError, match="Invalid extension manifest"):
        list(routes.module_bundles(root, module))
    (root / FOLDER / "specimen.panel.js").write_text("")
    (page_data, _), = routes.module_bundles(root, module)
    (result,) = routes.described(root, [page_data], served())
    assert result["extensions"] == [f"{FOLDER}/specimen.js", f"{FOLDER}/specimen.panel.js"]
    assert [panel["name"] for panel in result["panels"]] == ["specimen"]


def test_a_panel_without_files_adds_none(tmp_path):
    (module,) = routes.described(tree(tmp_path), [page()], served())
    assert module["extensions"] == [f"{FOLDER}/wire-receipts.js"]
    assert [panel["name"] for panel in module["panels"]] == ["wire-receipts", "specimen"]


def test_a_panel_with_no_served_command_is_not_listed(tmp_path):
    root = tree(tmp_path, "specimen.panel.js")
    (module,) = routes.described(root, [page()], {"specimen": commands.collect(specimen)})
    assert module == page()


def test_a_script_no_declared_panel_names_stops_the_start(tmp_path):
    for name in ("stray.panel.js", "stray.view.js"):
        root = tree(tmp_path / name)
        (root / FOLDER / name).write_text("", encoding="utf-8")
        with pytest.raises(ValueError, match=name):
            routes.described(root, [page()], served())


def test_a_described_panel_with_an_extension_name_stops_the_start(tmp_path):
    module = page(panels=[{"name": "specimen", "title": "Old"}])
    with pytest.raises(ValueError, match="extension's name"):
        routes.described(tree(tmp_path), [module], served())


def test_the_app_lists_the_specimen_only_where_its_commands_are_served():
    for lifted in (True, False):
        with bench.workspace_app(specimen=lifted) as app:
            client, _ = bench.sign_in(app)
            modules = client.get("/api/work/routes").json["modules"]
        (broadcast,) = [module for module in modules if module["slug"] == "broadcast"]
        names = [panel["name"] for panel in broadcast["panels"]]
        assert ("specimen" in names) is lifted
        kit = [module["slug"] for module in modules if module["page"] is None]
        assert kit.index("panel") == kit.index("tickets") + 1


def test_a_panel_its_page_draws_is_not_listed(tmp_path):
    found = served()
    for command in found["specimen"]:
        command.panel.drawn = "page"
    try:
        (module,) = routes.described(tree(tmp_path), [page()], found)
    finally:
        for command in found["specimen"]:
            command.panel.drawn = "kit"
    assert module == page()


# Each script asks once for the described list again after it changed what the list shows. It draws no
# control for it.
REREADS = [("pages/operate/macros.js", "macros.list"),
           ("pages/operate/macros/wire-macros.js", "macros.runs")]


def test_no_command_has_a_described_panel_and_a_form_in_its_page_s_own_script():
    book = bindings.catalogue(routes.ROOT)
    twice = []
    for module in routes.described(routes.ROOT, book.modules, book.declared):
        drawn = {panel["name"] for panel in module.get("panels", []) if panel.get("described")}
        ids = {id for found in book.declared.values() for command in found for id in command.ids
               if command.panel.page == module["slug"] and command.panel.name in drawn}
        scripts = [path for path in [module["script"], *module["extensions"]]
                   if path and not path.endswith((".panel.js", ".view.js"))]
        for path in scripts:
            text = (routes.ROOT / path).read_text(encoding="utf-8")
            twice += [(path, id) for id in sorted(ids)
                      for _ in range(text.count(f'"{id}"') + text.count(f"'{id}'"))]
    assert sorted(twice) == REREADS


def test_place_before_existing_or_declared_panel(tmp_path):
    root = tree(tmp_path)

    def order(**anchors):
        found = [replace(served()["specimen"][0],
                 panel=commands.Panel("broadcast", name, name, above=anchor))
                 for name, anchor in anchors.items()]
        (module,) = routes.described(root, [page()], {"example": found})
        return [panel["name"] for panel in module["panels"]]

    assert order(a="b", b="wire-receipts", c="b", d=None) == ["a", "c", "b", "wire-receipts", "d"]
    with pytest.raises(ValueError, match="broadcast.*first.*missing"):
        order(first="missing")
    with pytest.raises(ValueError, match="broadcast.*(first.*last|last.*first)"):
        order(first="last", last="first")
