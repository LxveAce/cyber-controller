"""Authenticated workspace navigation, assets and service composition."""

import re
from pathlib import Path, PureWindowsPath
from urllib.parse import urlencode

from flask import Blueprint, abort, make_response, redirect, request, send_file
from werkzeug.exceptions import Forbidden, MethodNotAllowed, NotFound

from .registry import read_manifest, validate_command

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = read_manifest(ROOT / "kit/routes.json")
PAGES = {
    page["slug"]: (stage["id"], page)
    for stage in MANIFEST["stages"]
    for page in stage["pages"]
}
REFERENCE = re.compile(r"[A-Za-z0-9_-]{1,128}")


KIT_METADATA = {
    "routes": (
        "aliases anchors component entry extension kit references restricted signatures "
        "stages subtabs"
    ),
    "tokens": "breakpoints density layout narrow spacing symbols themes type",
    "notice-audio": "",
    "frame": "menus receipts",
    "registry": "",
    "tickets": "",
    "panel": "",
    "table": "",
    "outcomes": "",
    "query": (
        "authentication comparisons contract corpus csrfHeader field id ip limits method "
        "numberUnit ordered path precedence predicates request response sort timestamp "
        "types valueActions"
    ),
    "grid": "entry events limit operations output query schema script style",
    "run-bar": (
        "adapter context contract descriptor entry events field identity job keys kind "
        "stream styles"
    ),
    "tree-split": "emit entry events inputs script selectBytes selection snapshot style",
    "dock": "entry events identity inputs kind panes raw receive review snapshot",
    "filter": "actions context contract entry events inputs schema script shortcuts style",
    "contract": "entry groups guide kind preview route symbols",
    "menus": (
        "context contract entry events identity inputs keys kind menus script snapshot "
        "source style"
    ),
    "palette": "",
    "documents": "entry events history identity inputs kind script style",
    "persistence": (
        "client column entry kind layout methods path ratios references request response "
        "selection state taskStates"
    ),
    "context": "",
    "window": "",
    "startup": "",
    "terminal": "adapters aliases entry identity inputs kind uses",
    "host-adapters": "entry inputs picker",
    "development": "",
    "detach": "",
    "layouts": "",
    "theme": "",
}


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
        if not re.fullmatch(r"[a-z][a-z0-9_-]*(?:\.(?:panel|view))?(?:\.[a-z]+)?|__init__\.py",
                            part):
            raise ValueError(f"Invalid local asset: {part}")
        if PureWindowsPath(part).is_reserved():
            raise ValueError(f"Reserved asset: {part}")
        path = path / part
        if path.is_symlink() or path.is_junction():
            raise ValueError(f"Linked workspace asset: {path.name}")
    return path


def _read_manifest(path, slug, page, sources):
    data = read_manifest(path, sources=sources)
    if not isinstance(data, dict):
        raise ValueError("Invalid workspace manifest")

    if page is None:
        allowed = {"version", "slug", "commands", *KIT_METADATA[slug].split()}
        if data.keys() - allowed:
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


def _valid_name(name):
    return (isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9-]*", name)
            and not PureWindowsPath(name).is_reserved())


def _extensions(root, base, slug, page, listed, commands, replacements, sources):
    if (not isinstance(listed, list) or not all(map(_valid_name, listed))
            or len(set(listed)) != len(listed)):
        raise ValueError("Invalid extension list")
    names = set(listed)
    panels = []
    folder = _local(root, base)
    if (page or slug == "startup") and folder.is_dir():
        children = {path.name for path in folder.iterdir()}
        for filename in sorted(children, key=lambda name: (Path(name).stem, name)):
            path = folder / filename
            if filename.lower().startswith("wire-") and path.suffix.lower() == ".js":
                if not _valid_name(path.stem) or filename != path.stem + ".js" or (
                    path.stem + ".json" not in children
                ):
                    raise ValueError(f"Orphan extension script: {filename}")
            if path.suffix.lower() != ".json":
                continue
            name = path.stem
            if not _valid_name(name) or path.suffix != ".json":
                raise ValueError(f"Invalid extension name: {path.name}")
            if name in names:
                raise ValueError(f"Duplicate extension: {name}")
            path = _local(folder, path.name)
            if not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError(f"Invalid extension manifest: {path.name}")
            if name + ".js" not in children:
                raise ValueError(f"Missing workspace script: {name}.js")
            data = read_manifest(path, sources=sources)
            if (data == {"version": 1, "extends": slug, "name": name, "layout": True}
                    and type(data["version"]) is int and data["layout"] is True and page == slug
                    and name + ".panel.js" in children):
                # A converted panel can keep its views together in the original script.
                names.add(name)
                continue
            fields = {"version", "extends", "name", "title"}
            if (not isinstance(data, dict) or data.keys() - {"commands", "replaces"} != fields
                    or type(data["version"]) is not int or data["version"] != 1
                    or data["extends"] != slug or data["name"] != name
                    or not isinstance(data["title"], str) or not data["title"].isprintable()
                    or not data["title"] or data["title"] != data["title"].strip()
                    or not isinstance(data.get("commands", []), list)):
                raise ValueError(f"Invalid extension manifest: {path.name}")
            aliases = data.get("replaces", {})
            if not isinstance(aliases, dict) or not all(
                isinstance(v, str) for v in aliases.values()
            ):
                raise ValueError(f"Invalid replacements: {path.name}")
            for item in data.get("commands", []):
                try:
                    validate_command(item)
                except ValueError as error:
                    raise ValueError(f"{path.name}: {error}") from error
                if item["page"] != (page or "access"):
                    raise ValueError(f"Invalid extension command page: {path.name}")
                if item["id"] in aliases:
                    replacements[item["id"]] = aliases.pop(item["id"])
                commands.append(item)
            if aliases:
                raise ValueError(f"Unknown replacement command: {path.name}")
            names.add(name)
            panels.append({"name": name, "title": data["title"]})
    return [f"{base}/{name}.js" for name in sorted(names)], panels


def module_bundles(root, approved=None, *, replacements=None, sources=None):
    """Pair public module metadata with private command bundles in navigation order."""
    commands = set()
    if replacements is None:
        replacements = {}
    for folder, slug, page in _approved_modules():
        base = f"{folder}/{slug}"
        if approved is not None and base + ".json" not in approved:
            continue
        path = _local(root, base + ".json")
        has_manifest = path.is_file()
        if not has_manifest:
            if not ((page or slug == "startup") and _local(root, base).is_dir()):
                continue
            data = {"version": 1, "slug": slug}
        else:
            try:
                data = _read_manifest(path, slug, page, sources)
            except ValueError as error:
                raise ValueError(f"{path.name}: {error}") from error
            allowed = {"slug", "page", "version", "entry", "extensions", "commands"}
            if page and data.keys() - allowed:
                raise ValueError(f"{path.name}: unexpected page fields")

        declared = data.get("commands", [])
        if not isinstance(declared, list):
            raise ValueError(f"{path.name}: Invalid command list")
        try:
            extensions, panels = _extensions(
                root, base, slug, page, data.get("extensions", []), declared, replacements, sources
            )
        except ValueError as error:
            raise ValueError(f"{base}: {error}") from error
        for command in declared:
            key = command.get("id") if isinstance(command, dict) else None
            if not isinstance(key, str) or not key.strip() or key in commands:
                raise ValueError(f"Missing or duplicate command: {base} {key}")
            commands.add(key)

        script, style = base + ".js", base + ".css"
        if not has_manifest:
            if not panels:
                continue
            script = None
        for item in extensions + ([script] if script else []):
            file = _local(root, item)
            if not file.is_file() or file.stat().st_nlink != 1:
                raise ValueError(f"Missing workspace script: {item}")
        module = {
            "slug": slug, "page": page, "script": script, "extensions": extensions,
            "style": style if _local(root, style).is_file() else None,
        }
        if panels:
            module["panels"] = panels
        yield module, {"version": 1, "commands": declared}


def _placed(page, existing, added, anchors):
    names = {panel["name"] for panel in [*existing, *added]}
    before = {}
    for panel in added:
        name = panel["name"]
        anchor = anchors[name]
        if anchor is not None and anchor not in names:
            raise ValueError(f"{page}: {name}: unknown panel {anchor}")
        before.setdefault(anchor, []).append(panel)

    ordered = []

    def place(panel):
        for child in before.pop(panel["name"], []):
            place(child)
        ordered.append(panel)

    for panel in [*existing, *before.pop(None, [])]:
        place(panel)
    if before:
        anchor, remaining = next(iter(before.items()))
        raise ValueError(f"{page}: {remaining[0]['name']}: cycle above {anchor}")
    return ordered


def described(root, modules, declared):
    """The loader's list once the declared panels are known. A page lists each declared panel
    that has a command the app serves and that the page does not draw itself, as {"name",
    "title", "described": True}, with its `<name>.panel.js` and each `<view>.view.js` of its
    results when the page's folder holds them. *declared* maps a stem to what commands.collect found."""
    from .commands import item_of, views_of

    # The app serves what its registry holds, and the registry leaves out fixture commands.
    def served(command, key):
        return not any(rule["capability"] == "fixture"
                       for rule in item_of(command, key)["prerequisites"])

    panels = {}
    for found in declared.values():
        for command in found:
            panel = command.panel
            entry = panels.setdefault((panel.page, panel.name), {
                "panel": panel, "views": [], "served": False})
            entry["views"] += [view for view in views_of(command) if view not in entry["views"]]
            entry["served"] |= any(served(command, key) for key in command.ids)
    changed = []
    for module in modules:
        page = module["page"]
        if not page or page != module["slug"]:
            changed.append(module)
            continue
        own = [entry for (slug, _), entry in panels.items() if slug == page]
        base = f"pages/{PAGES[page][0]}/{page}"
        folder = _local(root, base)
        named = {entry["panel"].name + ".panel.js" for entry in own}
        named |= {view + ".view.js" for entry in own for view in entry["views"]}
        if folder.is_dir():
            for path in folder.iterdir():
                if path.name.endswith((".panel.js", ".view.js")) and path.name not in named:
                    raise ValueError(f"{base}: no declared panel names {path.name}")
        listed = {panel["name"] for panel in module.get("panels", [])}
        extensions = list(module["extensions"])
        added = []
        for entry in own:
            panel = entry["panel"]
            if panel.name in listed:
                raise ValueError(f"{base}: declared panel {panel.name} has an extension's name")
            if not entry["served"] or panel.drawn == "page":
                continue
            descriptor = {"name": panel.name, "title": panel.title, "described": True}
            if panel.scope is not None:
                descriptor["scope"] = panel.scope
            added.append(descriptor)
            for name in [panel.name + ".panel.js", *(view + ".view.js" for view in entry["views"])]:
                path = f"{base}/{name}"
                file = _local(root, path)
                if file.is_file():
                    if file.stat().st_nlink != 1:
                        raise ValueError(f"Missing workspace script: {path}")
                    if path not in extensions:
                        extensions.append(path)
        if added:
            anchors = {entry["panel"].name: entry["panel"].above for entry in own}
            module = {**module, "extensions": extensions,
                      "panels": _placed(page, module.get("panels", []), added, anchors)}
        changed.append(module)
    return changed


def discover(root=ROOT):
    """Discover approved local modules in navigation order without importing code."""
    return [module for module, _ in module_bundles(root)]


def mount(app, *, requires_auth, render, authorize, resolve_port, enabled=lambda: False, root=ROOT,
          services=None, opens=None, extend=None):
    """Register after access middleware. Callbacks resolve references for the current user.

    *enabled* serves the workspace. *opens* sends the app's existing addresses to it and
    defaults to *enabled*. *extend* adds routes to the workspace blueprint before it is
    registered, so the same guard hides them.
    """
    opens = opens or enabled
    bp = Blueprint("workspace", __name__)
    if extend is not None:
        extend(bp)
    open_document = None
    if services is not None or "cc_field" in app.extensions:
        from . import bindings, dispatch, status

        services = services or dispatch.Services(app.extensions["cc_field"])
        book = bindings.catalogue(root, required=services.required)
        modules = described(root, book.modules, book.declared)
        open_document = dispatch.register(app, bp, book, services, requires_auth, authorize)
        status.register(app, bp, services, requires_auth, enabled)
    else:
        modules = discover(root)
    catalog = {**MANIFEST, "modules": modules}
    assets = {
        name: name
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

    @bp.before_app_request
    def guard():
        # A method mismatch has no blueprint. Check ownership using an allowed
        # method so separate preview endpoints keep their own access rules.
        if not request.path.startswith(("/work/", "/api/work/")) or enabled():
            return
        error = request.routing_exception
        if isinstance(error, MethodNotAllowed) and error.valid_methods:
            adapter = app.url_map.bind_to_environ(request.environ)
            endpoint, _ = adapter.match(method=error.valid_methods[0])
            if endpoint.startswith(bp.name + "."):
                abort(404)
        elif request.blueprint == bp.name:
            abort(404)

    @bp.after_request
    def no_store(response):
        response.cache_control.no_store = True
        return response

    def show(route):
        if not open_document:
            return private(render(route, catalog))
        from src.core import safety

        from .frame import render_shell

        context = {}
        app.update_template_context(context)
        boot = open_document(route)
        boot["jobLabels"] = status.JOB_LABELS
        # Every workspace address opens here, so the authorized use notice is due here as well.
        notice = (safety.legal_disclaimer_text().split("\n\n")
                  if safety.needs_first_run_disclaimer(services.field.load_settings()) else None)
        return private(render_shell(csp_nonce=context["csp_nonce"], standalone=False,
                                    boot=boot, catalog=catalog, notice=notice))

    @bp.get("/api/work/routes")
    @requires_auth
    def routes():
        return private(catalog)

    @bp.get("/work/assets/<path:name>")
    @requires_auth
    def asset(name):
        if name not in assets:
            abort(404)
        try:
            path = _local(root, assets[name])
        except ValueError:
            abort(404)
        return private(send_file(path))

    @bp.get("/work/<stage>/<slug>")
    @requires_auth
    def workspace(stage, slug):
        try:
            return show(resolve(slug, stage=stage))
        except (NotFound, Forbidden):
            if (stage == "analyze" and slug == "packets" and set(request.args) == {"file"}
                    and request.headers.get("Sec-Fetch-Mode") == "navigate"):
                return private(redirect("/work/analyze/packets#choose-capture"))
            if (request.headers.get("Sec-Fetch-Mode") == "navigate"
                    and request.headers.get("Sec-Fetch-Dest") == "document"
                    and len(request.args.getlist("run")) == 1):
                if stage == "capture" and slug in {"drive", "library"} and set(request.args) == {"run"}:
                    return private(redirect(f"/work/capture/{slug}#choose-recording"))
                if (stage == "analyze" and slug == "map" and set(request.args) <= {"run", "pane"}
                        and request.args.getlist("pane") in ([], ["files"], ["trails"])):
                    return private(redirect("/work/capture/drive#choose-recording"))
            raise

    @requires_auth
    def open_entry(rule):
        if not enabled():
            return None
        if rule in ("/", "/reform"):
            # Fragments reach only the browser. Keep the original URL until client resolution.
            return show(resolve(MANIFEST["entry"]))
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
        if rule in ("/device/<port>", "/terminal/<port>") and services is not None:
            # These entry points still need the original remote and terminal views.
            return None
        if rule in ("/reform", "/nodes") and request.query_string == b"workspace=legacy":
            return None
        # Checked last: the choice may read the settings file.
        if not (enabled() and opens()):
            return None
        return open_entry(rule)

    app.register_blueprint(bp)
    return bp
