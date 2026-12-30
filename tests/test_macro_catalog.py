"""The saved macros as one catalog, on real files in a temporary folder."""
from __future__ import annotations

import json

import pytest

from src.core import macro_catalog
from src.core.macro_catalog import (
    MacroCatalog,
    MacroChanged,
    MacroInvalid,
    MacroLocked,
    MacroNameTaken,
    MacroNotFound,
    validate,
)
from src.core.macro_recorder import MAX_DELAY_MS, MacroRecorder
from src.security import access_gate, secure_store


class FakeVault:
    def __init__(self):
        self._data = {}

    def get(self, key, default=None):
        return self._data.get(key, default)

    def set(self, key, value):
        self._data[key] = value

    def is_current(self):
        return True


def macro(name="AP scan", commands=("scanall", "stopscan"), **fields):
    return {"name": name, "description": "", "device_protocol": "marauder",
            "steps": [{"command": c, "delay_ms": 0, "expected_response": ""} for c in commands],
            **fields}


@pytest.fixture
def stores(tmp_path, monkeypatch):
    """Both stores in a temporary folder. ``stores(encrypt, unlocked)`` sets the mode."""
    monkeypatch.setenv("CC_DATA_DIR", str(tmp_path))
    vault = FakeVault()
    state = {"encrypt": False, "unlocked": False}
    monkeypatch.setattr(secure_store, "enabled", lambda: state["encrypt"])
    monkeypatch.setattr(access_gate, "get_current_vault",
                        lambda: vault if state["unlocked"] else None)

    def set_(encrypt, unlocked=True):
        state.update(encrypt=encrypt, unlocked=unlocked)
    return set_


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "macros"


@pytest.fixture
def catalog(stores, folder):
    return MacroCatalog(MacroRecorder(macros_dir=folder))


def test_a_created_macro_is_listed_and_loaded_by_a_new_recorder(catalog, folder):
    entry = catalog.create(macro(commands=("scanall", "stopscan", "list -a")))

    assert entry.id == "plain:ap_scan" and entry.store == "plain"
    assert entry.steps == 3 and not entry.starter and not entry.dangerous
    later = MacroRecorder(macros_dir=folder)
    row, = later.list_saved_macros()
    assert row["name"] == "AP scan" and row["step_count"] == 3
    loaded = later.load_macro(row["path"])
    assert [step.command for step in loaded.steps] == ["scanall", "stopscan", "list -a"]
    assert loaded.device_protocol == "marauder" and loaded.created_at


def test_the_entry_is_what_the_file_holds(catalog, folder):
    created = catalog.create(macro(
        name="Deauth one", description="Pick a target first.",
        commands=("select -a {{TARGET_INDEX}}",
                  "attack -t deauth -c {{CHANNEL}} {{TARGET_INDEX}}")))

    entry, stored = catalog.get(created.id)
    assert entry == created
    assert entry.variables == ("TARGET_INDEX", "CHANNEL") and entry.dangerous
    assert entry.to_json()["variables"] == ["TARGET_INDEX", "CHANNEL"]
    assert stored == json.loads((folder / "deauth_one.json").read_text(encoding="utf-8"))
    assert set(stored) == {"name", "description", "device_protocol", "steps", "created_at"}
    listed, skipped = catalog.listing()
    assert listed == [entry] and skipped == []


def test_a_name_in_another_script_keeps_its_letters_in_the_file_name(catalog, folder):
    entry = catalog.create(macro(name="Скан точек"))

    assert entry.id == "plain:скан_точек"
    assert (folder / "скан_точек.json").is_file()
    assert catalog.get(entry.id)[0] == entry


@pytest.mark.parametrize("entry_id", [
    "plain:missing", "plain:../ap_scan", "plain:a.b", "plain:", "other:ap_scan", "ap_scan",
    "plain:nul", "secure:COM1", "plain:" + "a" * 201, 5, None, ["plain:ap_scan"]])
def test_an_id_that_names_no_macro_is_not_found(catalog, entry_id):
    catalog.create(macro())
    with pytest.raises(MacroNotFound):
        catalog.get(entry_id)
    with pytest.raises(MacroNotFound):
        catalog.update(entry_id, macro(), "0" * 64)
    with pytest.raises(MacroNotFound):
        catalog.delete(entry_id, "0" * 64)


def test_update_with_the_revision_that_was_read_changes_the_file_and_the_revision(catalog):
    first = catalog.create(macro())
    created_at = catalog.get(first.id)[1]["created_at"]

    second = catalog.update(first.id, macro(commands=("scanall",)), first.revision)

    assert second.id == first.id and second.revision != first.revision and second.steps == 1
    entry, stored = catalog.get(first.id)
    assert entry == second and stored["created_at"] == created_at


def test_update_with_a_stale_revision_is_refused_and_the_file_is_unchanged(catalog, folder):
    first = catalog.create(macro())
    catalog.update(first.id, macro(commands=("scanall",)), first.revision)
    before = (folder / "ap_scan.json").read_bytes()

    for stale in (first.revision, "", None, 7):
        with pytest.raises(MacroChanged):
            catalog.update(first.id, macro(commands=("reboot",)), stale)
    assert (folder / "ap_scan.json").read_bytes() == before


def test_a_new_name_moves_the_file_and_the_old_id_is_gone(catalog, folder):
    first = catalog.create(macro())

    renamed = catalog.update(first.id, macro(name="Quick sweep"), first.revision)

    assert renamed.id == "plain:quick_sweep" and renamed.name == "Quick sweep"
    assert sorted(f.name for f in folder.glob("*.json")) == ["quick_sweep.json"]
    with pytest.raises(MacroNotFound):
        catalog.get(first.id)


def test_a_name_that_gives_the_same_file_name_keeps_the_file(catalog, folder):
    first = catalog.create(macro())

    again = catalog.update(first.id, macro(name="AP Scan!"), first.revision)

    assert again.id == "plain:ap_scan_" and again.name == "AP Scan!"
    same = catalog.update(again.id, macro(name="ap scan!"), again.revision)
    assert same.id == again.id and same.name == "ap scan!"


def test_a_name_whose_file_exists_is_refused_and_that_file_is_untouched(catalog, folder):
    catalog.create(macro(name="AP scan"))
    other = catalog.create(macro(name="Other"))
    before = (folder / "ap_scan.json").read_bytes()

    with pytest.raises(MacroNameTaken):
        catalog.create(macro(name="ap_scan", commands=("reboot",)))
    with pytest.raises(MacroNameTaken):
        catalog.update(other.id, macro(name="AP SCAN", commands=("reboot",)), other.revision)

    assert (folder / "ap_scan.json").read_bytes() == before
    assert catalog.get(other.id)[0] == other


@pytest.mark.parametrize("name", ["CON", "nul", "Com1", "LPT9", "aux"])
def test_a_name_windows_reserves_for_a_device_is_refused(catalog, folder, name):
    with pytest.raises(MacroInvalid) as refused:
        catalog.create(macro(name=name))
    assert refused.value.field == "name"
    first = catalog.create(macro())
    with pytest.raises(MacroInvalid):
        catalog.update(first.id, macro(name=name), first.revision)
    assert [f.name for f in folder.glob("*")] == ["ap_scan.json"]


def test_delete_removes_the_file_and_a_stale_revision_does_not(catalog, folder):
    first = catalog.create(macro())
    second = catalog.update(first.id, macro(commands=("scanall",)), first.revision)

    with pytest.raises(MacroChanged):
        catalog.delete(first.id, first.revision)
    assert (folder / "ap_scan.json").is_file()

    catalog.delete(first.id, second.revision)
    assert list(folder.glob("*.json")) == []
    with pytest.raises(MacroNotFound):
        catalog.delete(first.id, second.revision)


def test_with_encryption_on_a_new_macro_is_an_encrypted_entry_and_no_plain_file(
        catalog, stores, folder, tmp_path):
    stores(encrypt=True)

    entry = catalog.create(macro(commands=("scanall", "stopscan")))

    assert entry.id == "secure:ap_scan" and entry.store == "secure"
    blob = (tmp_path / "secure" / "macros" / "ap_scan.enc").read_bytes()
    assert b"scanall" not in blob and b"AP scan" not in blob
    assert list(folder.glob("*.json")) == []
    fetched, stored = catalog.get(entry.id)
    assert fetched == entry and [s["command"] for s in stored["steps"]] == ["scanall", "stopscan"]
    assert catalog.listing() == ([entry], [])
    loaded = MacroRecorder(macros_dir=folder).load_macro(
        secure_store.entry_path("macros", "ap_scan"))
    assert [step.command for step in loaded.steps] == ["scanall", "stopscan"]


@pytest.fixture
def files(folder, tmp_path):
    """The names in both folders."""
    return lambda: sorted(f.name for place in (folder, tmp_path / "secure" / "macros")
                          for f in place.glob("*") if f.suffix in (".json", ".enc"))


@pytest.mark.parametrize("encrypt, store", [(True, "plain"), (False, "secure")])
def test_a_store_that_is_not_the_one_in_use_is_refused_and_nothing_is_written(
        catalog, stores, files, encrypt, store):
    stores(encrypt=encrypt)
    with pytest.raises(macro_catalog.MacroStoreChanged):
        catalog.create(macro(), store)
    assert files() == []


@pytest.mark.parametrize("encrypt, store, name", [
    (True, "secure", "ap_scan.enc"), (False, "plain", "ap_scan.json"),
    (True, None, "ap_scan.enc"), (False, None, "ap_scan.json")])
def test_the_store_in_use_is_taken_whether_it_is_named_or_not(
        catalog, stores, files, encrypt, store, name):
    stores(encrypt=encrypt)
    catalog.create(macro(), store)
    assert files() == [name]


def test_encrypted_is_not_plain_once_the_last_encrypted_file_is_gone(
        catalog, stores, files, monkeypatch):
    stores(encrypt=True)
    last = catalog.create(macro())
    # With no saved choice, the encrypted files there are decide it.
    monkeypatch.setattr(secure_store, "enabled", lambda: secure_store.policy() != "off")
    assert catalog.encrypting()
    catalog.delete(last.id, last.revision)
    with pytest.raises(macro_catalog.MacroStoreChanged):
        catalog.create(macro("Second"), "secure")
    assert files() == []


@pytest.mark.parametrize("store", ["", "Plain", "both", 1, True, ["plain"], {}])
def test_a_store_of_another_name_is_invalid(catalog, files, store):
    with pytest.raises(MacroInvalid) as refused:
        catalog.create(macro(), store)
    assert refused.value.field == "store" and files() == []


def test_a_named_store_that_is_locked_is_still_locked(catalog, stores, files):
    stores(encrypt=True, unlocked=False)
    with pytest.raises(MacroLocked):
        catalog.create(macro(), "secure")
    assert files() == []


def test_an_encrypted_macro_is_changed_renamed_and_deleted_in_its_store(
        catalog, stores, tmp_path):
    stores(encrypt=True)
    secure = tmp_path / "secure" / "macros"
    first = catalog.create(macro())

    second = catalog.update(first.id, macro(commands=("scanall",)), first.revision)
    assert second.id == first.id and second.revision != first.revision
    with pytest.raises(MacroChanged):
        catalog.update(first.id, macro(), first.revision)

    with pytest.raises(MacroNameTaken):
        catalog.create(macro(name="ap scan"))
    renamed = catalog.update(second.id, macro(name="Sweep"), second.revision)
    assert renamed.id == "secure:sweep"
    assert [f.name for f in secure.glob("*.enc")] == ["sweep.enc"]

    catalog.delete(renamed.id, renamed.revision)
    assert list(secure.glob("*.enc")) == []


def test_with_the_gate_locked_nothing_is_created_and_encrypted_macros_are_out_of_reach(
        catalog, stores, folder, tmp_path):
    stores(encrypt=True)
    kept = catalog.create(macro())
    stores(encrypt=True, unlocked=False)

    with pytest.raises(MacroLocked):
        catalog.create(macro(name="Another"))
    assert list(folder.glob("*")) == []
    assert [f.name for f in (tmp_path / "secure" / "macros").glob("*")] == ["ap_scan.enc"]
    assert catalog.listing() == ([], [{
        "file": "encrypted store",
        "reason": "1 encrypted macro is hidden until the access gate is unlocked.",
    }])
    for call in (lambda: catalog.get(kept.id),
                 lambda: catalog.update(kept.id, macro(), kept.revision),
                 lambda: catalog.delete(kept.id, kept.revision)):
        with pytest.raises(MacroLocked):
            call()


def test_locked_and_replaced_vaults_explain_the_missing_macros(catalog, stores, monkeypatch):
    plain = catalog.create(macro("Plain"))
    stores(encrypt=True)
    for name in ("One", "Two", "Three"):
        catalog.create(macro(name))
    stores(encrypt=False, unlocked=False)
    assert catalog.listing() == ([plain], [{
        "file": "encrypted store",
        "reason": "3 encrypted macros are hidden until the access gate is unlocked.",
    }])
    other = FakeVault()
    monkeypatch.setattr(access_gate, "get_current_vault", lambda: other)
    hidden = ([plain], [{
        "file": "encrypted store",
        "reason": "3 encrypted macros cannot be opened with the access gate as it is now. "
                  "Nothing was deleted.",
    }])
    assert catalog.listing() == hidden
    assert not other._data
    other.set(secure_store._KEY_ENTRY, "09" * 32)
    assert catalog.listing() == hidden


def test_a_plain_macro_stays_a_plain_file_while_encryption_is_on(catalog, stores, folder):
    plain = catalog.create(macro(name="Starter"))
    stores(encrypt=True)

    changed = catalog.update(plain.id, macro(name="Starter", commands=("scanall",)),
                             plain.revision)

    assert changed.store == "plain" and (folder / "starter.json").is_file()
    encrypted = catalog.create(macro(name="Starter"))
    assert encrypted.id == "secure:starter"
    assert {entry.id for entry in catalog.listing()[0]} == {"plain:starter", "secure:starter"}


def test_an_entry_that_was_tampered_with_is_skipped_and_the_rest_is_listed(
        catalog, stores, tmp_path):
    stores(encrypt=True)
    good = catalog.create(macro(name="Good"))
    catalog.create(macro(name="Bad"))
    path = tmp_path / "secure" / "macros" / "bad.enc"
    blob = bytearray(path.read_bytes())
    blob[-1] ^= 0xFF
    path.write_bytes(bytes(blob))

    entries, skipped = catalog.listing()

    assert entries == [good]
    assert skipped == [{"file": "bad.enc", "reason": "The entry could not be decrypted."}]


def test_a_broken_encrypted_store_does_not_hide_the_plain_macros(catalog, stores, monkeypatch):
    plain = catalog.create(macro())
    stores(encrypt=True)

    def broken(_category):
        raise OSError("container unreadable")
    monkeypatch.setattr(secure_store, "list_names", broken)

    entries, skipped = catalog.listing()

    assert entries == [plain]
    assert skipped == [{"file": "encrypted store",
                        "reason": "The encrypted macros could not be listed."}]


def test_a_file_that_breaks_a_rule_is_skipped_with_the_reason_and_never_repaired(
        catalog, folder):
    good = catalog.create(macro())
    (folder / "broken.json").write_text("{not json", encoding="utf-8")
    long_command = json.dumps(macro(name="Long", commands=("x" * 300,)))
    (folder / "long.json").write_text(long_command, encoding="utf-8")
    (folder / "list.json").write_text("[1, 2]", encoding="utf-8")
    (folder / "big.json").write_bytes(b" " * (macro_catalog.MAX_FILE_BYTES + 1))
    (folder / "com1.json").write_text(json.dumps(macro(name="Port")), encoding="utf-8")
    (folder / ".seeded.json").write_text('{"seeded": []}', encoding="utf-8")

    entries, skipped = catalog.listing()

    assert entries == [good]
    assert {item["file"]: item["reason"] for item in skipped} == {
        "big.json": "The file is too large to be a macro.",
        "broken.json": "The file is not valid JSON.",
        "com1.json": "The file name is not one the app can use.",
        "list.json": "The macro must be an object.",
        "long.json": "This can be at most 256 characters. (steps[0].command)",
    }
    assert (folder / "long.json").read_text(encoding="utf-8") == long_command
    with pytest.raises(MacroInvalid):
        catalog.get("plain:long")


def test_two_files_with_one_name_are_two_entries(catalog, folder):
    for stem, command in (("first", "scanall"), ("second", "stopscan")):
        (folder / f"{stem}.json").write_text(
            json.dumps(macro(name="Same name", commands=(command,))), encoding="utf-8")

    entries, skipped = catalog.listing()

    assert [(e.id, e.name) for e in entries] == [
        ("plain:first", "Same name"), ("plain:second", "Same name")]
    assert skipped == []
    # Saving one of them keeps its own file: the name did not change.
    saved = catalog.update("plain:second", macro(name="Same name", commands=("reboot",)),
                           entries[1].revision)
    assert saved.id == "plain:second"
    assert json.loads((folder / "first.json").read_text(encoding="utf-8"))["steps"][0][
        "command"] == "scanall"


def test_the_bundled_starters_are_all_valid_and_marked(catalog, folder):
    recorder = MacroRecorder(macros_dir=folder)
    written = recorder.seed_default_macros()
    own = catalog.create(macro(name="Mine"))

    entries, skipped = catalog.listing()

    assert len(written) == 13 and skipped == []
    starters = [entry for entry in entries if entry.starter]
    assert sorted(entry.id for entry in starters) == sorted(
        f"plain:{path.stem}" for path in written)
    assert [entry.id for entry in entries if not entry.starter] == [own.id]
    assert sum(entry.dangerous for entry in starters) == 1
    assert sum(bool(entry.variables) for entry in starters) == 3


def test_a_changed_starter_keeps_its_file_and_its_mark(catalog, folder):
    MacroRecorder(macros_dir=folder).seed_default_macros()
    entry, stored = catalog.get("plain:cc_marauder_ap_scan")
    body = {key: stored[key] for key in ("name", "description", "device_protocol", "steps")}
    body["description"] = "Changed here."

    saved = catalog.update(entry.id, body, entry.revision)

    assert saved.id == entry.id and saved.starter and saved.description == "Changed here."
    assert catalog.get(entry.id)[1]["created_at"] == stored["created_at"]


def _with(change):
    body = macro()
    change(body)
    return body


def _step(key, value):
    def change(body):
        body["steps"][1][key] = value
    return change


@pytest.mark.parametrize("change, field", [
    (lambda m: m.update(name=""), "name"),
    (lambda m: m.update(name="   "), "name"),
    (lambda m: m.update(name="x" * 65), "name"),
    (lambda m: m.update(name="two\nlines"), "name"),
    (lambda m: m.update(name=7), "name"),
    (lambda m: m.pop("name"), "name"),
    (lambda m: m.update(description="x" * 513), "description"),
    (lambda m: m.update(description="bell\x07"), "description"),
    (lambda m: m.update(description=None), "description"),
    (lambda m: m.update(device_protocol="x" * 65), "device_protocol"),
    (lambda m: m.update(device_protocol="two\nlines"), "device_protocol"),
    (lambda m: m.update(device_protocol=3), "device_protocol"),
    (lambda m: m.update(steps=[]), "steps"),
    (lambda m: m.update(steps="scanall"), "steps"),
    (lambda m: m.update(steps=m["steps"] * 65), "steps"),
    (lambda m: m.pop("steps"), "steps"),
    (lambda m: m["steps"].__setitem__(1, "stopscan"), "steps[1]"),
    (_step("command", ""), "steps[1].command"),
    (_step("command", "  "), "steps[1].command"),
    (_step("command", "x" * 257), "steps[1].command"),
    (_step("command", "scan\rreboot"), "steps[1].command"),
    (_step("command", "tab\there"), "steps[1].command"),
    (_step("command", None), "steps[1].command"),
    (lambda m: m["steps"][1].pop("command"), "steps[1].command"),
    (_step("delay_ms", -1), "steps[1].delay_ms"),
    (_step("delay_ms", MAX_DELAY_MS + 1), "steps[1].delay_ms"),
    (_step("delay_ms", 1.5), "steps[1].delay_ms"),
    (_step("delay_ms", "100"), "steps[1].delay_ms"),
    (_step("delay_ms", True), "steps[1].delay_ms"),
    (_step("expected_response", "x" * 257), "steps[1].expected_response"),
    (_step("expected_response", "(unclosed"), "steps[1].expected_response"),
    (_step("expected_response", 5), "steps[1].expected_response"),
    (_step("retries", 3), "steps[1].retries"),
    (lambda m: m.update(created_at="2026-01-01T00:00:00+00:00"), "created_at"),
    (lambda m: m.update(path="C:/elsewhere.json"), "path"),
])
def test_each_rule_refuses_with_the_field_it_is_about(catalog, folder, change, field):
    body = _with(change)
    with pytest.raises(MacroInvalid) as refused:
        validate(body)
    assert refused.value.field == field and refused.value.message
    with pytest.raises(MacroInvalid):
        catalog.create(body)
    assert list(folder.glob("*")) == []


@pytest.mark.parametrize("body", [None, [], "macro", 5])
def test_a_macro_that_is_not_an_object_is_refused(body):
    with pytest.raises(MacroInvalid) as refused:
        validate(body)
    assert refused.value.field == "macro"


def test_the_limits_themselves_are_accepted():
    body = macro(name="x" * 64, description="line one\nline two\t" + "d" * 494,
                 device_protocol="")
    body["steps"] = [{"command": "c" * 256, "delay_ms": MAX_DELAY_MS,
                      "expected_response": "e" * 256}] * 128

    clean = validate(body)

    assert len(clean["steps"]) == 128 and clean["name"] == "x" * 64
    assert validate({"name": "  Trimmed  ", "steps": [{"command": "scanall"}]}) == {
        "name": "Trimmed", "description": "", "device_protocol": "",
        "steps": [{"command": "scanall", "delay_ms": 0, "expected_response": ""}]}
    assert validate({**macro(), "created_at": "then"}, stored=True)["name"] == "AP scan"
