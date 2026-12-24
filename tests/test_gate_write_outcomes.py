"""Gate writes report what remains after a save raises at its boundary."""

import pytest

from src.security import access_gate, gate_admin, recovery_code, vault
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


@pytest.mark.parametrize("fault", [StorageUnavailable, OSError])
def test_removal_finishes_after_gate_replace_reports_failure(home, monkeypatch, fault):
    opened, code = code_in(home)
    save = pk.save_config

    def fail_after_replace(cfg):
        save(cfg)
        raise fault("post-replace check failed")

    with monkeypatch.context() as patch:
        patch.setattr(pk, "save_config", fail_after_replace)
        try:
            removed = gate_admin.remove_recovery_code(opened)
        except Exception:
            raise AssertionError("removal did not finish after the gate write") from None
        assert removed
    gate_still_opens = passes_the_gate(code)
    file_still_opens = opens_the_vault(code)
    assert not gate_still_opens and not file_still_opens
    assert ("access_gate_recovery_code_removed", {}) in home.recorded()


def test_removal_refuses_when_gate_write_did_not_land(home, monkeypatch):
    opened, code = code_in(home)
    before = home.everything()

    def fail_before_replace(_cfg):
        raise StorageUnavailable("pre-replace check failed")

    with monkeypatch.context() as patch:
        patch.setattr(pk, "save_config", fail_before_replace)
        with pytest.raises(gate_admin.Refused, match="Nothing was changed"):
            gate_admin.remove_recovery_code(opened)
    assert home.everything() == before
    assert passes_the_gate(code) and opens_the_vault(code)


@pytest.mark.parametrize("surface", ["cli", "web", "qt"])
def test_surface_reports_complete_removal_after_gate_replace(home, monkeypatch, capsys, surface):
    opened, code = code_in(home)
    save = pk.save_config

    def fail_after_replace(cfg):
        save(cfg)
        # Only the write that takes the code away fails. The gate's own count of the attempt
        # made to prove the owner is written as well, and that write is not the one tested.
        if not any(name in cfg for name in pk._RECOVERY_FIELDS):
            raise StorageUnavailable("post-replace check failed")

    if surface == "cli":
        access_gate._CURRENT_VAULT = opened
        act = access_gate.remove_recovery_code_cli
    elif surface == "web":
        from tests.test_web_gate_api import app_for

        rig = app_for(home, monkeypatch)

        def act():
            return rig.post("/api/gate/recovery-code/remove", {"current": "p0"})
    else:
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

    try:
        with monkeypatch.context() as patch:
            patch.setattr(pk, "save_config", fail_after_replace)
            answer = act()
        if surface == "cli":
            assert answer == 0
            assert "accepts no recovery code" in capsys.readouterr().out
        elif surface == "web":
            assert answer.status_code == 200
            assert answer.get_json()["gate_only"] is False
        gate_still_opens = passes_the_gate(code)
        file_still_opens = opens_the_vault(code)
        assert not gate_still_opens and not file_still_opens
    finally:
        if surface == "web":
            rig.app.extensions["cc_begin_close"]()


def test_removal_reports_unknown_when_gate_cannot_be_read_back(home, monkeypatch):
    opened, _code = code_in(home)
    save = pk.save_config

    def unreadable_after_replace(cfg):
        save(cfg)
        home.gate_file.write_text("{", encoding="utf-8")
        raise StorageUnavailable("post-replace check failed")

    with monkeypatch.context() as patch:
        patch.setattr(pk, "save_config", unreadable_after_replace)
        with pytest.raises(gate_admin.Unfinished) as caught:
            gate_admin.remove_recovery_code(opened)
    said = str(caught.value)
    assert "outcome is not known" in said
    assert "password or key" in said
    assert "Nothing was changed" not in said


@pytest.mark.parametrize("fault", [StorageUnavailable, OSError])
def test_policy_change_finishes_after_gate_replace_reports_failure(home, monkeypatch, fault):
    opened = home.with_password()
    gate_admin.enroll_key(home.stick, opened, drives=home.drives)
    gate_admin.set_policy("either", opened)
    save = pk.save_config

    def fail_after_replace(cfg):
        save(cfg)
        if cfg.get("policy") == "password":
            raise fault("post-replace check failed")

    with monkeypatch.context() as patch:
        patch.setattr(pk, "save_config", fail_after_replace)
        try:
            gate_admin.set_policy("password", opened, password="p0", without_code=True)
        except Exception:
            raise AssertionError("policy change did not finish after the gate write") from None
    assert pk.get_policy() == "password"
    assert "key" not in vault.factors()


def test_confirmed_code_finishes_after_gate_replace_reports_failure(home, monkeypatch):
    opened = home.with_password()
    code = gate_admin.make_recovery_code(opened)
    save = pk.save_config

    def fail_after_replace(cfg):
        save(cfg)
        if "recovery" in cfg and "recovery_next" not in cfg:
            raise StorageUnavailable("post-replace check failed")

    with monkeypatch.context() as patch:
        patch.setattr(pk, "save_config", fail_after_replace)
        try:
            gate_admin.confirm_recovery_code(code, opened)
        except Exception:
            raise AssertionError("confirmation did not finish after the gate write") from None
    confirmed = pk.is_confirmed_recovery(recovery_code.secret(code))
    assert confirmed
    assert "recovery" not in vault.staged()
    assert ("access_gate_recovery_code_confirmed", {}) in home.recorded()


def test_code_confirmation_refuses_when_gate_write_did_not_land(home, monkeypatch):
    opened, old = code_in(home)
    code = gate_admin.make_recovery_code(opened)

    def fail_before_replace(_cfg):
        raise StorageUnavailable("pre-replace check failed")

    with monkeypatch.context() as patch:
        patch.setattr(pk, "save_config", fail_before_replace)
        with pytest.raises(gate_admin.Refused) as caught:
            gate_admin.confirm_recovery_code(code, opened)
    assert "still waiting" in str(caught.value)
    old_works = passes_the_gate(old)
    new_works = passes_the_gate(code)
    assert old_works and new_works


def test_code_confirmation_reports_unknown_when_gate_cannot_be_read_back(home, monkeypatch):
    opened = home.with_password()
    code = gate_admin.make_recovery_code(opened)
    save = pk.save_config

    def unreadable_after_replace(cfg):
        save(cfg)
        home.gate_file.write_text("{", encoding="utf-8")
        raise StorageUnavailable("post-replace check failed")

    with monkeypatch.context() as patch:
        patch.setattr(pk, "save_config", unreadable_after_replace)
        try:
            gate_admin.confirm_recovery_code(code, opened)
        except gate_admin.Unfinished as caught:
            said = str(caught)
        except Exception:
            raise AssertionError("confirmation did not report an unknown gate state") from None
        else:
            raise AssertionError("confirmation did not report an unknown gate state")
    assert "outcome is not known" in said
