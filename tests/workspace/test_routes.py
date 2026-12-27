import json
import tempfile
from functools import wraps
from pathlib import Path

import pytest
from flask import Flask, abort, request

from src.ui.web.workspace.kit import bindings, registry, routes
from tests.workspace.test_registry import ACCESS, command

HOME = "/work/devices/inventory"


def signed_in(view):
    @wraps(view)
    def checked(*args, **kwargs):
        if request.headers.get("X-Fixture") != "member":
            abort(401)
        return view(*args, **kwargs)

    return checked


def client(enabled=True, *, root=routes.ROOT):
    app = Flask(__name__)
    app.testing = True

    @app.get("/remote")
    @signed_in
    def remote():
        abort(403)

    @app.get("/")
    @app.get("/reform")
    @app.get("/devices")
    @app.get("/flash")
    @app.get("/nodes")
    @app.get("/targets")
    @app.get("/terminal/<port>")
    @app.get("/device/<port>")
    @signed_in
    def old(port=None):
        return "old"

    def authorize(slug, refs):
        if slug == "remote" and request.headers.get("X-Restricted"):
            return False
        return all(key == "pane" or value in {"D", "R", "F", "Q"} for key, value in refs.items())

    routes.mount(
        app, requires_auth=signed_in, enabled=lambda: enabled, root=root,
        resolve_port={"demo": "D"}.get, authorize=authorize,
        render=lambda route, catalog: {"route": route, "version": catalog["version"]},
    )
    return app.test_client()


MEMBER = {"X-Fixture": "member"}


def test_every_kit_module_has_an_explicit_metadata_policy():
    assert routes.KIT_METADATA.keys() == set(routes.MANIFEST["kit"])


def test_auth_covers_pages_discovery_and_assets():
    browser = client()
    for path in (HOME, "/api/work/routes", "/work/assets/kit/routes.js",
                 "/", "/reform", "/devices", "/terminal/demo", "/device/demo", "/remote"):
        assert browser.get(path).status_code == 401
    response = browser.get("/api/work/routes", headers=MEMBER)
    assert response.cache_control.no_store
    assert response.json["version"] == 1
    assert response.json["component"]["mount"] == ["root", "context"]
    for suffix in ("js", "css"):
        with browser.get(f"/work/assets/kit/routes.{suffix}", headers=MEMBER) as asset:
            assert asset.status_code == 200
    for name in ("kit/routes.py", "kit/routes.json", "../app.py", "kit/unlisted.js"):
        assert browser.get("/work/assets/" + name, headers=MEMBER).status_code == 404


def test_switch_leaves_old_views_in_place_and_remote_enforces_its_own_access():
    old = client(False)
    active = client()
    for path in ("/", "/reform", "/devices", "/device/demo"):
        assert old.get(path, headers=MEMBER).data == b"old"
    for path in ("/", "/reform"):
        assert active.get(path, headers=MEMBER).json["route"]["slug"] == "inventory"
    assert active.get("/reform?workspace=legacy", headers=MEMBER).data == b"old"
    assert active.get("/reform?workspace=legacy").status_code == 401
    assert active.get("/remote", headers=MEMBER).status_code == 403
    assert active.get("/device/demo", headers={**MEMBER, "X-Restricted": "1"}).status_code == 404


@pytest.mark.parametrize(("path", "target"), [
    ("/devices", HOME), ("/flash", "/work/devices/firmware"), ("/nodes", "/work/devices/nodes"),
    ("/targets", "/work/scan/targets"), ("/terminal/demo", HOME + "?device=D&pane=terminal"),
    ("/device/demo", "/work/devices/remote?device=D"),
])
def test_old_address_resolves_once(path, target):
    browser = client()
    response = browser.get(path, headers=MEMBER)
    assert response.location == target
    assert browser.get(target, headers=MEMBER).json["route"]["href"] == target


def test_scope_and_selection_are_checked_before_render():
    browser = client()
    url = HOME + "?device=D&run=R&file=F&filter=Q&pane=health"
    assert browser.get(url, headers=MEMBER).json["route"]["href"] == url
    for path in ("/work/scan/inventory", "/work/devices/unknown", "/device/private",
                 "/terminal/demo?device=D", HOME + "?file=..%2Fprivate", HOME + "?run=private",
                 HOME + "?filter=Q&filter=Q", HOME + "?pane=inputs", HOME + "?command=go",
                 "/?device=private", "/flash?file=F%5Cprivate"):
        response = browser.get(path, headers=MEMBER)
        assert response.status_code == 404
        assert b"private" not in response.data


def write_module(root, name, data):
    base = root / name
    base.parent.mkdir(parents=True, exist_ok=True)
    base.with_suffix(".json").write_text(json.dumps(data), encoding="utf-8")
    base.with_suffix(".js").write_text("", encoding="utf-8")


def module(root, name, **fields):
    write_module(root, name, {"version": 1, "slug": name.split("/")[-1], **fields})


def inventory_fixture(panels, scripts):
    """Serve an offline browser fixture through the same catalog and registry as a page."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        base = "pages/devices/inventory"
        inventory = registry.read_manifest(routes.ROOT / (base + ".json"))
        write_module(root, base, inventory)
        for panel in panels:
            name = panel["name"]
            write_module(root, f"{base}/{name}", panel)
            (root / base / (name + ".js")).write_text(scripts[name], encoding="utf-8")
        browser = client(root=root)
        catalog = browser.get("/api/work/routes", headers=MEMBER).json
        assets = {}
        for script in catalog["modules"][0]["extensions"]:
            url = "/work/assets/" + script
            with browser.get(url, headers=MEMBER) as response:
                assets[url] = response.get_data(as_text=True)
        handlers = {item["handler"] for item in inventory["commands"]}
        commands = registry.Registry(
            registry.load_manifests({base + ".json"}, root=root),
            pages={"inventory"}, handlers=handlers | {"inventory.names"},
            roles={"operator", "viewer"}, contexts={"document"}, capabilities=set(),
        )
        return catalog, assets, commands.snapshot(ACCESS)


def test_mount_discovers_kit_data_and_versioned_pages_together(tmp_path):
    write_module(tmp_path, "kit/tokens", {"themes": {"dark": {}, "light": {}}})
    write_module(tmp_path, "kit/frame", {"version": 1, "commands": [{"id": "show"}]})
    write_module(tmp_path, "kit/registry", {"version": 1, "commands": [{"id": "help"}]})
    write_module(tmp_path, "kit/query", {"version": 1, "id": "query", "commands": []})
    module(tmp_path, "kit/grid")
    module(tmp_path, "pages/devices/inventory")
    browser = client(root=tmp_path)
    assert browser.get(HOME, headers=MEMBER).status_code == 200
    catalog = browser.get("/api/work/routes", headers=MEMBER).json
    assert [item["slug"] for item in catalog["modules"]] == [
        "tokens", "frame", "registry", "query", "grid", "inventory",
    ]
    assert browser.get("/work/assets/kit/tokens.js").status_code == 401
    with browser.get("/work/assets/kit/tokens.js", headers=MEMBER) as response:
        assert response.status_code == 200


@pytest.mark.parametrize(("name", "data"), [
    ("kit/frame", {"version": 2, "commands": []}),
    ("kit/registry", {"version": 1, "slug": "other", "commands": []}),
    ("kit/query", {"version": 1, "id": "other", "commands": []}),
    ("kit/frame", {"version": 1, "commands": [], "extensions": ["extra"]}),
    ("kit/grid", {"version": 1, "commands": []}),
    ("kit/tokens", {"themes": {"light": {}}}),
    ("kit/tokens", {"themes": {"dark": {}, "light": {}}, "extensions": ["extra"]}),
    ("kit/tokens", {"themes": {"dark": {}, "light": {}}, "commands": []}),
    ("pages/devices/inventory", {"version": 1, "commands": []}),
])
def test_kit_data_cannot_override_manifest_rules(tmp_path, name, data):
    write_module(tmp_path, name, data)
    with pytest.raises(ValueError, match="Invalid workspace manifest"):
        routes.discover(tmp_path)


def test_kit_command_ids_cannot_be_repeated_by_a_page(tmp_path):
    write_module(tmp_path, "kit/frame", {"version": 1, "commands": [{"id": "show"}]})
    module(tmp_path, "pages/devices/inventory", commands=[{"id": "show"}])
    with pytest.raises(ValueError, match="duplicate command"):
        routes.discover(tmp_path)


def test_discovery_groups_panes_and_orders_only_declared_local_extensions(tmp_path):
    module(tmp_path, "pages/devices/inventory", extensions=["zulu", "alpha"])
    module(tmp_path, "pages/devices/health")
    module(tmp_path, "kit/frame")
    module(tmp_path, "kit/unlisted")
    folder = tmp_path / "pages/devices/inventory"
    folder.mkdir()
    for name in ("zulu", "alpha", "unlisted"):
        (folder / (name + ".js")).write_text("", encoding="utf-8")
    modules = routes.discover(tmp_path)
    assert [item["slug"] for item in modules] == ["frame", "inventory", "health"]
    assert modules[2]["page"] == "inventory"
    assert modules[1]["extensions"] == [
        "pages/devices/inventory/alpha.js", "pages/devices/inventory/zulu.js",
    ]


@pytest.mark.parametrize("invalid", [
    {"version": 2}, {"slug": "other"}, {"extensions": ["../outside"]},
    {"extensions": ["https://outside"]}, {"extensions": ["missing"]},
    {"extensions": ["same", "same"]}, {"commands": [{"id": "shared"}]},
])
def test_discovery_rejects_invalid_manifest_or_duplicate_command(tmp_path, invalid):
    module(tmp_path, "pages/devices/inventory", commands=[{"id": "shared"}])
    module(tmp_path, "pages/devices/health", **invalid)
    with pytest.raises(ValueError):
        routes.discover(tmp_path)


HEALTH = "pages/devices/health"
PANEL = {"version": 1, "extends": "health", "name": "summary", "title": "Summary"}


def test_extension_catalog_serves_only_declared_scripts_and_keeps_commands_private(tmp_path):
    module(tmp_path, HEALTH, extensions=["prior"])
    item = command(page="inventory")
    write_module(tmp_path, HEALTH + "/summary", {**PANEL, "commands": [item]})
    write_module(tmp_path, HEALTH + "/age", {**PANEL, "name": "age", "title": "Age"})
    folder = tmp_path / HEALTH
    (folder / "prior.js").write_text("page owned")
    (folder / "other.js").write_text("unlisted")
    (folder / "summary.js").write_bytes(b"\xff")
    browser = client(root=tmp_path)
    catalog = browser.get("/api/work/routes", headers=MEMBER).json
    [health] = catalog["modules"]
    assert health["extensions"] == [f"{HEALTH}/{n}.js" for n in ("age", "prior", "summary")]
    assert health["panels"] == [
        {"name": "age", "title": "Age"}, {"name": "summary", "title": "Summary"},
    ]
    assert item["id"] not in json.dumps(catalog)
    prefix = "/work/assets/" + HEALTH + "/"
    assert browser.get(prefix + "summary.js").status_code == 401
    with browser.get(prefix + "summary.js", headers=MEMBER) as response:
        assert response.data == b"\xff"
    for name in ("other.js", "summary.json"):
        assert browser.get(prefix + name, headers=MEMBER).status_code == 404


def test_approved_page_and_extension_share_registry_and_access_checks(tmp_path):
    page = command(page="inventory", id="file.view", menuPath=["File", "View"], shortcut=None)
    item = command(page="inventory")
    module(tmp_path, HEALTH, commands=[page])
    write_module(tmp_path, HEALTH + "/summary", {**PANEL, "commands": [item]})
    bundles = registry.load_manifests({HEALTH + ".json"}, root=tmp_path)
    allowed = dict(pages={"inventory"}, roles={"operator"}, contexts={"document"},
                   capabilities={"selected", "saved"})
    with pytest.raises(ValueError, match="handler"):
        registry.Registry(bundles, handlers=set(), **allowed)
    commands = registry.Registry(bundles, handlers={"report.share"}, **allowed)
    assert commands.snapshot(ACCESS)["commands"] == [item, page]
    assert commands.snapshot(registry.Access("viewer", "browser", {}))["commands"] == []
    assert commands.snapshot(registry.Access("operator", "browser", {}))["disabled"] == {
        "file.share": "Select a report.", "file.view": "Select a report.",
    }


@pytest.mark.parametrize("changes", [
    {"version": True}, {"version": 2}, {"extends": "inventory"}, {"name": "other"},
    {"title": ""}, {"title": "  "}, {"title": "Line\nbreak"}, {"extra": True},
    {"commands": {}}, {"commands": [{"id": "bad"}]}, {"commands": [command()]},
    {"commands": [{k: v for k, v in command(page="inventory").items() if k != "dangerClass"}]},
    {"commands": [command(page="inventory", dangerClass=[])]},
    {"commands": [command(page="inventory", confirmation="none")]},
])
def test_refuse_invalid_extension_manifest(tmp_path, changes):
    module(tmp_path, HEALTH)
    write_module(tmp_path, HEALTH + "/summary", {**PANEL, **changes})
    with pytest.raises(ValueError):
        routes.discover(tmp_path)


def test_refuse_invalid_extension_filename_and_duplicate_json_keys(tmp_path):
    module(tmp_path, HEALTH)
    write_module(tmp_path, HEALTH + "/summary", PANEL)
    path = tmp_path / HEALTH / "summary.json"
    path.write_text('{"version":2,' + json.dumps(PANEL)[1:])
    with pytest.raises(ValueError, match="duplicate manifest field"):
        routes.discover(tmp_path)
    write_module(tmp_path, HEALTH + "/summary", PANEL)
    write_module(tmp_path, HEALTH + "/bad_name", {**PANEL, "name": "bad_name"})
    with pytest.raises(ValueError, match="Invalid extension name"):
        routes.discover(tmp_path)


def test_refuse_missing_script_and_duplicate_declarations(tmp_path):
    module(tmp_path, HEALTH)
    folder = tmp_path / HEALTH
    folder.mkdir()
    (folder / "summary.json").write_text(json.dumps(PANEL))
    with pytest.raises(ValueError, match="summary.js"):
        routes.discover(tmp_path)
    write_module(tmp_path, HEALTH + "/summary", PANEL)
    module(tmp_path, HEALTH, extensions=["summary"])
    with pytest.raises(ValueError, match="Duplicate extension"):
        routes.discover(tmp_path)
    module(tmp_path, HEALTH)
    item = command(page="inventory")
    module(tmp_path, "pages/devices/inventory", commands=[item])
    write_module(tmp_path, HEALTH + "/summary", {**PANEL, "commands": [item]})
    with pytest.raises(ValueError, match="duplicate command"):
        routes.discover(tmp_path)


@pytest.mark.parametrize("link", ["health", "summary.js", "summary.json"])
def test_refuse_linked_extension_assets(tmp_path, monkeypatch, link):
    module(tmp_path, HEALTH)
    write_module(tmp_path, HEALTH + "/summary", PANEL)
    monkeypatch.setattr(Path, "is_symlink", lambda path: path.name == link)
    with pytest.raises(ValueError, match="Linked workspace asset"):
        routes.discover(tmp_path)


def test_every_page_script_has_a_declaration():
    # A declared panel names its own scripts, so they have no JSON file beside them.
    panels = bindings.catalogue(routes.ROOT).declared
    declared = {path for module in routes.described(routes.ROOT, routes.discover(), panels)
                for path in module["extensions"]}
    pages = routes.ROOT / "pages"
    for stage in pages.iterdir():
        assert not stage.is_symlink() and not stage.is_junction()
        if not stage.is_dir():
            continue
        for folder in stage.iterdir():
            assert not folder.is_symlink() and not folder.is_junction()
            if folder.is_dir():
                for script in folder.glob("*.js"):
                    path = script.relative_to(routes.ROOT).as_posix()
                    assert path in declared, f"Add {path[:-3]}.json to declare {path}"
