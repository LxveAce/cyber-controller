from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_a_test_that_reaches_a_real_input_dialog_fails_at_once(qapp):
    # tests/conftest.py. The real dialog waits for typing that never comes.
    from PyQt5.QtWidgets import QInputDialog

    with pytest.raises(AssertionError, match="real input dialog"):
        QInputDialog.getText(None, "Current admin password", "Enter it:")
