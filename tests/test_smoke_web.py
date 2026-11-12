"""scripts/smoke_web.py against a stand-in for the built app: it passes a build that serves, and
it fails each build that does not, for the right reason."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKE = [sys.executable, str(ROOT / "tests" / "smoke_fake_app.py")]


def _load():
    spec = importlib.util.spec_from_file_location("smoke_web", ROOT / "scripts" / "smoke_web.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


smoke_web = _load()


def run(monkeypatch, wrong="", **options):
    monkeypatch.setenv("SMOKE_FAKE", wrong)
    return smoke_web.smoke(FAKE, "2.1.0-beta.1", **options)


def test_a_build_that_serves_passes_with_all_six_probes(monkeypatch):
    report = run(monkeypatch)

    assert report["ok"] is True and report["problems"] == []
    assert [(probe["path"], probe["status"]) for probe in report["probes"]] == [
        ("/reform", 200), ("/static/reform.js", 200), ("/static/reform.css", 200),
        ("/static/vendor/socket.io.min.js", 200), ("/api/version", 200),
        ("/reform without credentials", 401)]
    assert report["probes"][4]["version"] == "2.1.0-beta.1"
    assert report["address"].startswith("http://127.0.0.1:")
    assert report["exit_code"] is not None, "the app was stopped"


@pytest.mark.parametrize("wrong, said", [
    ("version", "/api/version says '0.0.0'"),
    ("missing", "/static/reform.css answered 404"),
    ("open", "without credentials answered 200, not 401"),
    ("error", "the app's log has 1 error line(s)"),
    ("dies", "the app ended with exit code 3 before it served"),
])
def test_a_build_that_is_wrong_fails_for_that_reason(monkeypatch, wrong, said):
    report = run(monkeypatch, wrong)

    assert report["ok"] is False
    assert any(said in problem for problem in report["problems"]), report["problems"]


def test_a_build_that_never_serves_fails_when_the_wait_is_over(monkeypatch):
    report = run(monkeypatch, "silent", wait=1.0)

    assert report["ok"] is False and report["address"] is None
    assert any("did not name an address within 1 seconds" in p for p in report["problems"])
    assert report["exit_code"] is not None, "it was stopped all the same"


def test_the_command_line_writes_the_report_and_returns_the_verdict(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("SMOKE_FAKE", "")
    out = tmp_path / "report.json"

    code = smoke_web.main([FAKE[0], "--app-arg", FAKE[1], "--expect-version", "2.1.0-beta.1",
                           "--out", str(out)])

    assert code == 0 and json.loads(out.read_text(encoding="utf-8"))["ok"] is True
    assert "smoke OK" in capsys.readouterr().out

    monkeypatch.setenv("SMOKE_FAKE", "version")
    assert smoke_web.main([FAKE[0], "--app-arg", FAKE[1], "--expect-version", "2.1.0-beta.1"]) == 1
    assert "SMOKE FAIL: /api/version says" in capsys.readouterr().out


def test_the_app_is_given_a_home_of_its_own_and_none_of_this_sessions_settings(monkeypatch):
    # The stand-in asserts that its home is the folder it was started in. A CC_ variable of the
    # session running the smoke must not reach the app either.
    monkeypatch.setenv("CC_GATE_CONFIG", "C:/somewhere/real/gate.json")
    report = run(monkeypatch)

    assert report["ok"] is True
