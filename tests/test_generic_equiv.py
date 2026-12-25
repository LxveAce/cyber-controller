"""_equiv_cases.json records the answers of the classes the JSON profiles replaced.
They were captured once. Regenerating them from the profiles would hide regressions.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

flash_core = pytest.importorskip("src.core.flash_core")

_HERE = Path(__file__).resolve().parent
PROFILES_DIR = _HERE.parents[0] / "src" / "config" / "profiles"
CASES = json.loads((_HERE / "_equiv_cases.json").read_text(encoding="utf-8"))
CHIPS = ["esp32", "esp32s2", "esp32s3", "esp32c3", "esp32c6", "esp32c5"]


def _support_keys(profile, chip):
    try:
        files = profile.support_files(chip, "CACHE", lambda *a, **k: None)
    except Exception as exc:  # Unsupported chips can raise different recorded errors.
        return {"error": type(exc).__name__}
    return None if files is None else sorted(files)


@pytest.fixture
def no_older_class(monkeypatch):
    def forbidden(self, *args, **kwargs):
        pytest.fail(f"Constructed {type(self).__name__}")

    pending = flash_core.FirmwareProfile.__subclasses__()
    while pending:
        cls = pending.pop()
        pending.extend(cls.__subclasses__())
        if cls is not flash_core.GenericProfile:
            monkeypatch.setattr(cls, "__init__", forbidden)


@pytest.mark.usefixtures("no_older_class")
@pytest.mark.parametrize("pid", sorted(CASES))
def test_the_profile_answers_as_recorded(pid, monkeypatch):
    case = CASES[pid]
    expected = case["expected"]
    tag, raw = case["tag"], case["assets"]
    monkeypatch.setattr(flash_core, "_github_latest", lambda url: (tag, [dict(a) for a in raw]))
    monkeypatch.setattr(flash_core, "download_to", lambda url, c, n, o: f"<f:{n}>")
    monkeypatch.setattr(flash_core, "verify_sha256", lambda path, expected, on_line: None)

    cfg = json.loads((PROFILES_DIR / case["json_file"]).read_text(encoding="utf-8"))
    profile = flash_core.GenericProfile(cfg)
    assert profile.id == expected["id"]
    assert profile.image_model == expected["image_model"]
    assert profile.supports_suicide is expected["supports_suicide"]
    assert profile.danger == expected["danger"]

    release_tag, assets = profile.latest_release()
    assert release_tag == expected["tag"]
    assert assets == expected["assets"]

    builds = {a["name"]: a for a in expected["assets"]}
    for chip in CHIPS:
        answer = expected["chips"][chip]
        variants = [builds[name] for name in answer["variants"]]
        name = answer["default"]
        default = None if name is None else builds[name]
        assert profile.app_offset(chip) == answer["app_offset"], chip
        assert profile.variants_for_chip(assets, chip) == variants, chip
        assert profile.default_variant(assets, chip) == default, chip
        assert _support_keys(profile, chip) == answer["support"], chip


def test_each_case_is_complete():
    assert len(CASES) == 18
    for pid, case in CASES.items():
        assert case.keys() == {"assets", "json_file", "tag", "expected"}, pid
        expected = case["expected"]
        assert expected.keys() == {
            "id", "image_model", "supports_suicide", "danger", "tag", "assets", "chips"
        }, pid
        assert expected["id"] == pid
        names = {a["name"] for a in expected["assets"]}
        assert len(names) == len(expected["assets"]), pid
        assert expected["chips"].keys() == set(CHIPS), pid
        for chip, answer in expected["chips"].items():
            assert answer.keys() == {"app_offset", "variants", "default", "support"}, (pid, chip)
            assert isinstance(answer["variants"], list), (pid, chip)
            assert set(answer["variants"]) <= names, (pid, chip)
            assert answer["default"] is None or answer["default"] in names, (pid, chip)
            support = answer["support"]
            if isinstance(support, dict):
                assert support.keys() == {"error"}, (pid, chip)
                assert isinstance(support["error"], str), (pid, chip)
            elif support is not None:
                assert isinstance(support, list), (pid, chip)
                assert all(isinstance(offset, str) for offset in support), (pid, chip)
                assert support == sorted(support), (pid, chip)
