import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import wraps
from threading import Barrier

import pytest
from flask import Flask, abort, request

from src.ui.web.workspace.kit import persistence, routes

URL = "/api/work/state"
MEMBER = {"X-Member": "one", "X-CSRF-Token": "fixture"}
STATE = {
    "sessionRef": "S",
    "page": "packets",
    "selection": {"file": "F", "run": "R", "row": "A", "pane": "protocols"},
    "layouts": {
        "packets": {
            "ratios": {"fields": 0.43},
            "columns": [{"id": "size", "width": 144, "pinned": True, "hidden": False}],
            "dockHeight": 144,
        },
        "inventory": {"ratios": {"details": 0.32}},
    },
    "theme": "light", "density": "touch", "filterRefs": ["Q", "Q2"], "history": ["R"],
}


def gate(header, allowed, code):
    def decorator(view):
        @wraps(view)
        def check(*args, **kwargs):
            if request.headers.get(header) not in allowed:
                abort(code)
            return view(*args, **kwargs)

        return check

    return decorator


def desktop(root, port, *, denied=(), runs=()):
    app = Flask(__name__)
    app.config.update(TESTING=True, SERVER_NAME=f"localhost:{port}")

    def authorize(page, refs):
        return page not in denied and all(
            value not in denied and value in {
                "F", "R", "A", "protocols", "Q", "Q2", "S", "size",
            } for value in refs.values()
        )

    persistence.register(
        app, root=root, requires_auth=gate("X-Member", {"one", "two"}, 401),
        requires_csrf=gate("X-CSRF-Token", {"fixture"}, 403),
        current_user=lambda: request.headers["X-Member"], authorize=authorize,
        recovery=lambda user: runs if user == "one" else [],
    )
    return app.test_client()


def save(client, revision=0, version=1, **changes):
    return client.put(URL, headers=MEMBER, json={
        "version": version, "revision": revision, "state": {**STATE, **changes},
    })


def test_store_and_machine_contract_across_ports(tmp_path):
    contract = json.loads((routes.ROOT / "kit/persistence.json").read_text(encoding="utf-8"))
    assert contract["path"] == URL
    assert set(contract["state"]) == STATE.keys()
    assert any(item["slug"] == contract["slug"] for item in routes.discover())
    first = desktop(tmp_path, 4101)
    initial = first.get(URL, headers=MEMBER)
    assert initial.json["revision"] == 0 and initial.json["state"]["page"] == "inventory"
    assert save(first, depth="Simple", mode="Pro").status_code == 200
    second = desktop(tmp_path, 5202)
    restored = second.get(URL, headers=MEMBER)
    assert restored.cache_control.no_store
    assert restored.json == {
        "version": contract["version"], "revision": 1, "state": STATE,
        "tasks": [], "outdated": False,
    }
    assert save(second, 1, theme="dark").json["revision"] == 2
    assert save(first, 1).status_code == 409
    assert first.get(URL, headers=MEMBER).json["state"]["theme"] == "dark"
    assert second.get(URL, headers={"X-Member": "two"}).json == initial.json


def test_interrupted_work_is_read_only_and_writes_need_verification(tmp_path):
    runs = [
        {"runId": "R", "state": "interrupted", "command": "private"},
        {"runId": "B", "state": "completed", "uncertainWrite": True, "exit": 0},
        {"runId": "C", "state": "running", "armed": True},
        {"runId": "D", "state": "failed"},
        {"runId": "E", "state": "interrupted", "uncertainWrite": True},
    ]
    assert save(desktop(tmp_path, 4101, runs=runs)).status_code == 200
    reopened = desktop(tmp_path, 5202, runs=runs)
    tasks = reopened.get(URL, headers=MEMBER).json["tasks"]
    assert tasks == [
        {"runId": "R", "state": "state unknown"},
        {"runId": "B", "state": "Uncertain write"},
        {"runId": "C", "state": "state unknown"},
        {"runId": "E", "state": "state unknown · Uncertain write"},
    ]
    assert reopened.get(URL, headers={"X-Member": "two"}).json["tasks"] == []
    assert save(reopened, 1, history=[], tasks=[]).status_code == 400
    assert save(reopened, 1, history=[]).json["tasks"] == tasks
    runs[1]["verified"] = True
    assert reopened.get(URL, headers=MEMBER).json["tasks"] == [tasks[0], *tasks[2:]]


def test_concurrent_editors_cannot_both_commit_the_same_revision(tmp_path):
    first, second = desktop(tmp_path, 4101), desktop(tmp_path, 5202)
    assert save(first).status_code == 200
    ready = Barrier(2)

    def edit(client, theme):
        ready.wait()
        return save(client, 1, theme=theme).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, [first, second], ["dark", "light"]))
    assert sorted(results) == [200, 409]
    winner = first.get(URL, headers=MEMBER).json
    assert winner["revision"] == 2
    assert winner["state"]["theme"] == ("dark" if results[0] == 200 else "light")


def test_outdated_record_never_restores_or_resends_old_content(tmp_path):
    client = desktop(tmp_path, 4101, runs=[{"runId": "R", "state": "stopping"}])
    initial = client.get(URL, headers=MEMBER).json
    assert save(client).status_code == 200
    with closing(sqlite3.connect(tmp_path / "workspace.sqlite3")) as db, db:
        old_layout = {"layouts": {"receivers": {"command": "receivers.reset"}}}
        db.execute("UPDATE workspace SET version=0, body=?", (json.dumps(old_layout),))
    display = persistence.display("one", "receivers", lambda page, refs: True, tmp_path)
    assert display == {"theme": "dark", "density": "default", "layouts": {}}
    old = client.get(URL, headers=MEMBER).json
    assert old == {**initial, "revision": 1, "outdated": True}
    assert old["tasks"] == [{"runId": "R", "state": "state unknown"}]
    assert save(client, 1, version=0).status_code == 400
    assert save(client, 1).json["revision"] == 2


def test_newer_store_is_left_intact(tmp_path):
    client = desktop(tmp_path, 4101)
    assert save(client).status_code == 200
    with closing(sqlite3.connect(tmp_path / "workspace.sqlite3")) as db, db:
        db.execute("UPDATE workspace SET version=2")
    assert client.get(URL, headers=MEMBER).status_code == 409
    assert save(client, 1).status_code == 409
    with closing(sqlite3.connect(tmp_path / "workspace.sqlite3")) as db:
        assert db.execute("SELECT version, revision FROM workspace").fetchone() == (2, 1)


def test_opening_a_page_reads_its_display_without_writing(tmp_path):
    def allow(*denied):
        return lambda page, refs: page not in denied

    def opened(page="packets", user="one", authorize=allow()):
        return persistence.display(user, page, authorize, tmp_path)

    assert opened() == {"theme": "dark", "density": "default", "layouts": {}}
    assert not any(tmp_path.iterdir())
    assert save(desktop(tmp_path, 4101)).status_code == 200
    assert opened() == {"theme": "light", "density": "touch",
                        "layouts": {"packets": STATE["layouts"]["packets"]}}
    assert opened("inventory")["layouts"] == {"inventory": {"ratios": {"details": 0.32}}}
    assert opened(authorize=allow("packets"))["layouts"] == {}
    assert opened(user="two")["theme"] == "dark"
    for change in ("version=2", "body='{'"):
        with closing(sqlite3.connect(tmp_path / "workspace.sqlite3")) as db, db:
            db.execute("UPDATE workspace SET " + change)
        assert opened() is None


def test_missing_references_and_last_valid_filter(tmp_path):
    assert save(desktop(tmp_path, 4101)).status_code == 200
    client = desktop(tmp_path, 5202, denied={"F", "Q2", "A", "size"})
    state = client.get(URL, headers=MEMBER).json["state"]
    assert state["selection"] == {"run": "R", "pane": "protocols"}
    assert state["filterRefs"] == ["Q"]
    assert state["layouts"]["packets"]["columns"] == []
    assert save(client, 1).status_code == 403
    client = desktop(tmp_path, 5202, denied={"packets"})
    state = client.get(URL, headers=MEMBER).json["state"]
    assert state["page"] == "inventory" and "packets" not in state["layouts"]
    assert not state["selection"] and not state["filterRefs"]
    client = desktop(tmp_path, 5202, denied={"S"})
    state = client.get(URL, headers=MEMBER).json["state"]
    assert state["sessionRef"] is None and not state["selection"] and not state["history"]


def test_sign_in_csrf_and_invalid_envelopes(tmp_path):
    client = desktop(tmp_path, 4101)
    assert client.get(URL).status_code == 401
    assert client.put(URL).status_code == 401
    assert client.put(URL, headers={"X-Member": "one"}).status_code == 403
    for data in [None, [], {}, {"user": "two"}, {"state": STATE, "version": 1}]:
        assert client.put(URL, headers=MEMBER, json=data).status_code == 400
    for value in [True, -1, 0.5, "1", 2**53]:
        assert save(client, revision=value).status_code == 400
        assert save(client, version=value).status_code == 400
    assert save(client, history=["R"] * 70000).status_code == 413


@pytest.mark.parametrize("changes", [
    {"consent": True}, {"pendingCommand": "private"}, {"armed": False}, {"user": "two"},
    {"history": [{"line": "private"}]}, {"filterRefs": ["size > 1"]},
    {"sessionRef": "../private"}, {"page": "missing"}, {"selection": {"file": "a/b"}},
    {"selection": {"pane": "terminal"}}, {"selection": {"port": "A"}},
    {"layouts": {"packets": {"binding": "private"}}},
    {"layouts": {"packets": {"columns": [{"id": "size", "text": "private"}]}}},
    {"layouts": {"packets": {"ratios": {"fields": True}}}},
    {"theme": "custom"}, {"density": "huge"},
])
def test_invalid_state_cannot_replace_saved_state(tmp_path, changes):
    client = desktop(tmp_path, 4101)
    assert save(client).status_code == 200
    assert save(client, 1, **changes).status_code == 400
    assert client.get(URL, headers=MEMBER).json["state"] == STATE
