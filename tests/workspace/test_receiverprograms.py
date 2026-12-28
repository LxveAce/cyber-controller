import json
import os
import secrets
import stat
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pytest

from src.core import tool_process
from src.core.sdr import programs
from src.ui.web import gate_api, native_bridge
from tests.receiver_binary import binary
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import factory, sign_in


def test_missing_override_never_tries_another_copy(tmp_path, monkeypatch):
    path = binary(tmp_path)
    monkeypatch.setattr(programs.shutil, "which", lambda _: str(path))
    capture = Mock(return_value=tool_process.CaptureResult(1, "", "Usage: rtl_test", True))
    monkeypatch.setattr(tool_process, "capture", capture)
    assert programs.find("rtl_test", tmp_path / "missing" / path.name) is None
    capture.assert_not_called()
    assert programs.find("rtl_test", "").path == str(path)


@contextmanager
def opened(tmp_path):
    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        factory() as app,
        patch.object(programs, "_automatic", return_value=()),
        patch.object(tool_process, "capture", return_value=tool_process.CaptureResult(
            1, "", "Usage: rtl_test", True)) as probe,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        field = app.extensions["cc_field"]
        field.audit = Mock()
        client, _ = sign_in(app)
        yield Bench(client, "receivers"), field, probe, binary(tmp_path)


@pytest.fixture
def desk(tmp_path):
    with opened(tmp_path) as state:
        yield state


def test_save_clear(desk):
    bench, field, probe, path = desk
    for action in ("receivers.save", "receivers.clear"):
        assert action not in bench.snapshot()["disabled"]
    inspected = bench.send("receivers.inspect", name="rtl_test", path=f'"{path}"')
    assert inspected.state == "done", inspected
    offer = inspected.result["save"]
    review = bench.send(offer, confirm=False)
    assert review.status == 428, review
    assert str(path) in review.review and "permissions" in review.review
    probe.assert_not_called()
    saved = bench.send(offer)
    assert saved.state == "done", saved
    probe.assert_called_once()
    assert field.load_settings()["sdr"]["program_paths"]["rtl_test"] == str(path)
    listing = bench.send("receivers.programs")
    row = next(r for r in listing.result["rows"] if r["id"] == "rtl_test")
    cleared = bench.send(row["clear"])
    assert cleared.state == "done" and "automatic" in cleared.review
    assert not field.load_settings()["sdr"]["program_paths"]["rtl_test"]
    probe.assert_called_once()


def test_passive_lookup_and_legacy_access(desk):
    bench, field, probe, path = desk
    with patch.object(programs, "_automatic", side_effect=lambda name: (path,) if name == "rtl_test" else ()):
        rows = bench.send("receivers.programs").result["rows"]
        assert next(r for r in rows if r["id"] == "rtl_test")["location"] == str(path)
        assert next(r for r in rows if r["id"] == "rtl_fm")["location"] == "No program found"
    url = "/api/sdr/programs"
    field.patch_settings({"sdr": {"program_paths": {"rtl_test": str(path)}}})
    row = next(r for r in bench.client.get(url).json["rows"] if r["name"] == "rtl_test")
    assert row["path"] == str(path) and "Found" in row["status"]
    with patch.object(gate_api, "state", return_value={"locked": True}), patch.object(
        programs, "inspect", side_effect=AssertionError
    ):
        assert not bench.client.get(url).json["local"]
        assert bench.client.post(url, headers={"X-CSRF-Token": bench.csrf},
                                 json={"name": "rtl_test", "path": ""}).status_code == 403
    probe.assert_not_called()


def test_package_update_is_allowed_but_a_concurrent_choice_wins(desk):
    bench, field, probe, path = desk
    offer = bench.send("receivers.inspect", name="rtl_test", path=str(path)).result["save"]
    path.write_bytes(path.read_bytes() + b"updated")
    assert bench.send(offer).state == "done"
    choice = bench.send("receivers.inspect", name="rtl_test", path=str(path)).result["save"]

    def during_probe(*args, **kwargs):
        field.patch_settings({"sdr": {"program_paths": {"rtl_test": "new choice"}}})
        return tool_process.CaptureResult(1, "", "Usage: rtl_test", True)

    probe.side_effect = during_probe
    assert bench.send(choice).state == "refused"
    assert field.load_settings()["sdr"]["program_paths"]["rtl_test"] == "new choice"


def test_invalid_paths_and_legacy_post(desk):
    bench, _, probe, path = desk
    assert native_bridge.is_known_kind("receiver_program")
    for value in ("rtl_test", str(path.parent), str(path) + " --flag", str(path.with_suffix(".lnk")),
                  str(path.with_name("rtl_fm.exe")), "//server/share/" + path.name):
        with pytest.raises((ValueError, OSError)):
            programs.verify(value, "rtl_test")
    path.write_bytes(b"#!/bin/sh\n")
    assert bench.send("receivers.inspect", name="rtl_test", path=str(path)).state == "refused"
    response = bench.client.post("/api/sdr/programs", json={"name": "rtl_test", "path": str(path)},
                                 headers={"X-CSRF-Token": bench.csrf})
    assert response.status_code == 400
    probe.assert_not_called()


def test_follow_local_link_but_never_stat_a_share(tmp_path, monkeypatch):
    target = binary(tmp_path / "installed")
    alias = tmp_path / target.name
    lstat = Path.lstat
    seen = []

    def stat_link(path):
        seen.append(path)
        if path == alias:
            return os.stat_result((stat.S_IFLNK,) + (0,) * 9)
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", stat_link)
    monkeypatch.setattr(os, "readlink", lambda _: str(target))
    assert programs.inspect(alias, "rtl_test") == alias
    monkeypatch.setattr(programs, "_local_disk", lambda path, _: path != target.parent)
    seen.clear()
    with pytest.raises(ValueError):
        programs.inspect(alias, "rtl_test")
    assert target.parent not in seen


def test_previous_choice_survives_failure_and_missing_file_can_be_cleared(desk):
    bench, field, probe, path = desk
    other = path.parent / "gone" / path.name
    field.patch_settings({"sdr": {"program_paths": {"rtl_test": str(other), "rtl_fm": "keep"}}})
    offer = bench.send("receivers.inspect", name="rtl_test", path=str(path)).result["save"]
    before = bench.send(offer, confirm=False)
    assert str(other) in before.review and str(path) in before.review
    assert "Running receivers" in before.review
    probe.return_value = tool_process.CaptureResult(1, "", "wrong program", True)
    failed = bench.send(offer)
    assert failed.state == "refused" and str(path) not in failed.reason
    assert field.load_settings()["sdr"]["program_paths"]["rtl_test"] == str(other)
    row = next(r for r in bench.send("receivers.programs").result["rows"] if r["id"] == "rtl_test")
    assert "Missing" in row["nextStart"] and "blocked" in row["nextStart"]
    with patch("src.config.settings.last_change_written", return_value=False):
        answer = bench.send(row["clear"])
        assert "session only" in answer.result
    assert field.load_settings()["sdr"]["program_paths"]["rtl_fm"] == "keep"
    assert bench.send(offer).state == "refused"
    probe.assert_called_once()


def test_review_is_scoped_and_confirmation_rechecks_file(desk):
    bench, field, probe, path = desk
    inspected = bench.send("receivers.inspect", name="rtl_test", path=str(path))
    assert str(path) not in str(inspected.result)
    offer = inspected.result["save"]
    assert Bench(bench.client, "receivers").send(offer).state == "refused"
    assert bench.send("receivers.clear", **offer["fixed"]).state == "refused"
    assert bench.send(offer, confirm=False).status == 428
    path.write_bytes(b"#!script")
    assert bench.send(offer).state == "refused"
    assert str(path) not in str(field.audit.call_args_list)
    probe.assert_not_called()


def test_viewers_cannot_inspect_or_see_locations(desk):
    bench, field, probe, path = desk
    field.patch_settings({"sdr": {"program_paths": {"rtl_test": str(path)}}})
    with patch.object(gate_api, "made_here", return_value=False), patch.object(
        programs, "inspect", side_effect=AssertionError
    ):
        available = {row["id"] for row in bench.snapshot()["commands"]}
        assert not available.intersection({"receivers.save", "receivers.inspect", "receivers.clear"})
        assert str(path) not in str(bench.send("receivers.programs").result)
    probe.assert_not_called()


if __name__ == "__main__":
    with TemporaryDirectory() as folder, opened(Path(folder)) as (bench, field, probe, path):
        for line in sys.stdin:
            message = json.loads(line)
            if "tell" in message:
                bench.client.application.extensions["cc_workspace_host"] = message["tell"]
                print(json.dumps({"path": str(path)}), flush=True)
                continue
            message["data"] = message.pop("body")
            response = bench.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
