"""A stand-in for the pywebview module, for the desktop shell tests.

It models only what the shell uses: the GUI library it initialises (renderer name and screens),
the settings mapping, ``create_window`` and ``start``. No backend is imported and no window opens.
"""
from __future__ import annotations

import types


def fake_webview(*, start=None, renderer="edgechromium", screen=(1920, 1080)):
    """Return a module double. ``start`` replaces the blocking GUI loop and may raise.

    The double records ``initialized`` (the backend names asked for), ``windows`` (title, url,
    keyword arguments), ``downloads_allowed_at_create`` (the download setting as each window was
    created) and ``starts`` (positional and keyword arguments).
    """
    module = types.ModuleType("webview")
    module.settings = {"ALLOW_DOWNLOADS": False}
    module.initialized, module.windows, module.starts = [], [], []
    module.downloads_allowed_at_create = []
    gui = types.SimpleNamespace(
        renderer=renderer,
        get_screens=lambda: [types.SimpleNamespace(width=screen[0], height=screen[1])])

    def initialize(backend=None):
        module.initialized.append(backend)
        return gui

    def create_window(title, url, **kwargs):
        module.windows.append((title, url, kwargs))
        module.downloads_allowed_at_create.append(module.settings["ALLOW_DOWNLOADS"])

    def run(*args, **kwargs):
        module.starts.append((args, kwargs))
        if start is not None:
            start()

    module.initialize = initialize
    module.create_window = create_window
    module.start = run
    return module


def run_selected(view, port, token, *, close_hold=None):
    from src.ui.web import desktop

    def run(gui, backend):
        return desktop._run_desktop_window(view, gui, backend, port, token, close_hold=close_hold)

    return desktop._with_backend(view, run)
