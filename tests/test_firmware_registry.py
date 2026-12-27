"""The firmwares the app knows are read from its own folder and a person's, and each file that is
none is told with its place and its reason. No network, tools or devices are needed.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import PROFILES_DIR

from src.core.firmware import convert, registry
from src.core.firmware.registry import LoadError, Registry, load
from src.core.firmware.schema import Profile
from src.core.profile_loader import CORE_ID_MAP

ROOT = Path(__file__).resolve().parent.parent
STEMS = sorted(path.stem for path in PROFILES_DIR.glob("*.json"))
SECRET = "a-made-up-secret"


@pytest.fixture
def shipped(tmp_path) -> Path:
    folder = tmp_path / "shipped"
    folder.mkdir()
    return folder


@pytest.fixture
def yours(tmp_path) -> Path:
    folder = tmp_path / "yours"
    folder.mkdir()
    return folder


def old(folder: Path, name: str, /, **keys: object) -> Path:
    file = folder / name
    file.write_text(json.dumps(keys), encoding="utf-8")
    return file


def new(folder: Path, name: str, /, **keys: object) -> Path:
    stem = name.rpartition(".")[0]
    return old(folder, name, **{"shape": 2, "id": stem, "name": f"The {stem}",
                                "flash": {"with": "esptool"}, "source": {"kind": "none"}, **keys})


def told(reg: Registry) -> list[tuple[str, str, str]]:
    return [(error.file.name, error.key, error.problem) for error in reg.errors]


@pytest.fixture(scope="module")
def the_apps_own() -> Registry:
    return load(PROFILES_DIR)


def test_every_shipped_file_is_a_firmware(the_apps_own):
    assert the_apps_own.errors == ()
    assert sorted(the_apps_own.profiles) == STEMS
    assert {profile.origin for profile in the_apps_own.profiles.values()} == {"bundled"}
    assert the_apps_own.bundled == ()


@pytest.mark.parametrize("stem", STEMS)
def test_a_shipped_firmware_is_found_by_each_name_it_goes_by_today(the_apps_own, stem):
    today = json.loads((PROFILES_DIR / f"{stem}.json").read_text(encoding="utf-8"))
    names = {stem, today.get("id", stem), today.get("core_id", stem), today.get("name", stem)}

    assert {the_apps_own.find(name).id for name in names} == {stem}


def test_the_names_of_the_flash_core_are_all_found(the_apps_own):
    apart = {name: core for name, core in CORE_ID_MAP.items()
             if the_apps_own.find(name) is None
             or the_apps_own.find(name) is not the_apps_own.find(core)}

    assert apart == {}


def test_a_file_that_is_no_firmware_is_told_and_the_others_load(shipped, yours):
    new(shipped, "alpha.json")
    broken = new(yours, "broken.json", control={"type": "ap", "ap_password": SECRET})
    new(yours, "good.json")
    reg = load(shipped, yours)

    assert list(reg.profiles) == ["alpha", "good"]
    assert [reg.profiles[name].origin for name in reg.profiles] == ["bundled", "yours"]
    assert reg.errors == (LoadError(broken, "control.ap_password", "is not a known key"),)
    assert reg.errors[0].id == "broken"
    assert reg.errors[0].words() == "broken.json: control.ap_password: is not a known key"
    assert LoadError(broken, "", "is no file").words() == "broken.json: is no file"
    assert SECRET not in repr(reg.errors)


def test_a_wrong_value_is_told_at_its_place_in_the_file_as_it_is_written(shipped):
    old(shipped, "alpha.json", boards=[{"name": "A"}, {"name": "B", "flash_mode": SECRET}])
    old(shipped, "beta.json", boards=[{"name": "A", "flash_size": SECRET}])
    new(shipped, "gamma.json", boards=[{"name": "A", "flash_chip": {"mode": SECRET}}])
    reg = load(shipped)

    assert [(name, key) for name, key, _ in told(reg)] == [
        ("alpha.json", "boards[1].flash_mode"), ("beta.json", "boards[0].flash_size"),
        ("gamma.json", "boards[0].flash_chip.mode")]
    assert SECRET not in "".join(error.words() for error in reg.errors)


def test_the_files_of_the_old_shape_are_known(shipped, yours):
    old(shipped, "alpha.json", name="Alpha")
    new(shipped, "beta.json")
    old(yours, "gamma.json", id="another")
    old(yours, "delta.json", flash_cmd=1)
    reg = load(shipped, yours)

    assert reg.converted == {"alpha", "gamma"}


def test_a_name_is_looked_for_as_an_id_first_and_as_a_broken_file_last(shipped):
    new(shipped, "alpha.json", name="The first", aliases=["one", "eins"])
    new(shipped, "beta.json")
    broken = old(shipped, "gamma.json", flash_cmd=1)
    reg = load(shipped)

    alpha = reg.profiles["alpha"]
    assert isinstance(alpha, Profile)
    assert [reg.find(name) for name in ("alpha", "one", "eins", "The first")] == [alpha] * 4
    assert reg.find("gamma") == LoadError(broken, "flash_cmd", "is not a known key")
    assert reg.find("gamma.json") is reg.find("nobody") is reg.find("") is None


def test_the_files_are_read_in_one_order_on_every_system(shipped, yours):
    for name in ("b.json", "C.json", "sz.json", "a.json", "D.JSON", "\u00df.json"):
        new(shipped, name)
    for name in ("z.json", "Y.json", "x.JsOn"):
        new(yours, name)
    (shipped / "e.json").mkdir()
    new(shipped / "e.json", "inside.json")
    new(shipped, "notes.txt")
    new(shipped, "json")

    reg = load(shipped, yours)
    assert list(reg.profiles) == ["a", "b", "C", "D", "\u00df", "sz", "x", "Y", "z"]
    assert reg.errors == ()


def test_the_order_of_two_names_that_differ_by_case_alone(shipped, monkeypatch):
    """Such a pair cannot be made on Windows, so the folder's own listing is stood in for."""
    new(shipped, "alpha.json")
    monkeypatch.setattr(registry.os, "listdir", lambda folder: ["b.json", "alpha.json", "B.json"])

    assert [file.name for file in registry._files_in(shipped)] == [
        "alpha.json", "B.json", "b.json"]


# Names that are taken.

@pytest.mark.parametrize("name, keys, key, problem", [
    ("marauder.json", {}, "",
     "has the name of the app's own marauder.json. Give it another one"),
    ("Marauder.json", {}, "",
     "has the name of the app's own marauder.json. Give it another one"),
    ("pirate.json", {}, "",
     "has the name of the app's own marauder.json. Give it another one"),
    ("mine.json", {"id": "MARAUDER"}, "id", "is what the app's own marauder.json goes by"),
    ("mine.json", {"id": "other", "core_id": "Pirate"}, "core_id",
     "is what the app's own marauder.json goes by"),
    ("mine.json", {"name": "esp32 marauder"}, "name",
     "is what the app's own marauder.json goes by"),
    ("mine.json", {"core_id": "pirate", "name": "ESP32 Marauder"}, "core_id",
     "is what the app's own marauder.json goes by")])
def test_a_persons_file_does_not_take_a_name_of_the_apps(shipped, yours, name, keys, key, problem):
    new(shipped, "marauder.json", name="ESP32 Marauder", aliases=["pirate"])
    file = old(yours, name, **{"name": "Mine", **keys})
    reg = load(shipped, yours)

    assert reg.errors == (LoadError(file, key, problem),)
    assert list(reg.profiles) == ["marauder"]
    assert reg.find("marauder") is reg.find("pirate") is reg.profiles["marauder"]
    assert reg.profiles["marauder"].origin == "bundled"
    assert reg.converted == frozenset()


def test_a_taken_name_in_a_file_of_shape_two_is_told_at_its_own_key(shipped, yours):
    new(shipped, "marauder.json", aliases=["pirate"])
    new(yours, "mine.json", aliases=["free", "PIRATE"])

    assert told(load(shipped, yours)) == [
        ("mine.json", "aliases[1]", "is what the app's own marauder.json goes by")]


def test_a_persons_file_does_not_step_into_the_place_of_a_broken_one(shipped, yours):
    old(shipped, "Alpha.json", flash_cmd=1)
    new(yours, "alpha.json")
    old(yours, "mine.json", id="ALPHA")
    reg = load(shipped, yours)

    assert dict(reg.profiles) == {}
    assert told(reg) == [
        ("Alpha.json", "flash_cmd", "is not a known key"),
        ("alpha.json", "", "has the name of the app's own Alpha.json. Give it another one"),
        ("mine.json", "id", "is what the app's own Alpha.json goes by")]
    assert reg.find("Alpha") is reg.errors[0]


def test_a_letter_that_can_be_written_in_two_ways_makes_one_name(shipped, yours):
    """A letter with a mark is one sign, or the letter and the mark after it. Both look the same."""
    new(shipped, "alpha.json", name="Funkger\u00e4t")
    old(shipped, "\u00f6l.json", flash_cmd=1)
    new(yours, "beta.json", name="FUNKGERA\u0308T")
    new(yours, "gamma.json", aliases=["O\u0308L"])
    new(yours, "zeta.json", aliases=["Ol"])
    reg = load(shipped, yours)

    assert list(reg.profiles) == ["alpha", "zeta"]
    assert [(error.id, error.key) for error in reg.errors[1:]] == [
        ("beta", "name"), ("gamma", "aliases[0]")]


def test_a_circled_digit_is_distinct_from_a_plain_digit(shipped, yours):
    new(shipped, "alpha.json", name="Temp1")
    new(yours, "beta.json", name="Temp\u2460")
    reg = load(shipped, yours)

    assert reg.errors == ()
    assert list(reg.profiles) == ["alpha", "beta"]


def test_a_letter_that_has_two_capitals_makes_one_name_with_them(shipped, yours):
    new(shipped, "alpha.json", name="Stra\u00dfe")
    new(yours, "beta.json", name="STRASSE")
    reg = load(shipped, yours)

    assert list(reg.profiles) == ["alpha"]
    assert told(reg) == [("beta.json", "name", "is what the app's own alpha.json goes by")]


def test_a_broken_file_of_the_app_takes_no_name_from_another_of_its_own(shipped):
    old(shipped, "alpha.json", flash_cmd=1)
    new(shipped, "beta.json", aliases=["alpha"])
    reg = load(shipped)

    assert list(reg.profiles) == ["beta"]
    assert reg.find("alpha") is reg.profiles["beta"]


def test_of_two_files_in_one_folder_the_first_keeps_the_name(shipped, yours):
    new(shipped, "alpha.json", aliases=["one"])
    new(shipped, "beta.json", aliases=["two", "One"])
    new(yours, "gamma.json", name="Mine")
    new(yours, "zeta.json", name="mine")
    new(yours, "mine.json", name="Another")
    reg = load(shipped, yours)

    assert list(reg.profiles) == ["alpha", "gamma"]
    assert told(reg) == [
        ("beta.json", "aliases[1]", "is what the app's own alpha.json goes by"),
        ("mine.json", "", "has the name of gamma.json. Give it another one"),
        ("zeta.json", "name", "is what gamma.json goes by")]


def test_a_file_that_was_refused_holds_no_name(shipped, yours):
    new(shipped, "alpha.json")
    new(yours, "beta.json", aliases=["free", "alpha"])
    new(yours, "gamma.json", aliases=["free"])
    reg = load(shipped, yours)

    assert list(reg.profiles) == ["alpha", "gamma"]


def test_an_empty_name_is_no_name(shipped):
    old(shipped, "alpha.json", id="", core_id="")
    old(shipped, "beta.json", id="")
    reg = load(shipped)

    assert list(reg.profiles) == ["alpha", "beta"]
    assert reg.find("") is None


# Folders and files that cannot be read.

def test_only_a_persons_folder_may_be_absent(shipped, tmp_path):
    new(shipped, "alpha.json")
    absent = tmp_path / "nowhere"

    assert load(shipped, absent).errors == ()
    assert load(shipped).errors == ()
    reg = load(absent, shipped)
    assert list(reg.profiles) == ["alpha"]
    assert [(error.file, error.key) for error in reg.errors] == [(absent, "")]
    assert reg.errors[0].problem.startswith("cannot be listed")


def test_a_folder_that_cannot_be_listed_is_told_and_the_other_is_read(shipped, tmp_path):
    new(shipped, "alpha.json")
    a_file = tmp_path / "a file"
    a_file.write_text("x", encoding="utf-8")

    for reg in (load(shipped, a_file), load(a_file, shipped)):
        assert list(reg.profiles) == ["alpha"]
        assert [(error.file, error.key) for error in reg.errors] == [(a_file, "")]
        assert reg.errors[0].problem.startswith("cannot be listed: ")


def test_a_file_is_read_up_to_one_mebibyte_and_as_utf_8(shipped):
    limit = 1024 * 1024
    (shipped / "at_the_limit.json").write_bytes('{"name": "Größe"}'.encode("utf-8").ljust(limit))
    (shipped / "marked.json").write_bytes(b'\xef\xbb\xbf{"name": "Marked"}')
    (shipped / "other_letters.json").write_bytes(f'{{"name": "{SECRET} \xfc"}}'.encode("latin-1"))
    (shipped / "over_it.json").write_bytes(b'{"name": "Over"}'.ljust(limit + 1))
    (shipped / "wide.json").write_bytes('{"name": "x"}'.encode("utf-16"))
    reg = load(shipped)

    assert {name: profile.name for name, profile in reg.profiles.items()} == {
        "at_the_limit": "Größe", "marked": "Marked"}
    assert told(reg) == [
        ("other_letters.json", "", "is not UTF-8 text"),
        ("over_it.json", "", "is larger than 1 MiB"), ("wide.json", "", "is not UTF-8 text")]


@pytest.mark.parametrize("keys", [
    {"name": "W\ud800"}, {"W\udc00": 1}, {"shape": 2, "id": "alpha", "name": "W\ud800"},
    {"default_variant": {"by_chip": {"\ud800": ""}}},
    {"resolver": "github_release", "resolver_params": {
        "chip_uf2_boards": {"emit": {"\ud800": 1}}}}])
def test_a_file_with_half_a_letter_is_refused_in_words_that_can_be_shown(shipped, keys):
    """JSON can write one of the two halves of a letter, and no page and no file can hold it."""
    old(shipped, "alpha.json", **keys)
    new(shipped, "beta.json", name="W\U0001f600")
    reg = load(shipped)

    assert list(reg.profiles) == ["beta"]
    assert told(reg) == [("alpha.json", "", "holds half of a letter, which UTF-8 cannot say")]
    assert reg.errors[0].words().encode("utf-8")


def test_a_file_that_is_gone_when_it_is_opened_is_told(shipped, monkeypatch):
    new(shipped, "alpha.json")
    listed = registry._files_in
    monkeypatch.setattr(registry, "_files_in",
                        lambda folder: [*listed(folder), folder / "gone.json"])
    reg = load(shipped)

    assert list(reg.profiles) == ["alpha"]
    assert [(error.file.name, error.key) for error in reg.errors] == [("gone.json", "")]
    assert reg.errors[0].problem.startswith("cannot be read: ")


@pytest.mark.parametrize("text", [
    '{"x": ' + "[" * 900 + "]" * 900 + "}", "[" * 100_000, "", "[]", '{"id": 1, "id": 2}',
    '{"boards": [{"flash_size": "' + "9" * 5_000 + 'MB"}]}'],
    ids=["deep", "deeper", "empty", "a list", "a key twice", "a long number"])
def test_no_file_ends_the_reading_of_the_others(shipped, text):
    (shipped / "alpha.json").write_text(text, encoding="utf-8")
    new(shipped, "beta.json")
    reg = load(shipped)

    assert list(reg.profiles) == ["beta"]
    assert [error.id for error in reg.errors] == ["alpha"]


def test_a_fault_of_the_code_is_not_taken_for_one_of_the_file(shipped, monkeypatch):
    new(shipped, "alpha.json")

    def fault(file):
        raise KeyError("a fault")

    monkeypatch.setattr(convert, "read", fault)
    with pytest.raises(KeyError):
        load(shipped)


# One reading in a run, which leaves nothing behind.

@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USERPROFILE", str(folder))
    registry.registry.cache_clear()
    yield folder
    registry.registry.cache_clear()


def test_a_persons_folder_is_named_and_not_made(home):
    assert registry.your_folder() == home / ".cyber-controller" / "firmware-profiles"
    assert os.listdir(home) == []


def test_a_persons_folder_follows_the_chosen_data_folder(data_root):
    assert registry.your_folder() == data_root / "firmware-profiles"
    assert not data_root.exists()


def test_the_registry_is_read_once_and_leaves_nothing_behind(home, monkeypatch, caplog):
    asked = []

    def counted(*folders: Path) -> Registry:
        asked.append(folders)
        return load(*folders)

    monkeypatch.setattr(registry, "load", counted)
    with caplog.at_level(logging.DEBUG):
        first = registry.registry()

    assert sorted(first.profiles) == STEMS
    assert registry.registry() is first
    assert asked == [(PROFILES_DIR, registry.your_folder())]
    assert os.listdir(home) == []
    assert caplog.records == []


def test_a_persons_file_is_in_the_registry(home):
    folder = registry.your_folder()
    folder.mkdir(parents=True)
    file = new(folder, "mine.json")
    before = file.read_bytes()
    reg = registry.registry()

    assert reg.find("mine").origin == "yours"
    assert len(reg.profiles) == len(STEMS) + 1
    assert (os.listdir(folder), file.read_bytes()) == (["mine.json"], before)


def test_two_readings_of_the_same_files_are_equal(the_apps_own):
    assert load(PROFILES_DIR) == the_apps_own


def test_nobody_can_change_what_was_read(the_apps_own):
    with pytest.raises(TypeError):
        the_apps_own.profiles["another"] = the_apps_own.profiles["marauder"]


def test_the_import_of_both_modules_brings_no_flash_code():
    """The flash code is to read this registry itself, so the import may not go in a circle."""
    done = subprocess.run(
        [sys.executable, "-B", "-c",
         "import sys\n"
         "import src.core.firmware.registry, src.core.firmware.convert\n"
         "print([name for name in ('src.core.flash_core', 'src.core.firmware.backends')"
         " if name in sys.modules])"],
        cwd=ROOT, capture_output=True, text=True, timeout=120)

    assert (done.returncode, done.stdout.strip()) == (0, "[]"), done.stderr
