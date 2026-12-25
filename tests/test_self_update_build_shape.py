from __future__ import annotations

import pytest

from src.core import self_update as su
from src.core import updater


@pytest.mark.parametrize("kind,offered", [("onefile", True), ("onedir", False), ("unknown", False)])
def test_update_offer_gates_on_can_self_update_in_place(monkeypatch, kind, offered):
    pytest.importorskip("PyQt5.QtWidgets")
    from unittest.mock import MagicMock

    import src.config.settings as settings_mod
    import src.ui.qt.update_dialog as ud
    from src.ui.qt import main_window as mw

    monkeypatch.setattr(settings_mod, "load_settings", lambda: {"updates": {}})
    monkeypatch.setattr(settings_mod, "save_settings", lambda s: None)
    monkeypatch.setattr(updater, "should_prompt", lambda upd, behind: True)
    monkeypatch.setattr(updater, "apply_update_url", lambda r: "http://example/release")
    monkeypatch.setattr(su, "can_self_update_in_place", lambda: kind == "onefile")

    captured = {}

    class _StubDlg:
        def __init__(self, *a, **k):
            captured["can_self_update"] = k.get("can_self_update")

        def exec_(self):
            return 0

        def action(self):
            return "noop"

        def dont_show_again(self):
            return False

    monkeypatch.setattr(ud, "UpdateAvailableDialog", _StubDlg)

    result = updater.CheckResult(status=updater.NEWER, latest_tag="v9.9.9", behind=3)
    mw.CyberControllerWindow._on_update_check_done(MagicMock(), result, force=True)
    assert captured["can_self_update"] is offered
