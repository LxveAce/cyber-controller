"""Access declarations checked before the web app starts serving."""

import inspect
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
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
class Answers:
    """A write whose view asks ``gate_api.refusal()`` itself: it carries a stop beside a start."""
    how: str

    def __post_init__(self):
        if not self.how.strip():
            raise Undeclared("Say how this view answers while the access gate is locked.")


@dataclass(frozen=True)
class Shows:
    """A read that goes on while the access gate is locked."""
    why: str

    def __post_init__(self):
        if not self.why.strip():
            raise Undeclared("Say why this read goes on while the access gate is locked.")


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
    Hook("before_request_funcs", "src.ui.web.app", "create_app.<locals>._judge_while_shut"),
    Hook("before_request_funcs", "src.ui.web.workspace.kit.envelope", "before_invoke"),
    Hook("before_request_funcs", "src.ui.web.workspace.kit.place_resources", "Places.register.<locals>.stop_interactive"),
    Hook("before_request_funcs", "src.ui.web.workspace.kit.routes", "mount.<locals>.existing_entry"),
    Hook("before_request_funcs", "src.ui.web.workspace.kit.routes", "mount.<locals>.guard"),
    Hook("error_handler_spec", "src.ui.web.workspace.kit.dispatch", "register.<locals>.refusal"),
    Hook("teardown_appcontext_funcs", "src.ui.web.activity_api", "_SessionObserver.context_ended"),
    Hook("teardown_request_funcs", "src.ui.web.app", "create_app.<locals>._leave_runtime_request"),
    Hook("template_context_processors", "src.ui.web.app", "create_app.<locals>._inject_csrf"),
    Hook("url_value_preprocessors", "src.ui.web.field_wiring", "admitted_on_arrival.<locals>.admit"),
)
_PROVES = Answers("asks for the gate's own proof")
#: Why the door lets an endpoint through while the access gate counts down after wrong answers.
#: Every other endpoint outside the workspace is shut, so a new one is shut without being named.
#: ``Ends`` is for a view that no request can make start, erase or change anything.
WHILE_SHUT: Mapping[str, Ends | Answers | Shows] = {
    "api_cancel": Ends("a flash, a backup or another job on a board"),
    "api_disconnect": Ends("a board's connection"),
    "api_crack_stop": Ends("the crack"),
    "api_crack_job_cancel": Ends("a tool install"),
    "api_macros_stop": Ends("the macro being played"),
    "api_macros_record_stop": Ends("the macro recording, which goes back to its page unsaved"),
    "desktop_close_status": Ends("nothing: it says what still holds the window open"),
    "desktop_close_request": Ends("the app"),
    "desktop_close_when_safe": Ends("the app, once its work is done"),
    "desktop_close_dismiss": Ends("a close that waits"),
    "desktop_close_end_now": Ends("the app and the work it was reviewed with"),
    "aircraft_viewer_stop": Ends("the aircraft viewer"),
    "lora_listen_stop": Ends("LoRa listening"),
    "lora_chat_stop": Ends("the LoRa messages that wait or are being sent"),
    "api_ruview_calibration_stop": Ends("the RuView calibration"),
    "api_ruview_recording_stop": Ends("the RuView recording"),
    "sdr_stop": Ends("an SDR job"),
    "sdr_listen_stop": Ends("a listener"),
    "recon_cancel": Ends("a network scan"),
    "os_cancel": Ends("an operating system write that waits"),
    "qm_link_close": Ends("the handheld link"),
    "api_broadcast_owed_withdraw": Ends("a STOP ALL that still waits for its board"),
    "api_sign_out": Ends("this browser's sign-in"),
    "api_command": Answers("a line that only ends something goes on"),
    "api_broadcast": Answers("a line that only ends something goes on"),
    "api_broadcast_intent": Answers("STOP ALL goes on, for every board or the checked ones"),
    "api_arm_step": Answers("disarm goes on"),
    "api_rules_toggle": Answers("turning a rule off goes on"),
    "alerts_finder_command": Answers("stop goes on, and names no device"),
    "aircraft_capture": Answers("ending the recording goes on"),
    "drive_stop": Answers("ends the recording and keeps its files: nothing is removed or sent"),
    "hostradio_ble": Answers("off goes on"),
    "hostradio_deepscan": Answers("stop goes on"),
    "scanners_control": Answers("stop goes on"),
    "scanners_link": Answers("close goes on"),
    "scanners_run": Answers("stop goes on"),
    "sdr_listen_record": Answers("ending the recording goes on"),
    "gate_duress_set": _PROVES,
    "gate_key": _PROVES,
    "gate_password": _PROVES,
    "gate_policy": _PROVES,
    "gate_recovery_code": _PROVES,
    "gate_recovery_code_confirm": Answers("asks for the new recovery code itself"),
    "gate_recovery_code_drop": _PROVES,
    "gate_recovery_code_remove": _PROVES,
    "gate_remove": _PROVES,
    "api_gate_status": Shows("the gate's own state and the time left"),
    "gate_duress": Shows("the gate's own settings"),
    "api_sign_out_offer": Shows("whether this session can sign out"),
    "gate_drives": Shows("the drives a gate key can be on"),
    "api_help": Shows("the workspace reads its guides here"),
    "api_host_shell": Shows("the workspace asks here whether there is a host shell"),
    "api_relay_choices": Shows("the workspace's Nodes page reads each relay's firmware here"),
    "api_targets_state": Shows("the workspace counts the session's targets here"),
    "api_version": Shows("the workspace reads the app's version here"),
    "api_world_outline": Shows("the workspace's maps draw the bundled coastline from here"),
    "drive_sessions": Shows("the workspace's Drive report compares saved recordings here"),
    "drive_warnings": Shows("the workspace shows a running recording's warnings from here"),
    "sdr_listen_pcm": Shows("the workspace plays a running listener's sound from here"),
}
#: The HTML pages that answer with the locked page.
OLD_PAGES: frozenset[str] = frozenset({
    "index", "reform_page", "devices_page", "flash_page", "targets_page", "terminal_page",
    "nodes_page", "remote_page", "device_view_page",
})
#: Why a signed-in event is not shut while the access gate counts down.
EVENTS_GO_ON: Mapping[str, str] = {
    "subscribe_serial": "the workspace follows a board's lines for a viewer too",
    "watch_workspace_status": "the workspace follows its status for a viewer too",
    "host_shell_resize": "it starts nothing and sends the shell nothing",
    "send_command": "its handler lets a line that only ends something through",
}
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
    def __init__(self, *args, while_shut: Mapping[str, Ends | Answers | Shows] = MappingProxyType({}),
                 old_pages: frozenset[str] = frozenset(), **kwargs):
        self._finished = False
        self._while_shut = while_shut
        self._old_pages = old_pages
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

    def while_shut(self, endpoint: str) -> Public | Ends | Answers | Shows | None:
        """Why the door lets *endpoint* through while the access gate counts down, or None."""
        made = self._views.get(id(self.view_functions.get(endpoint)))
        if made and isinstance(made[1].access, Public):
            return made[1].access
        return self._while_shut.get(endpoint)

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

    def _check_while_shut(self):
        methods = {}
        for row in self.access():
            methods.setdefault(row.endpoint, set()).update(row.methods)
        for endpoint, why in self._while_shut.items():
            if endpoint.startswith("workspace."):
                raise Undeclared(f"{endpoint}: the workspace judges its own addresses. "
                                 "Take it out of WHILE_SHUT.")
            if endpoint not in methods:
                raise Undeclared(f"{endpoint} in WHILE_SHUT has no rule.")
            if not isinstance(why, (Ends, Answers, Shows)):
                raise Undeclared(f"{endpoint} in WHILE_SHUT needs Ends, Answers or Shows.")
            writes = bool(methods[endpoint] - {"GET", "HEAD", "OPTIONS"})
            if isinstance(why, Shows) == writes:
                raise Undeclared(f"{endpoint} in WHILE_SHUT: {type(why).__name__} is for a rule that "
                                 f"{'reads' if writes else 'writes'}.")
        for endpoint in self._old_pages:
            if "GET" not in methods.get(endpoint, ()):
                raise Undeclared(f"{endpoint} in OLD_PAGES has no GET rule.")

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
        self._check_while_shut()
        self._check_hooks()
        self._check_chain(sockets)
        sockets.end_setup()
        self._finished = True

    def _check_setup_finished(self, f_name):
        if self._finished:
            raise SetupOver(f_name)
        super()._check_setup_finished(f_name)
