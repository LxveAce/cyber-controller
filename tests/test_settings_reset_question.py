"""Keep the reset question in step with saved secret and location fields."""

import ast
import json
import re
from pathlib import Path

import pytest
from reform_views import scripts

from src.config import settings
from src.ui.web.workspace.handlers.reset_settings import REVIEW

SRC = Path(__file__).resolve().parents[1] / "src"
PRIVATE_NAME = re.compile(
    r"(?:^|_)(?:token|key|password|secret|path|folder|address|url|dir)"
    r"(?:_|$)"
)
QUESTION_WORDS = {
    "uploads.wigle_token": "WiGLE token",
    "uploads.wdgwars_token": "WDG Wars token",
    "uploads.wardrift_key": "Wardrift key",
    "gps.gpsd_host": "GPS service address",
    "hostradio.tshark_path": "tshark program",
    "sdr.program_paths": "SDR program paths",
    "aircraft.json_dir": "Aircraft decoder folder",
    "quartermaster.folder": "handheld log import folder",
    "ruview.url": "RuView address",
    "ruview.token": "RuView token",
    "recon.nmap_path": "Nmap path",
    "vault.dir": "vault location",
    "bluejammer.control_map_path": "BlueJammer control-map path",
}
EXTRA_READ_FIELDS = {"interface.reduced_motion", "ble_history.mode", "ble_history.plaintext_ack",
                     "quartermaster.folder", "vault.dir"}


def _call_name(node):
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)


def _literal(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _fields_in_literal(node):
    if not isinstance(node, ast.Dict):
        return set()
    fields = set()
    for section, values in zip(node.keys, node.values):
        section_name = _literal(section)
        if section_name and isinstance(values, ast.Dict):
            fields.update(f"{section_name}.{name}" for key in values.keys
                          if (name := _literal(key)))
        elif section_name:
            fields.add(section_name)
    return fields


def _extra_fields_saved_in_source():
    fields = set(EXTRA_READ_FIELDS)
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        constants = {target.id: _literal(node.value)
                     for node in tree.body if isinstance(node, ast.Assign)
                     for target in node.targets if isinstance(target, ast.Name)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _call_name(node.func) in {
                "patch_settings", "save_settings"
            }:
                if node.args:
                    fields.update(_fields_in_literal(node.args[0]))
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls = [part for part in ast.walk(node) if isinstance(part, ast.Call)]
            saved = {call.args[0].id for call in calls if _call_name(call.func) == "save_settings"
                     and call.args and isinstance(call.args[0], ast.Name)}
            loaded = {target.id for part in ast.walk(node) if isinstance(part, ast.Assign)
                      and isinstance(part.value, ast.Call)
                      and _call_name(part.value.func) == "load_settings"
                      for target in part.targets if isinstance(target, ast.Name)}
            tracked = saved & loaded
            if not tracked:
                continue
            for part in ast.walk(node):
                if not isinstance(part, ast.Subscript) or not isinstance(part.ctx, ast.Store):
                    continue
                key = _literal(part.slice)
                value = part.value
                if isinstance(value, ast.Name) and value.id in tracked and key:
                    fields.add(key)
                elif (isinstance(value, ast.Subscript) and isinstance(value.value, ast.Name)
                      and value.value.id in tracked and key):
                    section = _literal(value.slice)
                    if section:
                        fields.add(f"{section}.{key}")
                elif (isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute)
                      and isinstance(value.func.value, ast.Name) and value.func.value.id in tracked
                      and value.func.attr == "setdefault" and value.args and key):
                    section = _literal(value.args[0]) or constants.get(
                        getattr(value.args[0], "id", None)
                    )
                    if section:
                        fields.add(f"{section}.{key}")
    return fields


def _question():
    source = scripts()["views/settings.js"]
    reset = source[source.index('getElementById("set-reset")'):]
    match = re.search(r'window\.confirm\(("[^"\n]+")\)', reset)
    assert match, "Find the reset question in views/settings.js"
    return json.loads(match.group(1))


def test_both_reset_questions_cover_each_section_on_the_correct_side():
    assert _question() == REVIEW
    kept, reset = REVIEW.split("\n\n", 1)
    keep_words = {
        "_disclaimer_ack": "disclaimer acknowledgement",
        "lora": "LoRa names and node ID",
        "ruview": "RuView address and RuView token",
        "scanners": "scanner boards",
        "sdr": "receiver corrections",
        "uploads": "Wardrift key and reporting identity",
    }
    reset_words = {
        "_interface_mode_ack": "mode acknowledgement",
        "aircraft": "Aircraft decoder folder",
        "alerts": "alert sounds",
        "drive": "drive ignore list",
        "flash": "flash",
        "gps": "GPS service address",
        "hostradio": "tshark program",
        "interface": "display",
        "listen": "listening",
        "lora": "LoRa country, networks and sending",
        "safety": "safety switches",
        "scanners": "scanner country and bands",
        "sdr": "SDR program paths",
        "security": "encryption for new macros",
        "serial": "serial",
        "updates": "Update checks turn on",
        "uploads": "Automatic uploads turn off",
    }
    for keep, words, paragraph in ((True, keep_words, kept), (False, reset_words, reset)):
        assert set(words) == {row.section or row.key for row in settings.SETTINGS
                              if row.keep_on_reset == keep}
        missing = [label for label in words.values() if label not in paragraph]
        assert not missing
    for label in ("LoRa transmit power", "this computer's Wi-Fi and Bluetooth scan switches",
                  "aircraft source and range", "Confirm dangerous commands",
                  "Suppress all safety warnings", "Connect boards when they arrive",
                  "Identify boards as soon as they connect", "Encrypt saved macros"):
        assert label in reset and label not in kept


def _check_question(defaults, extra, question):
    fields = {f"{section}.{key}" for section, values in defaults.items()
              if isinstance(values, dict) for key in values}
    fields.update(section for section, value in defaults.items() if not isinstance(value, dict))
    fields.update(extra)
    for field in sorted(fields):
        if PRIVATE_NAME.search(field.rsplit(".", 1)[-1]):
            assert field in QUESTION_WORDS, (
                f"Name {field} in the reset question in views/settings.js and add its row")
    for field, words in QUESTION_WORDS.items():
        assert field in fields, f"The reset question table has no saved field {field}"
        assert words in question, f"Name {field} as {words} in the reset question in views/settings.js"


def test_reset_question_covers_saved_secret_and_location_fields():
    defaults = settings._defaults_copy()
    extra = _extra_fields_saved_in_source()
    question = _question()
    synthetic = {**defaults, "uploads": {**defaults["uploads"], "synthetic_token": ""}}
    with pytest.raises(AssertionError, match="Name uploads.synthetic_token"):
        _check_question(synthetic, extra, question)
    with pytest.raises(AssertionError, match="Name future_api_key"):
        _check_question({**defaults, "future_api_key": ""}, extra, question)
    with pytest.raises(AssertionError, match="Name future.api_key"):
        _check_question(defaults, extra | {"future.api_key"}, question)
    with pytest.raises(AssertionError, match="Name uploads.wigle_token as WiGLE token"):
        _check_question(defaults, extra, question.replace("WiGLE token", ""))
    _check_question(defaults, extra, question)
