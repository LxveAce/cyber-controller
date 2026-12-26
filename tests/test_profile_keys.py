"""An unread key can leave a resolver unable to find a file without raising an error. Check keys
against KEYS_READ at each level of the profile. No network, tools or devices are needed.
"""
from __future__ import annotations

import ast
import copy
import re
from functools import cache
from pathlib import Path
from types import MappingProxyType

import pytest
from conftest import PROFILES_DIR

from src.core import profile_loader
from src.core.profile_loader import FOR_PEOPLE, KEYS_READ

SRC = Path(__file__).resolve().parent.parent / "src"
THE_SEVEN = ("catsniffer", "mayhem", "nrf802154_sniffer", "rnode_nrf", "sniffle", "whad_butterfly",
             "zstack_coordinator")
#: The places inside ``resolver_params`` that the table holds.
UNDER_THE_RESOLVER = ("asset_match", "emit", "chip_map", "per_board_zip", "chip_zip_boards",
                      "chip_uf2_boards")

#: Keys of the shipped profiles that nothing reads, as (profile, place, key). They are for later.
#: An entry whose key is gone fails, so the list only shrinks.
NOT_READ_YET = {
    ("bluejammer_bw16", "profile", "control"),
    *{(pid, "pinned_release", "verify_sha256")
      for pid in ("ble_collector", "bluejammer_bw16", "bluejammer_esp32", "bluestress",
                  "drone_mesh_mapper", "esp32_wardriver", "esp32_wifi_pentest", "hydra32",
                  "nrf_bluenullifier2", "rtl8720")},
    ("esp32_div", "support_files", "bootloader_offset_rule"),
    ("marauder", "support_files", "bootloader_offset_rule"),
    ("meshtastic", "chip_uf2_boards", "backend"),
    ("meshtastic", "chip_uf2_boards", "emit"),
}


def places(profile: dict) -> list:
    """Each place of *profile* that the table holds, with what stands there: the profile, its
    ``resolver_params`` named after its resolver, the places inside that, each asset of a pinned
    release, and three blocks of the profile's own."""
    params, resolver = profile.get("resolver_params"), profile.get("resolver")
    found = [("profile", profile), (resolver, params)]
    if isinstance(params, dict):
        found += [(name, params.get(name)) for name in UNDER_THE_RESOLVER]
        if resolver == "pinned_release":
            found += [("pinned asset", asset) for asset in params.get("assets") or []]
    found += [(name, profile.get(name))
              for name in ("support_files", "default_variant", "nrf_dfu_pkg_generate")]
    return [(place, there) for place, there in found if isinstance(there, dict)]


def keys_not_read(pid: str, profile: dict) -> set:
    return {(pid, place, key) for place, there in places(profile) for key in there
            if key not in KEYS_READ.get(place, frozenset()) and key not in FOR_PEOPLE}


def shipped() -> dict:
    return {path.stem: profile_loader.load_rich(path)
            for path in sorted(PROFILES_DIR.glob("*.json"))}


def not_read(profiles: dict) -> set:
    return {entry for pid, profile in profiles.items() for entry in keys_not_read(pid, profile)}


def stale(listed: set, profiles: dict) -> set:
    """Find obsolete exceptions for keys that now have readers."""
    return listed - not_read(profiles)


def test_every_key_of_a_shipped_profile_is_read_by_the_code():
    assert not_read(shipped()) - NOT_READ_YET == set()


def test_the_seven_profiles_of_the_other_tools_have_no_key_that_nothing_reads():
    profiles = shipped()

    assert not_read({pid: profiles[pid] for pid in THE_SEVEN}) == set()
    assert {entry for entry in NOT_READ_YET if entry[0] in THE_SEVEN} == set()


def test_a_key_listed_as_read_by_nothing_is_still_in_its_profile():
    assert stale(NOT_READ_YET, shipped()) == set()


def test_an_entry_whose_key_is_gone_is_found():
    gone = ("rtl8720", "pinned_release", "verify_sha256")
    profiles = shipped()
    del profiles["rtl8720"]["resolver_params"]["verify_sha256"]

    assert stale(NOT_READ_YET, profiles) == {gone}


@pytest.mark.parametrize("pid", THE_SEVEN)
@pytest.mark.parametrize("where", ["profile", "resolver_params", "asset_match", "chip_map"])
def test_a_key_no_code_reads_is_found_also_in_one_of_the_seven(pid, where):
    profile = copy.deepcopy(shipped()[pid])
    params = profile["resolver_params"]
    place = {"profile": profile, "resolver_params": params}.get(where)
    if place is None:
        there = params.get(where)
        place = params[where] = there if isinstance(there, dict) else {}
    place["flash_cmd"] = "a word for nobody"
    named = profile["resolver"] if where == "resolver_params" else where

    assert (pid, named, "flash_cmd") in keys_not_read(pid, profile)


def test_a_key_for_people_is_read_by_nobody_and_is_found_nowhere():
    profile = {"id": "fw", "resolver": "github_release", "note": "n", "description": "d",
               "resolver_params": {"api_url": "u", "note": "n", "chip_map": {"name": "n"}}}

    assert keys_not_read("fw", profile) == set()


@cache
def the_source_but_the_table() -> str:
    """Every Python file of ``src``, with the lines of the table itself left out."""
    texts = []
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if path.name == "profile_loader.py" and path.parent.name == "core":
            table = next(node for node in ast.parse(text).body
                         if isinstance(node, ast.AnnAssign) and node.target.id == "KEYS_READ")
            lines = text.splitlines()
            text = "\n".join(lines[:table.lineno - 1] + lines[table.end_lineno:])
        texts.append(text)
    return "\n".join(texts)


def test_every_key_the_table_holds_is_named_in_the_code_outside_it():
    source = the_source_but_the_table()
    named = {key for keys in KEYS_READ.values() for key in keys
             if re.search(rf"[\"']{re.escape(key)}[\"']", source)}

    assert {key for keys in KEYS_READ.values() for key in keys} - named == set()


#: The functions of ``src.core`` that read each place of a profile the table holds, by module
#: and name. The profile itself is read all over the app, so its keys are looked for in all of
#: ``src`` above. The app's check of a profile is no reader: it reads what it checks.
READERS = {
    "github_release": ("flash_core._resolve_github", "flash_core._expand_per_board_zip",
                       "flash_core._expand_chip_zip_boards", "flash_core._expand_chip_uf2_boards",
                       "flash_engine.FlashEngine._flash_esptool",
                       "flash_badges._source_only_reason"),
    "pinned_release": ("flash_core._resolve_pinned", "flash_core._pinned_url"),
    "asset_match": ("flash_core._resolve_github",),
    "emit": ("flash_core._resolve_github", "flash_core._emit_label"),
    "chip_map": ("flash_core._chip_from_spec",),
    "per_board_zip": ("flash_core._expand_per_board_zip",),
    "chip_zip_boards": ("flash_core._expand_chip_zip_boards",),
    "chip_uf2_boards": ("flash_core._expand_chip_uf2_boards",),
    "pinned asset": ("flash_core._resolve_pinned",),
    "support_files": ("flash_core.GenericProfile.support_files", "flash_core._tree_url",
                      "flash_core._fetch_tree",
                      "flash_core.GenericProfile._every_board_pins_its_boot_files"),
    "default_variant": ("flash_core.GenericProfile.default_variant",),
    "nrf_dfu_pkg_generate": ("flash_engine.FlashEngine._nrf_dfu_pkg_from_hex",),
}


@cache
def functions_of_the_core() -> MappingProxyType:
    """The source of each function of ``src.core``, by module and name."""
    found = {}

    def walk(node, module, prefix, text):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.ClassDef)):
                name = f"{prefix}{child.name}"
                if isinstance(child, ast.FunctionDef):
                    found[f"{module}.{name}"] = ast.get_source_segment(text, child)
                walk(child, module, f"{name}.", text)

    for path in sorted((SRC / "core").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        walk(ast.parse(text), path.stem, "", text)
    return MappingProxyType(found)


def quoted(key: str, text: str) -> bool:
    return re.search(rf"[\"']{re.escape(key)}[\"']", text) is not None


def test_every_place_but_the_profile_has_its_readers():
    functions = functions_of_the_core()

    assert set(READERS) == set(KEYS_READ) - {"profile"}
    assert {name for names in READERS.values() for name in names} - set(functions) == set()


def test_every_key_the_table_holds_at_a_place_is_named_where_that_place_is_read():
    """A word the app quotes elsewhere, such as "label" or "offset", is not read at a place
    whose readers do not name it."""
    functions = functions_of_the_core()
    unread = {(place, key) for place, names in READERS.items() for key in KEYS_READ[place]
              if not any(quoted(key, functions[name]) for name in names)}

    assert unread == set()


def test_the_table_is_left_out_of_what_is_searched():
    assert "KEYS_READ: dict" not in the_source_but_the_table()
    assert "def why_no_file" in the_source_but_the_table()
