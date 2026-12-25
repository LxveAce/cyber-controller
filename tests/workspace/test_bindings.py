import json
import shutil
import sys

import pytest

from src.ui.web.workspace import handlers
from src.ui.web.workspace.kit import bindings, routes
from src.ui.web.workspace.kit.registry import Access
from tests.workspace.test_registry import command
from tests.workspace.test_routes import module, write_module


@pytest.fixture
def installed(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "modules", sys.modules.copy())
    folder = tmp_path / "handlers"
    folder.mkdir()
    (folder / "__init__.py").write_text("")
    monkeypatch.setattr(handlers, "__path__", [str(folder)])
    module(tmp_path, "pages/devices/inventory")
    return tmp_path


def pair(root, name, *, slug="inventory", page="inventory", classes=None):
    base = "kit/startup" if slug == "startup" else f"pages/{routes.PAGES[page][0]}/{slug}"
    item = command(id=name, page=page, menuPath=["File", name], shortcut=None,
                   prerequisites=[], handler="common", requestSchema={},
                   dangerClass=classes or ["READ"], confirmation="required" if classes else "none")
    write_module(root, f"{base}/wire-{name}", {
        "version": 1, "name": "wire-" + name, "extends": slug, "title": name, "commands": [item],
    })
    path = root / "handlers" / f"wire_{name}.json"
    path.write_text(json.dumps({"version": 1, "bindings": [
        dict(scope=slug, id=name, handler="common", classes=item["dangerClass"]),
    ]}))
    path.with_suffix(".py").write_text(
        f'def bind(services):\n    return {{"{name}": lambda call: {{"value": "{name}"}}}}\n')
    return path


def test_browser_handler_cannot_claim_writes(installed):
    item = command(id="inventory.change", page="inventory", handler="browser",
                   prerequisites=[], shortcut=None, dangerClass=["WRITES"])
    module(installed, "pages/devices/inventory", commands=[item])
    with pytest.raises(ValueError, match="browser.*READ"):
        bindings.catalogue(installed)


def test_installed_commands_and_preview():
    prod = bindings.catalogue(routes.ROOT, required={"context.filter"})
    preview = bindings.catalogue(routes.ROOT, preview=True)
    access = Access("operator", "browser", {})
    commands = prod.registry.snapshot(access)["commands"]
    assert not any(r["capability"] == "fixture" for c in commands for r in c["prerequisites"])
    assert len(commands) < len(preview.registry.snapshot(access)["commands"])
    assert "context.filter" in prod.bind(None)
    with pytest.raises(ValueError, match="required"):
        bindings.catalogue(routes.ROOT, required={"unwired"})


def test_installed_pairs_share_a_handler_name_without_sharing_an_id(installed):
    pair(installed, "first")
    pair(installed, "second", page="inventory", slug="health")
    pair(installed, "third", page="access", slug="startup")
    pair(installed, "fourth", page="map", slug="trails")
    pair(installed, "fifth", page="drive", slug="drive-inputs")
    book = bindings.catalogue(installed)
    assert [fn(None)["value"] for fn in book.bind(None).values()] == [
        "fifth", "first", "fourth", "second", "third",
    ]


@pytest.mark.parametrize("change", [
    {"scope": "other"}, {"scope": "health"}, {"id": "stop-all"}, {"extra": 1},
    {"classes": ["TX"]}, {"classes": ["READ", "READ"]}, {"handler": "other"},
])
def test_bad_declaration_precedes_all_imports(installed, change):
    first = pair(installed, "early")
    first.with_suffix(".py").write_text("raise RuntimeError()")
    path = pair(installed, "later")
    data = json.loads(path.read_text())
    data["bindings"][0].update(change)
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="wire_later.json"):
        bindings.catalogue(installed)


@pytest.mark.parametrize("source", [
    "raise RuntimeError()", "def bind(s): return {}", "def bind(s): return {'broken': 1}",
    "def bind(s): return {'broken': print, 'extra': print}",
])
def test_failed_module(installed, source):
    path = pair(installed, "broken")
    path.with_suffix(".py").write_text(source)
    with pytest.raises(ValueError, match="wire_broken.py"):
        bindings.catalogue(installed).bind(None)


@pytest.mark.parametrize("name", ["Wire.py", "wire.two.py", "orphan.py", "orphan.json", "class.py"])
def test_bad_package_children(installed, name):
    (installed / "handlers" / name).write_text("")
    with pytest.raises(ValueError, match=name.split(".")[0]):
        bindings.catalogue(installed)


def test_duplicate_declaration_and_duplicate_key(installed):
    path = pair(installed, "only")
    shutil.copyfile(path, path.with_name("other.json"))
    path.with_name("other.py").write_text("")
    with pytest.raises(ValueError, match="duplicate"):
        bindings.catalogue(installed)
    path.write_text('{"version":1,"version":1}')
    with pytest.raises(ValueError, match="duplicate manifest"):
        bindings.catalogue(installed)


def test_fixture_and_production_own_a_menu_at_different_times(installed):
    pair(installed, "fresh", classes=["SHARES"])
    base = installed / "pages/devices/inventory"
    path = base / "wire-fresh.json"
    data = json.loads(path.read_text())
    data["replaces"] = {"fresh": "old"}
    path.write_text(json.dumps(data))
    item = data["commands"][0]
    fixture = dict(item, id="old", prerequisites=[
        {"capability": "fixture", "equals": True, "reason": "Preview only."},
    ])
    module(installed, "pages/devices/inventory", commands=[fixture])
    access = Access("operator", "browser", {"fixture": True})
    for preview, key in [(True, "old"), (False, "fresh")]:
        book = bindings.catalogue(installed, preview=preview)
        assert [c["id"] for c in book.registry.snapshot(access)["commands"]] == [key]
    item.update(dangerClass=["READ"], confirmation="none")
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="weaker"):
        bindings.catalogue(installed)


def test_orphan_script_and_reserved_stem(installed):
    with pytest.raises(ValueError, match="Reserved"):
        routes._local(installed, "handlers/con.py")
    path = installed / "pages/devices/inventory"
    path.mkdir()
    (path / "wire-alone.js").write_text("")
    with pytest.raises(ValueError, match="wire-alone.js"):
        bindings.catalogue(installed)
