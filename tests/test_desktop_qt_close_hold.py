"""Qt close events use stand-in windows and settings; no QApplication is created."""

from types import SimpleNamespace

from src.ui.web import desktop_qt


class BaseWindow:
    def __init__(self):
        self.accepted = 0

    def saveGeometry(self):  # noqa: N802
        return b"geometry"

    def closeEvent(self, event):  # noqa: N802
        self.accepted += 1
        event.accept()


def test_qt_close_holds_without_saving_geometry_until_safe():
    work = ["erase"]
    requests, saved = [], []
    hold = SimpleNamespace(request=lambda: requests.append(True) or
                           SimpleNamespace(may_close=not work))
    settings = SimpleNamespace(setValue=lambda name, value: saved.append((name, value)))
    Window = desktop_qt.close_window_class(BaseWindow, settings, hold)
    window = Window()

    class Event:
        def __init__(self):
            self.accepted = False

        def accept(self):
            self.accepted = True

        def ignore(self):
            self.accepted = False

    event = Event()
    window.closeEvent(event)
    assert not event.accepted and window.accepted == 0 and saved == []
    work.clear()
    window.closeEvent(event)
    assert event.accepted and window.accepted == 1
    assert saved == [("window/geometry", b"geometry")]
    assert requests == [True, True]
