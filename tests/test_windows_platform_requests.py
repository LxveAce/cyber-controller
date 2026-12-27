"""The Windows desktop can answer local questions even when WMI is down."""

import json
import platform
import subprocess
import sys

import pytest

pytest.importorskip("flask")

from src.core import diagnostics, redaction, self_update, tool_installer
from src.core.backends import sd_backend
from tests.test_web_refusals import BY_NAME, _desk
from tests.test_web_refusals import _isolated as _isolated
from tests.test_web_refusals import guarded as guarded

_DRIVES = sd_backend.detect_sd_cards


@pytest.mark.skipif(sys.platform != "win32", reason="Windows version fallback")
@pytest.mark.parametrize("question", ["update", "drives", "tools", "report"])
def test_desktop_needs_no_version_command(tmp_path, monkeypatch, question):
    def unavailable(*args):
        raise OSError("WMI unavailable")

    def no_process(*args, **kwargs):
        pytest.fail("A platform lookup started a process")

    monkeypatch.setattr(platform, "_wmi_query", unavailable, raising=False)
    monkeypatch.setattr(platform, "_uname_cache", None, raising=False)
    monkeypatch.setattr(platform, "_platform_cache", {}, raising=False)
    monkeypatch.setattr(subprocess.Popen, "__init__", no_process)
    with _desk(tmp_path, monkeypatch) as desk:
        if question == "update":
            monkeypatch.setattr(self_update, "installed_kind", lambda: "onefile")
            monkeypatch.setattr(self_update, "kept_copy_path", lambda: str(tmp_path / "absent"))
            answer = desk.ask(BY_NAME["update_install_state"], status=200)
            assert json.loads(answer["body"])["build"] == "onefile"
        elif question == "drives":
            card = dict(device="test", name="card", bus="USB", size=512, removable=True, identity="a")
            monkeypatch.setattr(sd_backend, "_detect_sd_windows", lambda on_line: [card])
            monkeypatch.setattr(sd_backend, "_detect_sd_linux", lambda on_line: pytest.fail("Linux"))
            monkeypatch.setattr(sd_backend, "_detect_sd_macos", lambda on_line: pytest.fail("macOS"))
            monkeypatch.setattr(sd_backend, "detect_sd_cards", _DRIVES)
            answer = desk.ask(BY_NAME["api_sd_drives"], status=200)
            assert json.loads(answer["body"])["drives"][0]["device"] == "test"
        elif question == "tools":
            monkeypatch.setattr("src.core.crack_pipeline.detect_tools", dict)
            monkeypatch.setattr("src.core.tool_bundle.list_packs", list)
            monkeypatch.setattr("src.core.defender.pua_protection_on", lambda: None)
            monkeypatch.setattr(tool_installer, "installed_tools", dict)
            monkeypatch.setattr(tool_installer.shutil, "which", lambda tool: None)
            answer = desk.ask(BY_NAME["api_crack_tools"], status=200)
            tools = json.loads(answer["body"])["availability"]
            assert tools and all(not tool["present"] for tool in tools)
        else:
            report = diagnostics.build_report("", facts={}, logs="none", known=redaction.Known())
            assert "platform: Windows-" in report.text
