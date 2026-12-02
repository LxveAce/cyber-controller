"""Runner notices name the program a person started."""

from src.core import tool_process
from src.core.backends import adb_backend, rtl8720_backend


def test_installer_is_named_as_itself(monkeypatch):
    seen = []
    lines = []

    def run(argv, on_line, **options):
        seen.append(options["name"])
        return tool_process.TIMED_OUT

    monkeypatch.setattr(adb_backend.tool_process, "run", run)
    adb_backend._run_adb(["C:/tools/rayhunter-installer.exe"], lines.append)
    assert seen == ["rayhunter-installer.exe"]
    assert "[error] rayhunter-installer.exe timed out" in lines


def test_python_tool_is_named_as_its_script(monkeypatch):
    seen = []

    def run(argv, on_line, **options):
        seen.append(options["name"])
        return tool_process.TIMED_OUT

    monkeypatch.setattr(rtl8720_backend.tool_process, "run", run)
    rtl8720_backend._run_stream(["C:/Python/python.exe", "C:/tools/rtltool.py"],
                                lambda line: None, timeout=9)
    assert seen == ["rtltool.py"]
