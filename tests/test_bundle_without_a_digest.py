import json
from unittest.mock import Mock

import pytest

from src.core import flash_core, tool_process


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    (tmp_path / "mine.bin").write_bytes(b"image")
    manifest = {"files": [{"file": "mine.bin", "offset": 0}]}
    (tmp_path / "bundle.json").write_text(json.dumps(manifest), encoding="utf-8")
    run = Mock(return_value=0)
    monkeypatch.setattr(flash_core, "_run_stream", run)
    return str(tmp_path), run


def test_no_profile_requires_a_digest(bundle):
    path, run = bundle
    lines = []
    mark = tool_process._write_mark("bundle", lambda: True)

    result = flash_core.flash_suicide("PORTX", "esp32", path, lines.append, mark=mark)

    assert result == 2
    assert any("[error]" in line and "'mine.bin' has NO sha256" in line for line in lines)
    run.assert_not_called()


def test_custom_profile_warns_and_writes_once(bundle):
    path, run = bundle
    lines = []
    mark = tool_process._write_mark("bundle", lambda: True)
    profile = flash_core.get_profile("custom")
    assert not profile.supports_suicide

    result = flash_core.flash_suicide("PORTX", "esp32", path, lines.append,
                                      profile=profile, mark=mark)

    assert result == 0
    assert any("[WARNING]" in line and "'mine.bin' has no sha256" in line for line in lines)
    run.assert_called_once()
