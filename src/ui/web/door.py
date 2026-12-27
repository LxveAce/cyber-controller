"""Access declarations checked before the web app starts serving."""

import inspect
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NamedTuple

from flask import Flask
from flask.templating import _default_template_ctx_processor


class Undeclared(RuntimeError):
    """Registration does not say who may call a handler."""


class SetupOver(RuntimeError):
    def __init__(self, name):
        super().__init__(f"Cannot register {name}. Setup ends with create_app in src/ui/web/app.py.")


@dataclass(frozen=True)
class SignedIn:
    """A session of the current generation."""


@dataclass(frozen=True)
class Public:
    why: str

    def __post_init__(self):
        if not self.why.strip():
            raise Undeclared("Say why anyone may call this route.")


@dataclass(frozen=True)
class Ends:
    what: str

    def __post_init__(self):
        if not self.what.strip():
            raise Undeclared("Say what this event ends.")


@dataclass(frozen=True)
class Handshake:
    """Connect judges its own credentials."""


@dataclass(frozen=True)
class Farewell:
    """Disconnect releases resources even during shutdown."""


def describe(function):
    original = inspect.unwrap(function)
    code = getattr(original, "__code__", None)
    if code is None:
        return type(original).__qualname__
    path = Path(code.co_filename)
    if "src" in path.parts:
        path = Path(*path.parts[path.parts.index("src"):])
    return f"{original.__qualname__} ({path.as_posix()}:{code.co_firstlineno})"


Token = Literal["", "header", "header or body", "header or body, after the place"]


class Made(NamedTuple):
    access: SignedIn | Public
    token: Token = ""


class Row(NamedTuple):
    methods: tuple[str, ...]
    rule: str
    endpoint: str
    access: SignedIn | Public | None
    token: Token


class Hook(NamedTuple):
    kind: str
    module: str
    name: str
    most: int = 1


HOOKS: tuple[Hook, ...] = (
    Hook("after_request_funcs", "src.ui.web.app", "note_page"),
    Hook("after_request_funcs", "src.ui.web.app", "create_app.<locals>._security_headers"),
    Hook("after_request_funcs", "src.ui.web.field_wiring", "register_field_routes.<locals>.explain_service_failure"),
    Hook("after_request_funcs", "src.ui.web.request_log", "register.<locals>._log_request"),
    Hook("after_request_funcs", "src.ui.web.workspace.kit.envelope", "after_invoke"),
    Hook("after_request_funcs", "src.ui.web.workspace.kit.routes", "mount.<locals>.no_store"),
    Hook("before_request_funcs", "src.ui.web.app", "create_app.<locals>._enter_runtime_request"),
    Hook("before_request_funcs", "src.ui.web.workspace.kit.envelope", "before_invoke"),
    Hook("before_request_funcs", "src.ui.web.workspace.kit.place_resources", "Places.register.<locals>.stop_interactive"),
    Hook("before_request_funcs", "src.ui.web.workspace.kit.routes", "mount.<locals>.existing_entry"),
    Hook("before_request_funcs", "src.ui.web.workspace.kit.routes", "mount.<locals>.guard"),
    Hook("error_handler_spec", "src.ui.web.workspace.kit.dispatch", "register.<locals>.refusal"),
    Hook("teardown_appcontext_funcs", "src.ui.web.activity_api", "_SessionObserver.context_ended"),
    Hook("teardown_request_funcs", "src.ui.web.app", "create_app.<locals>._leave_runtime_request"),
    Hook("template_context_processors", "src.ui.web.app", "create_app.<locals>._inject_csrf"),
    Hook("url_value_preprocessors", "src.ui.web.field_wiring", "admitted_on_arrival.<locals>.admit", 13),
)
IN_PLACE: Mapping[str, str] = {
    "name": "", "jinja_env": "", "logger": "",
    "wsgi_app": "", "log_exception": "src.ui.web.request_log.register.<locals>.log_exception",
}


def _functions(table):
    if isinstance(table, dict):
        for scope in table.values():
            yield from _functions(scope)
    elif isinstance(table, list):
        yield from table
    else:
        yield table


def _name(function):
    return getattr(function, "__qualname__", type(function).__qualname__)


class WebApp(Flask):
    def __init__(self, *args, **kwargs):
        self._finished = False
        before = set(vars(self))
        super().__init__(*args, **kwargs)
        # Flask versions differ in which class defaults they set on each instance.
        self._flask_defaults = (vars(self).keys() - before) & set(dir(Flask))
        # Keep the objects alive. A wrapper can copy attributes, but never identity.
        self._views = {}
        self._tokens = {}
        if self.has_static_folder:
            self.public("Flask serves the shipped files")(self.view_functions["static"])

    def guarded(self, function, said: Made):
        self._views[id(function)] = (function, said)
        return function

    def asks_token(self, function, token: Token):
        self._tokens[id(function)] = (function, token)
        return function

    def token_of(self, function) -> Token:
        return self._tokens.get(id(function), (None, ""))[1]

    def public(self, why: str):
        return lambda view: self.guarded(view, Made(Public(why)))

    def token_inside(self, helper):
        if self.token_of(helper) != "header or body":
            raise Undeclared(f"{describe(helper)} needs @requires_csrf before @app.token_inside.")
        return lambda view: self.asks_token(view, "header or body, after the place")

    def around(self, wrapper):
        def decorate(view):
            if id(view) not in self._views:
                raise Undeclared(f"{describe(view)} needs @requires_auth under @app.around.")
            return self.guarded(wrapper(view), self._views[id(view)][1])
        return decorate

    def access(self) -> tuple[Row, ...]:
        rows = []
        for rule in self.url_map.iter_rules():
            view = self.view_functions.get(rule.endpoint)
            made = self._views.get(id(view))
            access, token = made[1] if made else (None, "")
            methods = set(rule.methods or ())
            if "GET" in methods:
                methods.discard("HEAD")
            if getattr(rule, "provide_automatic_options", False):
                methods.discard("OPTIONS")
            rows.append(Row(tuple(sorted(methods)), rule.rule, rule.endpoint, access, token))
        return tuple(rows)

    def _check_rules(self):
        endpoints = set()
        for row in self.access():
            endpoints.add(row.endpoint)
            view = self.view_functions.get(row.endpoint)
            where = f"{', '.join(row.methods) or 'ANY'} {row.rule}"
            if view is None:
                raise Undeclared(f"{where} has no view for {row.endpoint}. Register it with @app.endpoint.")
            if row.access is None:
                raise Undeclared(f"{where}: {describe(view)} does not say who may call it. Put @requires_auth "
                                 "right under the route, and @requires_csrf under that if it changes something. "
                                 'If anyone may call it, put @app.public("why") there.')
            if not row.methods:
                raise Undeclared(f"{where}: {describe(view)} needs explicit methods. Specify methods=['GET'].")
            if set(row.methods) - {"GET", "HEAD", "OPTIONS"}:
                if isinstance(row.access, Public):
                    raise Undeclared(f"{where}: {describe(view)} cannot be public. Use @requires_auth.")
                if not row.token:
                    raise Undeclared(f"{where}: {describe(view)} needs @requires_csrf under @requires_auth.")
        for endpoint in self.view_functions.keys() - endpoints:
            raise Undeclared(f"{endpoint}: {describe(self.view_functions[endpoint])} has no rule. Add @app.route.")

    def _check_hooks(self):
        limits = {hook[:3]: hook.most for hook in HOOKS}
        counts = Counter()
        for kind in ("before_request_funcs", "after_request_funcs", "teardown_request_funcs",
                     "template_context_processors", "url_default_functions", "url_value_preprocessors",
                     "error_handler_spec", "teardown_appcontext_funcs", "url_build_error_handlers"):
            for function in _functions(getattr(self, kind)):
                if kind == "template_context_processors" and function is _default_template_ctx_processor:
                    continue
                key = kind, getattr(function, "__module__", ""), _name(function)
                counts[key] += 1
                if counts[key] > limits.get(key, 0):
                    raise Undeclared(f"{describe(function)} exceeds the count in HOOKS. "
                                     f"If intended, use {Hook(*key, counts[key])!r}.")

    def _check_chain(self, sockets):
        for name in vars(self).keys() & set(dir(type(self))):
            value = vars(self)[name]
            expected = IN_PLACE.get(name, "" if name in self._flask_defaults else None)
            if expected is None or expected and f"{getattr(value, '__module__', '')}.{_name(value)}" != expected:
                raise Undeclared(f"{name}: {describe(value)} replaces Flask behavior. Check IN_PLACE.")
        if self.wsgi_app is not sockets.sockio_mw:
            raise Undeclared(f"Remove the outer wsgi_app wrapper {describe(self.wsgi_app)}.")
        inner = self.wsgi_app.wsgi_app
        if getattr(inner, "__self__", None) is not self or getattr(inner, "__func__", None) is not Flask.wsgi_app:
            raise Undeclared(f"Remove the inner wsgi_app wrapper {describe(inner)}. Initialize Socket.IO once.")

    def end_setup(self, sockets) -> None:
        """Check registrations and close the setup APIs.

        Nothing else is closed: not the map, not a rule, not the view table, not the app's attributes.
        """
        self._check_rules()
        self._check_hooks()
        self._check_chain(sockets)
        sockets.end_setup()
        self._finished = True

    def _check_setup_finished(self, f_name):
        if self._finished:
            raise SetupOver(f_name)
        super()._check_setup_finished(f_name)
