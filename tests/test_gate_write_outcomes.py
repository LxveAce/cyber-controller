import pytest

from src.security import gate_admin
from src.security import physical_key as pk
from src.security.macro_storage_owner import StorageUnavailable
from tests.support.gate_home import GateHome, opens_the_vault, passes_the_gate


@pytest.fixture
def home(tmp_path, monkeypatch):
    return GateHome.make(tmp_path, monkeypatch)


def code_in(home):
    opened = home.with_password()
    code = gate_admin.make_recovery_code(opened)
    gate_admin.confirm_recovery_code(code, opened)
    return opened, code


def test_surface_reports_complete_removal_after_gate_replace(home, monkeypatch):
    opened, code = code_in(home)
    save = pk.save_config

    def fail_after_replace(cfg):
        save(cfg)
        raise StorageUnavailable("post-replace check failed")

    widgets = pytest.importorskip("PyQt5.QtWidgets")
    app = widgets.QApplication.instance() or widgets.QApplication([])
    from src.ui.qt import gate_setup_dialog as gsd

    monkeypatch.setattr(gsd.QMessageBox, "question", lambda *_a: gsd.QMessageBox.Yes)
    monkeypatch.setattr(gsd.QMessageBox, "information", lambda *_a: None)
    monkeypatch.setattr(gsd.QInputDialog, "getText", lambda *_a: ("p0", True))
    monkeypatch.setattr(gsd, "warn", lambda *_a: pytest.fail("unexpected refusal"))
    dialog = gsd.GateSetupDialog()
    assert app is not None
    act = dialog._remove_recovery_code

    with monkeypatch.context() as patch:
        patch.setattr(pk, "save_config", fail_after_replace)
        act()
    gate_still_opens = passes_the_gate(code)
    file_still_opens = opens_the_vault(code)
    assert not gate_still_opens and not file_still_opens
