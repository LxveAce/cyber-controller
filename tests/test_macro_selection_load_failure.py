"""If loading a selection fails, Play must be disabled and the editor cleared. Otherwise Play can
run a different macro from the one the user selected.
"""

from __future__ import annotations

import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtCore import Qt  # noqa: E402
from PyQt5.QtWidgets import (  # noqa: E402
    QApplication,
    QListWidgetItem,
    QMessageBox,
)


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _make_tab(macros_dir):
    from src.core.device_manager import DeviceManager
    from src.core.macro_recorder import MacroRecorder
    from src.ui.qt.macro_tab import MacroTab

    return MacroTab(MacroRecorder(macros_dir=macros_dir), DeviceManager())


def _item_for(path):
    item = QListWidgetItem(str(path))
    item.setData(Qt.UserRole, str(path))
    return item


def _write_valid_macro(path):
    path.write_text(
        json.dumps(
            {
                "name": "Macro A",
                "description": "good",
                "steps": [{"command": "reboot", "delay_ms": 100, "expected_response": ""}],
                "device_protocol": "marauder",
            }
        ),
        encoding="utf-8",
    )


def test_failed_selection_disarms_previous_macro(qapp, tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr(
        QMessageBox, "warning", staticmethod(lambda *a, **k: warnings.append(a))
    )

    tab = _make_tab(tmp_path)

    good = tmp_path / "macro_a.json"
    _write_valid_macro(good)
    tab._on_macro_selected(_item_for(good), None)

    assert tab._current_macro is not None
    assert tab._current_macro.name == "Macro A"
    assert tab._btn_play.isEnabled()
    assert tab._macro_name_label.text() == "Macro A"

    bad = tmp_path / "macro_bad.json"
    bad.write_text("{ this is not valid json", encoding="utf-8")
    tab._on_macro_selected(_item_for(bad), None)

    assert len(warnings) == 1
    assert tab._current_macro is None
    assert not tab._btn_play.isEnabled()
    assert tab._macro_name_label.text() == "No macro loaded"
