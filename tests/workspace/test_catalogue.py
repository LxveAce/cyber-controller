import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest
from flask import Flask

from src.ui.web.workspace.kit import bindings, dispatch, routes
from src.ui.web.workspace.kit.registry import Access
from tests.workspace.test_bindings import DECLARED_SOURCE, pair
from tests.workspace.test_dispatch import factory
from tests.workspace.test_registry import command
from tests.workspace.test_routes import module

PAGE = "pages/devices/inventory"
ACCESS = Access("operator", "browser", {})


@pytest.fixture
def package(tmp_path, monkeypatch):
    folder = tmp_path / "handlers"
    folder.mkdir()
    (folder / "__init__.py").write_text("")
    package = ModuleType("sample_handlers")
    package.__path__ = [str(folder)]
    package.DECLARED = ()
    monkeypatch.setattr(bindings, "PACKAGE", package.__name__)
    monkeypatch.setattr(sys, "modules", {**sys.modules, package.__name__: package})
    module(tmp_path, PAGE)
    return package


def refuse(root, sentence, **kwargs):
    for _ in range(2):
        with pytest.raises(ValueError) as error:
            bindings.catalogue(root, **kwargs)
        assert str(error.value) == sentence


def item(**fields):
    return command(**{"page": "inventory", "prerequisites": [], "shortcut": None, **fields})


@pytest.mark.parametrize(("fields", "error"), [
    (dict(roles=["guest"]), "unknown role"),
    (dict(context=["other"]), "unknown context"),
    (dict(prerequisites=[dict(capability="other", equals=True, reason="Needed")]),
     "unknown capability"),
    (dict(page="other"), "command belongs to another page"),
    (dict(id="palette"), "reserved command"),
    (dict(handler="browser"), "browser handler requires READ"),
    (dict(id="!"), "id"),
    (dict(handler="!"), "handler"),
    (dict(outputs=[dict(type="?", redact=[])]), "outputs"),
    (dict(prerequisites=[dict(capability="local", equals=True, reason="Needed")] * 2),
     "capability"),
])
def test_command_failure(tmp_path, package, fields, error):
    module(tmp_path, PAGE, commands=[item(**fields)])
    refuse(tmp_path, "inventory.json: " + error)


@pytest.mark.parametrize("first", [True, False])
def test_either_order_of_a_menu_and_its_submenu(tmp_path, package, first):
    rows = [item(menuPath=["File", "Share  now"]),
            item(id="other", menuPath=["File", "SHARE now", "Copy"])]
    module(tmp_path, PAGE, commands=rows if first else rows[::-1])
    refuse(tmp_path, "duplicate menuPath")


@pytest.mark.parametrize(("fields", "error"), [
    (dict(extra=True), "unexpected page fields"),
    (dict(commands={}), "Invalid command list"),
    (dict(extensions=["../other"]), "Invalid extension list"),
])
def test_page_failure(tmp_path, package, fields, error):
    module(tmp_path, PAGE, **fields)
    owner = PAGE if "extensions" in fields else "inventory.json"
    refuse(tmp_path, f"{owner}: {error}")


@pytest.mark.parametrize(("aliases", "error"), [
    ([], f"{PAGE}: Invalid replacements: wire-demo.json"),
    ({"other": "old"}, f"{PAGE}: Unknown replacement command: wire-demo.json"),
    ({"demo": "old"}, "demo: invalid fixture replacement"),
])
def test_bad_replacement(tmp_path, package, aliases, error):
    pair(tmp_path, "demo")
    path = tmp_path / PAGE / "wire-demo.json"
    data = json.loads(path.read_text())
    path.write_text(json.dumps(dict(data, replaces=aliases)))
    refuse(tmp_path, error)


@pytest.mark.parametrize(("invalid", "sentence"), [
    ({"scope": "other"}, "unknown, reserved or duplicate binding"),
    ({"handler": "other"}, "handler or class mismatch"),
    ({"freeText": ["other"]}, "invalid freeText for demo"),
])
def test_binding_rechecked_after_a_success(tmp_path, package, invalid, sentence):
    path = pair(tmp_path, "demo")
    bindings.catalogue(tmp_path)
    data = json.loads(path.read_text())
    data["bindings"][0].update(invalid)
    path.write_text(json.dumps(data))
    refuse(tmp_path, f"wire_demo.json: {sentence}")


def test_first_error_still_precedes_later_bad_input(tmp_path, package):
    path = pair(tmp_path, "demo")
    bindings.catalogue(tmp_path)
    path.write_text("{}")
    module(tmp_path, PAGE, commands=[item(roles=["guest"])])
    refuse(tmp_path, "inventory.json: unknown role")


def test_reuse_still_checks_handler_origins_and_new_scripts(tmp_path, package):
    pair(tmp_path, "demo")
    bindings.catalogue(tmp_path)
    with patch.object(bindings, "find_spec", return_value=None):
        refuse(tmp_path, "wire_demo.py: missing installed module")
    (tmp_path / PAGE / "wire-orphan.js").write_text("")
    refuse(tmp_path, f"{PAGE}: Orphan extension script: wire-orphan.js")


@pytest.mark.parametrize(("source", "error"), [
    ("", "declares no command"),
    ("raise RuntimeError('broken')", "cannot be imported: broken"),
    (DECLARED_SOURCE.replace('"inventory"', '"absent"'),
     "counts.read: the page has no module to hold it"),
    (DECLARED_SOURCE, "counts.read: duplicate id"),
])
def test_declared_failure(tmp_path, package, source, error):
    module(tmp_path, PAGE, commands=[item(id="counts.read")])
    package.DECLARED = ("counts",)
    (tmp_path / "handlers/counts.py").write_text(source)
    refuse(tmp_path, "counts.py: " + error)


def test_declared_and_bound_twice(tmp_path, package):
    package.DECLARED = ("counts",)
    (tmp_path / "handlers/counts.py").write_text(DECLARED_SOURCE)
    (tmp_path / "handlers/extra.py").write_text("")
    (tmp_path / "handlers/extra.json").write_text(json.dumps({
        "version": 1, "bindings": [dict(scope="inventory", id="counts.read",
                                        handler="counts.read", classes=["READ"])]}))
    refuse(tmp_path, "Declared and also bound by a manifest: ['counts.read']")


def test_invalid_handler_directory_entries(tmp_path, package):
    folder = tmp_path / "handlers"
    (folder / "__pycache__").write_text("")
    refuse(tmp_path, "Invalid handler cache directory")


def test_handler_must_be_regular(tmp_path, package):
    (tmp_path / "handlers/extra.py").mkdir()
    refuse(tmp_path, "extra.py: expected regular handler file")


def test_missing_init(tmp_path, package):
    root = tmp_path / "other"
    (root / "handlers").mkdir(parents=True)
    refuse(root, "Missing handlers/__init__.py")


def test_failed_check_cannot_replace_or_impersonate_a_good_one(tmp_path, package):
    path = pair(tmp_path, "example")
    original = path.read_text()
    with patch.object(bindings, "Registry", wraps=bindings.Registry) as build:
        good = bindings.catalogue(tmp_path)
        calls = build.call_count
        bindings.catalogue(tmp_path)
        reused = calls and build.call_count == calls
        path.write_text("{}")
        refuse(tmp_path, "wire_example.json: invalid declaration")
        data = json.loads(original)
        data["bindings"][0]["freeText"] = ["missing"]
        path.write_text(json.dumps(data))
        refuse(tmp_path, "wire_example.json: invalid freeText for example")
        path.write_text(original)
        assert bindings.catalogue(tmp_path).bound == good.bound
        refuse(tmp_path, "Missing required bindings: ['other']", required=["other"])
        assert reused


def test_declared_names_path_and_module_are_inputs(tmp_path, package):
    package.DECLARED = ("counts",)
    source = tmp_path / "handlers/counts.py"
    source.write_text(DECLARED_SOURCE)
    with patch.object(bindings, "Registry", wraps=bindings.Registry) as build:
        first = bindings.catalogue(tmp_path)
        calls = build.call_count
        bindings.catalogue(tmp_path)
        reused = build.call_count == calls
        package.__path__ = [str(tmp_path)]
        bindings.catalogue(tmp_path)
        assert build.call_count > calls
        package.DECLARED = ("counts", "counts")
        refuse(tmp_path, "handlers/__init__.py: DECLARED is a tuple of distinct module names")
        package.DECLARED = ()
        refuse(tmp_path, "counts: missing handler peer")
        package.DECLARED = ("counts",)
        other = ModuleType("sample_handlers.counts")
        other.__file__ = str(source)
        sys.modules[other.__name__] = other
        refuse(tmp_path, "counts.py: declares no command")
        other.__file__ = __file__
        refuse(tmp_path, "counts.py: missing installed module")
        assert first.declared["counts"][0].label == "Read counts"
        assert reused


def test_a_replacement_module_with_the_same_commands_is_rechecked(tmp_path, package):
    package.DECLARED = ("counts",)
    source = tmp_path / "handlers/counts.py"
    source.write_text(DECLARED_SOURCE)
    with patch.object(bindings, "Registry", wraps=bindings.Registry) as build:
        original = bindings.catalogue(tmp_path)
        calls = build.call_count
        bindings.catalogue(tmp_path)
        reused = build.call_count == calls
        name = "sample_handlers.counts"
        replacement = ModuleType(name)
        vars(replacement).update(vars(sys.modules[name]))
        sys.modules[name] = replacement
        assert bindings.catalogue(tmp_path).bound == original.bound
        assert build.call_count > calls
        assert reused


def test_apps_recheck_changed_bytes_and_bind_their_own_services(tmp_path, package, monkeypatch):
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    path = pair(tmp_path, "example")
    path.with_suffix(".py").write_text(
        'def bind(services): return {"example": lambda call: services.field}')
    manifest = tmp_path / PAGE / "wire-example.json"
    original = manifest.read_text()
    stamp = manifest.stat()
    mount = routes.mount
    books = []

    def install(app, *, services, **options):
        mount(app, root=tmp_path, services=replace(services, required=()), **options)

    bind = bindings.Catalogue.bind

    def record(book, services):
        bound = bind(book, replace(services, outcomes=None))
        books.append((book, bound["example"], services.field))
        return bind(book, services)

    monkeypatch.setattr(routes, "mount", install)
    monkeypatch.setattr(bindings.Catalogue, "bind", record)
    with patch.object(bindings, "Registry", wraps=bindings.Registry) as build, factory():
        calls = build.call_count
        with factory():
            reused = build.call_count == calls
            assert books[0][2] is not books[1][2]
            for _, handler, field in books:
                assert handler(None) is field
        manifest.write_text(original.replace("Share report", "Other report"))
        os.utime(manifest, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with factory():
            assert build.call_count > calls
            assert [book.registry.snapshot(ACCESS)["commands"][0]["label"]
                    for book, _, _ in books] == ["Share report", "Share report", "Other report"]
        assert reused


def test_simultaneous_first_builds_get_whole_independent_books(tmp_path, package):
    pair(tmp_path, "sample")
    start = Barrier(2)

    def load():
        app = Flask(__name__)
        field = SimpleNamespace(requires_csrf_header=lambda fn: fn)
        start.wait()
        routes.mount(app, root=tmp_path, services=dispatch.Services(field),
                     requires_auth=lambda fn: fn, render=None, authorize=None, resolve_port=None)
        assert "workspace.commands" in app.view_functions

    with (patch.object(bindings, "Registry", wraps=bindings.Registry) as build,
          patch.object(dispatch, "register", wraps=dispatch.register) as register):
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(load) for _ in range(2)]
            for future in futures:
                future.result()
        one, two = [call.args[2] for call in register.call_args_list]
        calls = build.call_count
    assert one.bound == two.bound == {"sample": ("common", "wire_sample")}
    one.bound.clear()
    one.modules[0]["extensions"].clear()
    one.declarations["wire_sample"].clear()
    one.registry._commands["sample"]["hosts"].clear()
    assert two.bound and two.modules[0]["extensions"] and two.declarations["wire_sample"]
    assert two.registry.snapshot(ACCESS)["commands"][0]["id"] == "sample"
    assert calls == 2
