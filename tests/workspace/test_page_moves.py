"""The deletion check a page step must pass, on small trees and on the real one."""

import json
import textwrap
from pathlib import Path

import pytest

from scripts import workspace_page_move as move
from src.ui.web.workspace.kit import bindings, commands, routes

REPO = Path(__file__).resolve().parents[2]
BASE = "src/ui/web/workspace"


def item(id, classes=("READ",), confirmation="none"):
    return {"id": id, "label": id, "page": "demo", "menuPath": ["Tools", id], "shortcut": None,
            "dangerClass": list(classes), "qualifiers": [], "prerequisites": [],
            "roles": ["operator"], "hosts": ["browser"], "context": ["demo"], "handler": id,
            "requestSchema": {}, "confirmation": confirmation, "outputs": []}


def build(root, files, declared=()):
    files = {
        f"{BASE}/kit/routes.json": json.dumps(
            {"stages": [{"id": "operate", "pages": [{"slug": "demo"}]}]}),
        f"{BASE}/kit/routes.js": "// the shell\n",
        f"{BASE}/handlers/__init__.py": f"DECLARED = {tuple(declared)!r}\n",
        f"{BASE}/pages/operate/demo.js": "// the page\n",
        **files,
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text), encoding="utf-8")
    return root


def run(root, *args, capsys):
    code = move.main(["check", "demo", *args, "--root", str(root)])
    return code, capsys.readouterr().out.splitlines()


def test_a_global_a_deleted_script_assigns(tmp_path, capsys):
    root = build(tmp_path, {
        f"{BASE}/pages/operate/demo.js": "root.CCDemo = factory();\n",
        f"{BASE}/pages/operate/demo/wire-a.js": "const x = 1;\nconst plan = CCDemo.plan(x);\n",
    })
    code, lines = run(root, "--delete", f"{BASE}/pages/operate/demo.js", capsys=capsys)
    assert (code, lines) == (1, [f"export {BASE}/pages/operate/demo/wire-a.js:2 CCDemo.plan"])


def test_a_kind_only_deleted_handlers_return(tmp_path, capsys):
    root = build(tmp_path, {
        f"{BASE}/handlers/demo.py": 'def run(call):\n    return {"kind": "demoResult"}\n',
        f"{BASE}/handlers/other.py": 'def run(call):\n    return {"kind": "shared"}\n',
        f"{BASE}/pages/operate/demo/wire-a.js": (
            'if (result?.kind === "shared") show();\n\n'
            'if (result?.kind === "demoResult") draw();\n'),
    })
    code, lines = run(root, "--delete", f"{BASE}/handlers/demo.py", capsys=capsys)
    assert (code, lines) == (1, [f'kind {BASE}/pages/operate/demo/wire-a.js:3 "demoResult"'])


def test_a_slot_only_a_deleted_panel_fills(tmp_path, capsys):
    files = {
        f"{BASE}/pages/operate/demo/wire-a.js": (
            'const ID = "demo.go";\nfunction publish() {\n  context.requests[ID] = request;\n}\n'),
        f"{BASE}/pages/operate/demo/wire-b.js": 'const next = requests["demo.go"];\n',
    }
    code, lines = run(build(tmp_path / "plain", files), "--delete",
                      f"{BASE}/pages/operate/demo/wire-a.js", capsys=capsys)
    assert (code, lines) == (1, [f"slot {BASE}/pages/operate/demo/wire-b.js:1 requests[demo.go]"])
    # A described panel that owns the id fills it in its place.
    owned = build(tmp_path / "owned", {**files, f"{BASE}/handlers/demo.py": """\
        demo = Panel("demo", "demo", "Demo")

        @demo.query("demo.go", label="Go")
        def go(call, request: Ask) -> Done: ...
        """}, declared=("demo",))
    rel = f"{BASE}/pages/operate/demo/wire-a.js"
    assert run(owned, "--delete", rel, capsys=capsys) == (0, ["clear"])


def test_an_id_that_goes_without_a_place(tmp_path, capsys):
    manifest = f"{BASE}/pages/operate/demo/wire-a.json"
    root = build(tmp_path, {manifest: json.dumps({"version": 1, "commands": [item("demo.go")]})})
    code, lines = run(root, "--delete", manifest, capsys=capsys)
    assert (code, lines) == (1, [f"id {manifest}:1 demo.go"])
    for kept in ("--unbound", "--removed-alias"):
        assert run(root, "--delete", manifest, kept, "demo.go", capsys=capsys) == (0, ["clear"])


def test_a_weaker_replacement(tmp_path, capsys):
    manifest = f"{BASE}/pages/operate/demo.json"
    root = build(tmp_path, {
        manifest: json.dumps({"version": 1, "slug": "demo",
                              "commands": [item("demo.save", ["WRITES"], "required")]}),
        f"{BASE}/handlers/demo.py": """\
            demo = Panel("demo", "demo", "Demo")


            @demo.query("demo.save", label="Save")
            def save(call, request: Ask) -> Done: ...
            """,
    }, declared=("demo",))
    code, lines = run(root, "--delete", manifest, capsys=capsys)
    assert code == 1
    assert lines == [f"weaker {BASE}/handlers/demo.py:5 demo.save replaces demo.save with "
                     "fewer classes, no confirmation, more roles, more hosts"]


def test_a_requirement_turned_round_is_weaker(tmp_path, capsys):
    manifest = f"{BASE}/pages/operate/demo.json"
    old = item("demo.save", ["WRITES"], "required")
    old["prerequisites"] = [{"capability": "localOnly", "equals": False, "reason": "Remote only."}]
    root = build(tmp_path, {
        manifest: json.dumps({"version": 1, "slug": "demo", "commands": [old]}),
        f"{BASE}/handlers/demo.py": """\
            demo = Panel("demo", "demo", "Demo")


            @demo.action("demo.save", WRITES, label="Save", hosts=("browser",),
                         needs=(Need("localOnly", "Local only."),))
            def save(call, request: Ask) -> Done: ...
            """,
    }, declared=("demo",))
    code, lines = run(root, "--delete", manifest, capsys=capsys)
    assert code == 1
    assert lines == [f"weaker {BASE}/handlers/demo.py:6 demo.save replaces demo.save with "
                     "fewer prerequisites"]


def test_the_only_grid_of_a_page(tmp_path, capsys):
    view = f"{BASE}/pages/operate/demo.js"
    root = build(tmp_path, {view: "function mount(root) {\n  return CCGrid.mount(root, {});\n}\n"})
    assert run(root, "--delete", view, capsys=capsys) == (1, [
        f"grid {view}:2 the page's only document grid"])
    build(tmp_path, {f"{BASE}/pages/operate/demo/wire-grid.js": "CCGrid.mount(host, {});\n"})
    assert run(root, "--delete", view, capsys=capsys) == (0, ["clear"])


def test_a_deleted_binding_needs_the_packaged_digest(tmp_path, capsys):
    binding = f"{BASE}/handlers/demo.json"
    root = build(tmp_path, {
        binding: json.dumps({"version": 1, "bindings": [
            {"scope": "demo", "id": "demo.go", "handler": "demo.go", "classes": ["READ"]}]}),
        f"{BASE}/handlers/kept.json": json.dumps({"version": 1, "bindings": [
            {"scope": "demo", "id": "demo.keep", "handler": "demo.keep", "classes": ["READ"]}]}),
    })
    wanted = move.digest(root, [binding])
    code, lines = run(root, "--delete", binding, capsys=capsys)
    assert code == 1
    assert lines == [f"packaged {binding}:1 no packaged report carries digest {wanted}"]
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"workspace_digest": wanted, "workspace_bound": 1}),
                      encoding="utf-8")
    found = run(root, "--delete", binding, "--packaged-report", str(report), capsys=capsys)
    assert found == (0, ["clear"])


def test_a_clear_step_is_recorded(tmp_path, capsys):
    root = build(tmp_path, {f"{BASE}/pages/operate/demo/wire-a.js": "const x = 1;\n",
                            "tests/workspace/page_moves.json": "[]"})
    rel = f"{BASE}/pages/operate/demo/wire-a.js"
    assert move.main(["record", "demo", "--delete", rel, "--root", str(root)]) == 0
    assert capsys.readouterr().out.splitlines() == ["clear"]
    (step,) = json.loads((root / "tests/workspace/page_moves.json").read_text(encoding="utf-8"))
    assert (step["page"], step["delete"]) == ("demo", [rel])
    assert move.check_step(root, step) == []


def test_a_recorded_step_still_finds_a_reference_added_after_it(tmp_path, capsys):
    view = f"{BASE}/pages/operate/demo.js"
    root = build(tmp_path, {view: "root.CCDemo = factory();\n",
                            "tests/workspace/page_moves.json": "[]"})
    assert move.main(["record", "demo", "--delete", view, "--root", str(root)]) == 0
    capsys.readouterr()
    (root / view).unlink()
    build(root, {f"{BASE}/pages/operate/demo/wire-late.js": "CCDemo.plan();\n"})
    (step,) = json.loads((root / "tests/workspace/page_moves.json").read_text(encoding="utf-8"))
    assert [str(blocker) for blocker in move.check_step(root, step)] == [
        f"export {BASE}/pages/operate/demo/wire-late.js:1 CCDemo.plan"]


def test_declared_commands_read_from_source_as_the_app_declares_them():
    read = {stem: move._declared_items(
                REPO, f"{move.WORKSPACE.as_posix()}/handlers/{stem}.py")
            for stem in move._declared_stems(REPO)}
    declared = {stem: {id: commands.item_of(row, id) for row in rows for id in row.ids}
                for stem, rows in bindings.catalogue(routes.ROOT).declared.items()}

    def facts(item):
        needs = [(need["capability"], need["equals"]) for need in item["prerequisites"]]
        return needs, *(item[key] for key in (
            "page", "dangerClass", "qualifiers", "confirmation", "roles", "hosts", "handler"))

    def table(modules):
        return {stem: {id: facts(item) for id, item in items.items()}
                for stem, items in modules.items()}

    assert facts(declared["update_install"]["updates.download"])[0] == [("local", True)]
    assert table(read) == table(declared)


def test_deleting_the_broadcast_script_today_is_blocked_by_its_receipts_panel(capsys):
    code = move.main(["check", "broadcast", "--delete", f"{BASE}/pages/operate/broadcast.js"])
    lines = capsys.readouterr().out.splitlines()
    assert code == 1
    receipts = f"{BASE}/pages/operate/broadcast/wire-receipts.js"
    assert f"export {receipts}:44 CCBroadcast.inspectPlan" in lines


@pytest.mark.parametrize("step", json.loads((REPO / "tests/workspace/page_moves.json").read_text(
    encoding="utf-8")) or [None])
def test_every_recorded_step_still_passes(step):
    if step is None:
        pytest.skip("No page step is recorded yet.")
    assert [str(blocker) for blocker in move.check_step(REPO, step)] == []
