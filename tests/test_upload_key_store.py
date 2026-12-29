"""Where the upload keys lie, with a real vault and a real settings file."""
import json
import threading
import time
from types import SimpleNamespace

import pytest

from src.config import settings
from src.core.uploads import keys, queue, wardrift
from src.core.uploads.queue import UploadFile
from src.security import access_gate, gate_admin, vault
from src.security import physical_key as pk
from src.security.macro_storage_owner import storage_fence
from tests.support.gate_home import Died, GateHome

OLD, NEW = "marker-old-J7zP", "marker-new-T9xW"


@pytest.fixture
def home(tmp_path, monkeypatch, data_root):
    data_root.mkdir()
    monkeypatch.setattr(keys, "_opened", None)
    yield GateHome.make(tmp_path, monkeypatch)
    access_gate.revoke_current_vault()


@pytest.fixture
def opened(home, monkeypatch):
    handle = home.with_password()
    monkeypatch.setattr(access_gate, "_CURRENT_VAULT", handle)
    return handle


def in_file(service, value):
    settings.patch_settings({"uploads": {keys.FIELDS[service]: value}})


def saved(service):
    return json.loads((settings.paths.file("settings")).read_text())["uploads"].get(
        keys.FIELDS[service])


def in_the_clear(home, value):
    """The files of the settings folder and of the vault that hold the value or its end."""
    ends = value.encode(), value[-4:].encode()
    places = [settings.paths.file("settings").parent, home.state]
    return {path.name for place in places for path in place.rglob("*")
            if path.is_file() and any(end in path.read_bytes() for end in ends)}


@pytest.mark.parametrize("service", keys.SERVICES)
def test_a_computer_without_a_vault_keeps_the_key_in_the_settings_file(home, service):
    assert keys.kept(service) == keys.Held("none") and keys.home() == "file"
    assert keys.save(service, f"  {OLD} ") == keys.Held("set", "file")
    assert keys.key(service) == saved(service) == OLD
    assert in_the_clear(home, OLD) == {"settings.json"}
    with pytest.raises(keys.KeysKept):
        keys.move(service)
    assert keys.forget(service) == keys.Held("none")
    assert keys.key(service) == saved(service) == "" and not in_the_clear(home, OLD)


@pytest.mark.parametrize("service", keys.SERVICES)
def test_an_open_vault_takes_the_key_and_nothing_readable_stays(home, opened, service):
    in_file("wigle", "control-Kw3v")
    in_file(service, OLD)
    assert keys.kept(service) == keys.Held("set", "file") and keys.home() == "locked"
    assert in_the_clear(home, OLD) == {"settings.json"}
    assert keys.move(service) == keys.Held("set", "locked")
    assert keys.key(service) == OLD and saved(service) == "" and not in_the_clear(home, OLD)
    if service != "wigle":
        assert in_the_clear(home, "control-Kw3v") == {"settings.json"}
    in_file(service, OLD)
    assert keys.kept(service) == keys.Held("set", "locked", also_in_file=True)
    assert keys.save(service, NEW) == keys.Held("set", "locked")
    assert keys.key(service) == NEW
    assert not in_the_clear(home, OLD) and not in_the_clear(home, NEW)
    assert keys.forget(service) == keys.Held("none") and keys.key(service) == ""
    assert opened.get("note") == "the node keys"


def test_one_service_does_not_touch_the_others(home, opened):
    for service in keys.SERVICES:
        keys.save(service, f"key-of-{service}")
    keys.forget("wdgwars")
    assert [keys.key(service) for service in keys.SERVICES] == [
        "key-of-wigle", "", "key-of-wardrift"]
    assert keys.in_vault() == ("key-of-wigle", "key-of-wardrift")


def test_a_vault_that_opens_by_itself_is_named_as_unguarded(home, opened):
    keys.save("wigle", OLD)
    gate_admin.remove_gate(opened)
    assert not pk.is_configured()
    assert keys.kept("wigle") == keys.Held("set", "open") and keys.home() == "open"


def test_revoking_the_vault_closes_the_key_at_once(home, opened):
    keys.save("wigle", OLD)
    assert keys.key("wigle") == OLD
    access_gate.revoke_current_vault()
    assert keys.key("wigle") == "" and keys.kept("wigle") == keys.Held("closed")
    assert keys.home() is None and keys._opened is None
    for change in (lambda: keys.save("wigle", NEW), lambda: keys.forget("wigle"),
                   lambda: keys.move("wigle")):
        with pytest.raises(keys.KeysClosed):
            change()
    assert not in_the_clear(home, NEW)
    with pytest.raises(keys.KeysClosed):
        keys.in_vault()


def test_a_file_key_still_works_while_the_vault_is_closed(home, opened):
    in_file("wigle", OLD)
    access_gate.revoke_current_vault()
    assert keys.kept("wigle") == keys.Held("set", "file") and keys.key("wigle") == OLD


def test_another_process_changing_the_vault_is_seen(home, opened):
    keys.save("wigle", OLD)
    _, other = home.unlock("p0")
    assert other is not opened
    other.set(keys.ENTRY, {"wigle": NEW})
    assert keys.key("wigle") == NEW


@pytest.mark.parametrize("bad", [["list"], {"wigle": 9}])
def test_a_damaged_entry_is_unreadable_and_a_file_key_is_used(home, opened, bad):
    opened.set(keys.ENTRY, bad)
    assert keys.kept("wigle").state == "unreadable" and keys.key("wigle") == ""
    in_file("wigle", OLD)
    assert keys.kept("wigle") == keys.Held("set", "file") and keys.key("wigle") == OLD


def test_unreadable_vault_data_refuses_a_change(home, opened):
    keys.save("wigle", OLD)
    (home.state / "vault.enc").write_bytes(b"x" * 60)
    assert keys.kept("wigle").state == "unreadable"
    with pytest.raises(keys.KeysClosed, match="could not be read"):
        keys.save("wigle", NEW)
    assert not in_the_clear(home, NEW)


def test_settings_that_cannot_be_opened_are_unknown_and_the_vault_still_answers(
        home, opened, monkeypatch):
    keys.save("wigle", OLD)
    monkeypatch.setattr(settings, "recovery_outcome", lambda: {"state": "run_only"})
    assert keys.kept("wigle").state == "set" and keys.key("wigle") == OLD
    assert keys.kept("wardrift") == keys.Held("unknown")


def refuse(*args, **kwargs):
    raise OSError("made up, and it repeats " + OLD)


@pytest.mark.parametrize("stopping", [OSError, Died])
@pytest.mark.parametrize("step", ["copy", "after copy", "blank", "after blank"])
def test_a_move_cut_short_anywhere_leaves_the_key(home, opened, monkeypatch, step, stopping, caplog):
    in_file("wigle", OLD)
    put, patch_settings = vault._atomic_write, settings.patch_settings

    def stop():
        raise stopping("made up, and it repeats " + OLD)

    def copy(path, data):
        if step == "after copy":
            put(path, data)
        stop()

    def blank(changes):
        if step == "after blank":
            patch_settings(changes)
        stop()

    with monkeypatch.context() as fault:
        if "copy" in step:
            fault.setattr(vault, "_atomic_write", copy)
        else:
            fault.setattr(settings, "patch_settings", blank)
        try:
            keys.move("wigle")
        except (keys.KeysKept, keys.KeysInDoubt, Died):
            pass
    assert keys.key("wigle") == OLD
    assert OLD in ((opened.get(keys.ENTRY) or {}).get("wigle"), saved("wigle"))
    assert OLD not in caplog.text
    monkeypatch.setattr(keys, "_opened", None)
    left = saved("wigle")
    assert keys.settle() == (("wigle",) if left else ())
    assert saved("wigle") == ""
    assert keys.kept("wigle") == keys.Held("set", "locked") and keys.key("wigle") == OLD


def test_a_refused_vault_write_changes_nothing(home, opened, monkeypatch):
    keys.save("wigle", OLD)
    monkeypatch.setattr(vault, "_atomic_write", refuse)
    for change in (lambda: keys.save("wigle", NEW), lambda: keys.forget("wigle")):
        with pytest.raises(keys.KeysKept, match="earlier choice holds"):
            change()
    assert keys.key("wigle") == OLD


def test_a_copy_the_settings_file_keeps_is_named(home, opened, monkeypatch):
    in_file("wigle", OLD)
    monkeypatch.setattr(settings, "patch_settings", refuse)
    assert keys.move("wigle") == keys.Held("set", "locked", also_in_file=True)


def test_a_held_storage_lock_refuses_at_once_and_blocks_no_reader(home, opened):
    keys.save("wigle", OLD)
    in_file("wardrift", OLD)
    held, let_go = threading.Event(), threading.Event()

    def hold():
        with storage_fence():
            held.set()
            let_go.wait(30)

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        assert held.wait(10)
        read = []
        reader = threading.Thread(target=lambda: read.append(settings.load_settings()))
        began = time.monotonic()
        for change in (lambda: keys.save("wigle", NEW), lambda: keys.forget("wigle"),
                       lambda: keys.move("wardrift")):
            with pytest.raises(keys.KeysBusy, match="in use"):
                change()
        assert keys.settle() == ()
        assert keys.key("wigle") == OLD
        reader.start()
        reader.join(5)
        assert read and time.monotonic() - began < 5
    finally:
        let_go.set()
        holder.join()
    assert keys.key("wigle") == OLD and saved("wardrift") == OLD


def test_settle_moves_every_old_key_once(home, opened, caplog):
    caplog.set_level("INFO")
    for service in keys.SERVICES:
        in_file(service, OLD + service)
    assert keys.settle() == keys.SERVICES
    assert keys.settle() == ()
    assert [keys.kept(service).place for service in keys.SERVICES] == ["locked"] * 3
    assert "WiGLE" in caplog.text and OLD not in caplog.text
    assert not in_the_clear(home, OLD)


def test_settle_leaves_a_different_newer_key_for_the_person(home, opened):
    keys.save("wigle", OLD)
    in_file("wigle", NEW)
    assert keys.settle() == ()
    assert keys.kept("wigle") == keys.Held("set", "locked", also_in_file=True, differs=True)
    assert saved("wigle") == NEW and keys.key("wigle") == OLD
    assert keys.move("wigle") == keys.Held("set", "locked")
    assert saved("wigle") == "" and keys.key("wigle") == OLD


def test_settle_does_nothing_without_an_open_vault(home, opened):
    in_file("wigle", OLD)
    access_gate.revoke_current_vault()
    assert keys.settle() == () and saved("wigle") == OLD


def test_the_queue_moves_old_keys_when_it_is_built(home, opened, monkeypatch, tmp_path):
    monkeypatch.setenv("CC_UPLOADS_DIR", str(tmp_path / "uploads"))
    in_file("wdgwars", OLD)
    work = queue.build(SimpleNamespace(load_settings=settings.load_settings, audit=None))
    assert work.state()["services"]["wdgwars"]["configured"]
    assert keys.kept("wdgwars").place == "locked" and saved("wdgwars") == ""


def test_a_locked_key_is_not_called_missing(home, opened, tmp_path):
    path = tmp_path / "one.wigle.csv"
    path.write_text("WigleWifi-1.6\nMAC\nrow\n")
    file = UploadFile("one", path, path.name, "wigle")
    providers = [queue.ServiceProvider("wigle"), queue.ServiceProvider("wdgwars"),
                 wardrift.WardriftProvider(settings.load_settings)]
    assert "No" in providers[0].eligible(file)["reason"]
    access_gate.revoke_current_vault()
    for provider in providers:
        assert provider.eligible(file) == {"eligible": False,
                                           "reason": "Locked. Unlock the app to upload."}


@pytest.mark.parametrize("value", ["", "abc", " a ", "x" * 201, "ab cd", "ab\ncd", "••••"])
def test_a_malformed_key_is_refused_before_anything_is_written(home, value):
    assert keys.problem("WiGLE", value)
    with pytest.raises(ValueError, match="4 to 200"):
        keys.save("wigle", value)
    assert keys.kept("wigle") == keys.Held("none")


def test_only_one_module_names_the_old_members():
    from pathlib import Path
    root = Path(keys.__file__).parents[3]
    named = {path.relative_to(root).as_posix() for path in (root / "src").rglob("*.py")
             if any(field in path.read_text(encoding="utf-8") for field in keys.FIELDS.values())}
    assert named == {"src/core/uploads/keys.py", "src/config/settings_schema.py",
                     "src/ui/web/app.py"}
