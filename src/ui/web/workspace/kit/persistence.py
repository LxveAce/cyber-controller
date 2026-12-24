"""Per-user workspace preferences and read-only recovery summaries."""

import json
import logging
import sqlite3
from contextlib import closing

from flask import abort, jsonify, request
from werkzeug.exceptions import HTTPException

from src.core.install import config_dir

from .routes import MANIFEST, PAGES, REFERENCE, ROOT

CONTRACT = json.loads((ROOT / "kit/persistence.json").read_text(encoding="utf-8"))
VERSION = CONTRACT["version"]
MAX_REVISION = 2**53 - 1


def _require(condition):
    if not condition:
        raise ValueError("Invalid workspace state")


def _reference(value):
    return isinstance(value, str) and REFERENCE.fullmatch(value) is not None


def _number(value):
    return type(value) in (int, float) and -MAX_REVISION <= value <= MAX_REVISION


def _layout(layout):
    _require(isinstance(layout, dict) and layout.keys() <= set(CONTRACT["layout"]))
    ratios = layout.get("ratios", {})
    _require(isinstance(ratios, dict) and ratios.keys() <= set(CONTRACT["ratios"]))
    _require(all(_number(value) for value in ratios.values()))
    if "dockHeight" in layout:
        _require(_number(layout["dockHeight"]))
    columns = layout.get("columns", [])
    _require(isinstance(columns, list))
    seen = set()
    for column in columns:
        _require(isinstance(column, dict) and column.keys() == set(CONTRACT["column"]))
        _require(_reference(column["id"]) and column["id"] not in seen)
        _require(_number(column["width"]))
        _require(type(column["pinned"]) is bool and type(column["hidden"]) is bool)
        seen.add(column["id"])


def _validate(state):
    _require(isinstance(state, dict))
    state = state.copy()
    for key in ("mode", "depth"):
        if key in state:
            value = state.pop(key)
            _require(isinstance(value, str) and value.lower() in ("pro", "simple"))
    _require(state.keys() == set(CONTRACT["state"]))
    _require(state["theme"] in ("dark", "light"))
    _require(state["density"] in ("default", "compact", "touch"))
    _require(state["sessionRef"] is None or _reference(state["sessionRef"]))
    page = state["page"]
    _require(isinstance(page, str) and page in PAGES)
    selection = state["selection"]
    _require(isinstance(selection, dict) and selection.keys() <= set(CONTRACT["selection"]))
    _require(all(_reference(value) for value in selection.values()))
    if "pane" in selection:
        _require(selection["pane"] in PAGES[page][1].get("panes", {}))
    for key in ("filterRefs", "history"):
        _require(isinstance(state[key], list) and all(map(_reference, state[key])))
    layouts = state["layouts"]
    _require(isinstance(layouts, dict) and layouts.keys() <= PAGES.keys())
    for layout in layouts.values():
        _layout(layout)
    return state


def _available(state, authorize):
    page = state["page"]
    session = state["sessionRef"]
    if authorize(page, {}) is not True:
        page = MANIFEST["entry"]
        if authorize(page, {}) is not True:
            abort(403)
    if session and authorize(page, {"session": session}) is not True:
        session = None

    layouts = {}
    for slug, layout in state["layouts"].items():
        if authorize(slug, {}) is not True:
            continue
        layouts[slug] = layout.copy()
        if "columns" in layout:
            layouts[slug]["columns"] = [
                col for col in layout["columns"] if authorize(slug, {"column": col["id"]}) is True
            ]

    selection, filters, history = {}, [], []
    if page == state["page"] and session == state["sessionRef"]:
        refs = {"session": session} if session else {}
        history = [
            run for run in state["history"] if authorize(page, {**refs, "run": run}) is True
        ]
        for key in CONTRACT["selection"]:
            if key in state["selection"]:
                value = state["selection"][key]
                if authorize(page, {**refs, **selection, key: value}) is True:
                    selection[key] = value
        filters = [
            ref for ref in state["filterRefs"]
            if authorize(page, {**refs, **selection, "filter": ref}) is True
        ]
    return dict(state, page=page, sessionRef=session, layouts=layouts, selection=selection,
                filterRefs=filters, history=history)


def _tasks(runs):
    tasks = []
    for run in runs:
        unknown = run["state"] not in ("completed", "failed")
        uncertain = run.get("uncertainWrite") is True and run.get("verified") is not True
        if unknown or uncertain:
            labels = []
            if unknown:
                labels.append("state unknown")
            if uncertain:
                labels.append("Uncertain write")
            tasks.append({"runId": run["runId"], "state": " · ".join(labels)})
    return tasks


def _default():
    return dict(sessionRef=None, page=MANIFEST["entry"], selection={}, layouts={},
                density="default", theme="dark", filterRefs=[], history=[])


def _saved(version, body):
    return _validate(json.loads(body)) if version == VERSION and body is not None else _default()


def display(user, page, authorize, root=None):
    """Return the user's theme, density and saved layout for one page as it opens.

    Reads without creating the store. None means the settings could not be read.
    """
    try:
        path = (config_dir() if root is None else root) / "workspace.sqlite3"
        row = None
        if path.exists():
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute(
                    "SELECT version, body FROM workspace WHERE user=?", (user,)
                ).fetchone()
        version, body = row or (VERSION, None)
        if version > VERSION:
            return None
        state = _available(_saved(version, body), authorize)
    except (OSError, sqlite3.Error, ValueError, RecursionError, HTTPException):
        logging.getLogger(__name__).exception("Could not read saved workspace layout")
        return None
    layouts = {page: state["layouts"][page]} if page in state["layouts"] else {}
    return dict(theme=state["theme"], density=state["density"], layouts=layouts)


def _read_update():
    if request.content_length is not None and request.content_length > 256 * 1024:
        abort(413)
    try:
        body = request.get_json(silent=True)
        _require(isinstance(body, dict) and body.keys() == set(CONTRACT["request"]))
        _require(type(body["version"]) is int and body["version"] == VERSION)
        revision = body["revision"]
        _require(type(revision) is int and 0 <= revision < MAX_REVISION)
        return revision, _validate(body["state"])
    except (ValueError, RecursionError):
        abort(400)


def register(app, *, requires_auth, requires_csrf, current_user, authorize, recovery, root=None):
    """Authorize page and reference combinations against the signed-in user's catalog.

    recovery(user) supplies that user's durable run summaries, including unresolved
    writes even when the workspace history changes. Only verification clears a write.
    """
    directory = config_dir() if root is None else root

    def exchange(update=None):
        user = current_user()
        if not isinstance(user, str) or not user:
            abort(401)
        if update:
            expected, state = update
            if _available(state, authorize) != state:
                abort(403)
        try:
            directory.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(directory / "workspace.sqlite3")) as db, db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS workspace ("
                    "user TEXT PRIMARY KEY, version INTEGER NOT NULL, "
                    "revision INTEGER NOT NULL, body TEXT NOT NULL)"
                )
                if update:
                    db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT version, revision, body FROM workspace WHERE user=?", (user,)
                ).fetchone()
                version, revision, body = row or (VERSION, 0, None)
                if version > VERSION:
                    abort(409)
                if update:
                    if expected != revision:
                        abort(409)
                    revision += 1
                    version = VERSION
                    db.execute(
                        "INSERT INTO workspace VALUES (?, ?, ?, ?) ON CONFLICT(user) "
                        "DO UPDATE SET version=excluded.version, revision=excluded.revision, "
                        "body=excluded.body",
                        (user, version, revision, json.dumps(state)),
                    )
                else:
                    state = _saved(version, body)
        except (OSError, sqlite3.Error, ValueError, RecursionError):
            abort(503)
        if not update:
            state = _available(state, authorize)
        response = jsonify(version=VERSION, revision=revision, state=state,
                           outdated=version < VERSION, tasks=_tasks(recovery(user)))
        response.cache_control.no_store = True
        return response

    @app.get(CONTRACT["path"])
    @requires_auth
    def read_workspace():
        return exchange()

    @app.put(CONTRACT["path"])
    @requires_auth
    @requires_csrf
    def save_workspace():
        return exchange(_read_update())
