"""The pywebview stand-in records closing handlers; no window is opened."""

import threading
from types import SimpleNamespace

from webview_double import fake_webview

from src.ui.web import desktop
from src.ui.web.server_lifecycle import CloseWork, DesktopCloseHold


def test_webview_registers_one_listener_and_closes_after_release():
    class Closing:
        def __init__(self):
            self.handlers = []

        def __iadd__(self, handler):
            self.handlers.append(handler)
            return self

    active = [CloseWork("erase", "board A", "writing", "Still erasing.", False)]
    release, destroyed = threading.Event(), threading.Event()

    def wait():
        release.wait()
        active.clear()

    hold = DesktopCloseHold(lambda: tuple(active), lambda: None, wait=wait)
    closing = Closing()
    window = SimpleNamespace(events=SimpleNamespace(closing=closing), destroy=destroyed.set)
    view = fake_webview()
    view.create_window = lambda *_args, **_kwargs: window
    assert desktop._run_desktop_window(view, 45678, "token", close_hold=hold) == 0
    assert len(closing.handlers) == 1
    assert closing.handlers[0]() is False
    hold.close_when_safe()
    assert not destroyed.is_set()
    release.set()
    assert destroyed.wait(5)
    assert closing.handlers[0]() is True
