"""Authenticated, read-only workspace navigation and local module catalog."""

import json
import re
from pathlib import Path, PureWindowsPath
from urllib.parse import urlencode

from flask import Blueprint, abort, make_response, redirect, request, send_file

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = json.loads((ROOT / "kit/routes.json").read_text(encoding="utf-8"))
PAGES = {
    page["slug"]: (stage["id"], page)
    for stage in MANIFEST["stages"]
    for page in stage["pages"]
}
REFERENCE = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _approved_modules():
    for slug in MANIFEST["kit"]:
        yield "kit", slug, None
    for page, (stage, spec) in PAGES.items():
        yield f"pages/{stage}", page, page
        for pane in spec.get("panes", {}).values():
            if pane:
                yield f"pages/{stage}", pane, page


def _local(root, relative):
    path = root
    for part in relative.split("/"):
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError("Linked workspace asset")
    return path


def _read_manifest(path, slug, page):
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid workspace manifest")

    if page is None and "slug" not in data:
        # The theme table is data for the approved script, never a source of commands.
        if slug == "tokens" and data.keys().isdisjoint(
            {"version", "id", "page", "commands", "extensions"}
        ):
            themes = data.get("themes")
            if isinstance(themes, dict) and all(
                isinstance(themes.get(mode), dict) for mode in ("dark", "light")
            ):
                return {}
        if (slug in {"frame", "registry", "query"} and "commands" in data
                and "extensions" not in data):
            data["slug"] = data.get("id", slug)

    if (type(data.get("version")) is not int or data["version"] != 1
            or data.get("slug") != slug or data.get("page", page) != page):
        raise ValueError("Invalid workspace manifest")
    return data


def discover(root=ROOT):
    """Discover approved local modules in navigation order without importing code."""
    modules = []
    commands = set()
    for folder, slug, page in _approved_modules():
        base = f"{folder}/{slug}"
        path = _local(root, base + ".json")
        if not path.is_file():
            continue
        data = _read_manifest(path, slug, page)

        declared = data.get("commands", [])
        if not isinstance(declared, list):
            raise ValueError("Invalid command list")
        for command in declared:
            key = command.get("id") if isinstance(command, dict) else None
            if not isinstance(key, str) or not key.strip() or key in commands:
                raise ValueError("Missing or duplicate command")
            commands.add(key)

        names = data.get("extensions", [])
        if not isinstance(names, list) or any(
            not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", name)
            or PureWindowsPath(name).is_reserved() for name in names
        ) or len(set(names)) != len(names):
            raise ValueError("Invalid extension list")
        extensions = [f"{base}/{name}.js" for name in sorted(names)]
        script, style = base + ".js", base + ".css"
        if not all(_local(root, item).is_file() for item in [script, *extensions]):
            raise ValueError("Missing workspace script")
        modules.append({
            "slug": slug, "page": page, "script": script, "extensions": extensions,
            "style": style if _local(root, style).is_file() else None,
        })
    return modules


def mount(app, *, requires_auth, render, authorize, resolve_port, enabled=lambda: False, root=ROOT):
    """Register after access middleware. Callbacks resolve references for the current user."""
    bp = Blueprint("workspace", __name__)
    modules = discover(root)
    catalog = {**MANIFEST, "modules": modules}
    assets = {
        name: root / name
        for item in modules
        for name in [item["script"], item["style"], *item["extensions"]]
        if name
    }

    def resolve(slug, *, stage=None, **fixed):
        if slug not in PAGES:
            abort(404)
        owner, page = PAGES[slug]
        if stage is not None and owner != stage:
            abort(404)
        keys = MANIFEST["references"]
        if set(request.args).difference(keys) or set(request.args).intersection(fixed):
            abort(404)
        refs = {}
        for key in keys:
            if key in fixed:
                value = fixed[key]
            elif key in request.args:
                values = request.args.getlist(key)
                if len(values) != 1:
                    abort(404)
                value = values[0]
            else:
                continue
            if not isinstance(value, str) or not REFERENCE.fullmatch(value):
                abort(404)
            refs[key] = value
        if "pane" in refs and refs["pane"] not in page.get("panes", {}):
            abort(404)
        if authorize(slug, refs) is not True:
            abort(404)
        href = f"/work/{owner}/{slug}"
        if refs:
            href += "?" + urlencode(refs)
        return {"slug": slug, "stage": owner, "href": href, "refs": refs}

    def private(result):
        response = make_response(result)
        response.cache_control.no_store = True
        return response

    @bp.get("/api/work/routes")
    @requires_auth
    def routes():
        return private(catalog)

    @bp.get("/work/assets/<path:name>")
    @requires_auth
    def asset(name):
        if name not in assets:
            abort(404)
        return private(send_file(assets[name]))

    @bp.get("/work/<stage>/<slug>")
    @requires_auth
    def workspace(stage, slug):
        if not enabled():
            abort(404)
        return private(render(resolve(slug, stage=stage), catalog))

    @requires_auth
    def open_entry(rule):
        if not enabled():
            return None
        if rule in ("/", "/reform"):
            # Fragments reach only the browser. Keep the original URL until client resolution.
            return private(render(resolve(MANIFEST["entry"]), catalog))
        slug, _, pane = MANIFEST["aliases"][rule].partition("/")
        fixed = {"pane": pane} if pane else {}
        if "<port>" in rule:
            port = request.view_args["port"]
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", port) or port in {".", ".."}:
                abort(404)
            fixed["device"] = resolve_port(port)
        return private(redirect(resolve(slug, **fixed)["href"]))

    @bp.before_app_request
    def existing_entry():
        if request.method not in ("GET", "HEAD") or not request.url_rule:
            return None
        rule = request.url_rule.rule
        if rule not in MANIFEST["aliases"] and rule not in ("/", "/reform"):
            return None
        if rule in ("/reform", "/nodes") and request.query_string == b"workspace=legacy":
            return None
        return open_entry(rule)

    app.register_blueprint(bp)
    return bp
