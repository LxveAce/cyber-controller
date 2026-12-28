import json
import secrets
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
    monkeypatch.setattr(programs, "_automatic", lambda _: (path,))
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


def test_automatic_candidates_pass_the_same_check_on_display_and_start(desk):
    _, _, probe, path = desk
    path.write_bytes(b"#!wrapper")
    with patch.object(programs, "_automatic", return_value=(path,)):
        rows = {name: candidate for name, _, candidate, _ in programs.locations({})}
        assert rows["rtl_test"] == str(path)
        probe.assert_not_called()
        assert programs.find("rtl_test", "").path == rows["rtl_test"]


def test_save_itself_asks_for_review(desk):
    bench, _, probe, path = desk
    review = bench.send("receivers.save", name="rtl_test", path=str(path), confirm=False)
    assert review.status == 428, review
    assert "permissions" in review.review and str(path) not in review.review
    probe.assert_not_called()


def test_save_clear(desk):
    bench, field, probe, path = desk
    for action in ("receivers.save", "receivers.clear"):
        assert action not in bench.snapshot()["disabled"]
    probe.assert_not_called()
    saved = bench.send("receivers.save", name="rtl_test", path=f'"{path}"')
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
        assert next(r for r in rows if r["id"] == "rtl_fm")["location"] == "Not found"
    url = "/api/sdr/programs"
    field.patch_settings({"sdr": {"program_paths": {"rtl_test": str(path)}}})
    row = next(r for r in bench.client.get(url).json["rows"] if r["name"] == "rtl_test")
    assert row["path"] == str(path) and "Found" in row["status"]
    with patch.object(gate_api, "state", return_value={"locked": True}) as locked, patch.object(
        programs, "inspect", side_effect=AssertionError
    ):
        assert not bench.client.get(url).json["local"]
        locked.assert_called_once()
        locked.reset_mock()
        assert bench.client.post(url, headers={"X-CSRF-Token": bench.csrf},
                                 json={"name": "rtl_test", "path": ""}).status_code == 403
        locked.assert_called_once()
        assert "receivers.save" not in {item["id"] for item in bench.snapshot()["commands"]}
    probe.assert_not_called()


def test_package_update_is_allowed_but_a_concurrent_choice_wins(desk):
    bench, field, probe, path = desk
    args = dict(name="rtl_test", path=str(path))
    path.write_bytes(path.read_bytes() + b"updated")
    assert bench.send("receivers.save", **args).state == "done"

    def during_probe(*args, **kwargs):
        field.patch_settings({"sdr": {"program_paths": {"rtl_test": "new choice"}}})
        return tool_process.CaptureResult(1, "", "Usage: rtl_test", True)

    probe.side_effect = during_probe
    assert bench.send("receivers.save", **args).state == "refused"
    assert field.load_settings()["sdr"]["program_paths"]["rtl_test"] == "new choice"


def test_invalid_paths_and_legacy_post(desk):
    bench, _, probe, path = desk
    assert native_bridge.is_known_kind("receiver_program")
    for value in ("rtl_test", str(path.parent), str(path) + " --flag", str(path.with_suffix(".lnk")),
                  str(path.with_name("rtl_fm.exe")), "//server/share/" + path.name):
        with pytest.raises((ValueError, OSError)):
            programs.verify(value, "rtl_test")
    path = path.parent / "missing" / path.name
    assert bench.send("receivers.save", name="rtl_test", path=str(path)).state == "refused"
    response = bench.client.post("/api/sdr/programs", json={"name": "rtl_test", "path": str(path)},
                                 headers={"X-CSRF-Token": bench.csrf})
    assert response.status_code in (400, 503)
    probe.assert_not_called()


def test_follow_local_link_and_check_both_locations(tmp_path, monkeypatch):
    target = binary(tmp_path / "installed")
    alias = tmp_path / target.name
    with patch.object(Path, "resolve", return_value=target) as resolve:
        assert programs.inspect(alias, "rtl_test") == alias
        resolve.assert_called_once_with(strict=True)
        monkeypatch.setattr(programs, "_local_disk", lambda path, _: path != target)
        with pytest.raises(ValueError):
            programs.inspect(alias, "rtl_test")
        resolve.reset_mock()
        monkeypatch.setattr(programs, "_local_disk", lambda path, _: path != alias)
        with pytest.raises(ValueError):
            programs.inspect(alias, "rtl_test")
        resolve.assert_not_called()


def test_mount_types(monkeypatch, tmp_path):
    with monkeypatch.context() as local:
        local.setattr(programs.os, "name", "posix")
        for kind in ("nfs", "nfs4", "cifs", "smbfs", "fuse.sshfs", "afpfs", "webdav", "9p"):
            assert not programs._local_disk(tmp_path, [(tmp_path, kind)])
        assert programs._local_disk(tmp_path, [(tmp_path, "new-local-fs")])


def test_previous_choice_survives_failure_and_missing_file_can_be_cleared(desk):
    bench, field, probe, path = desk
    other = path.parent / "gone" / path.name
    field.patch_settings({"sdr": {"program_paths": {"rtl_test": str(other), "rtl_fm": "keep"}}})
    args = dict(name="rtl_test", path=str(path))
    before = bench.send("receivers.save", confirm=False, **args)
    assert str(other) in before.review and str(path) not in before.review
    assert "Running receivers" in before.review
    probe.return_value = tool_process.CaptureResult(1, "", "wrong program", True)
    failed = bench.send("receivers.save", **args)
    assert failed.state == "refused" and str(path) not in failed.reason
    assert field.load_settings()["sdr"]["program_paths"]["rtl_test"] == str(other)
    row = next(r for r in bench.send("receivers.programs").result["rows"] if r["id"] == "rtl_test")
    assert "Missing" in row["nextStart"] and "blocked" in row["nextStart"]
    with patch("src.config.settings.last_change_written", return_value=False):
        answer = bench.send(row["clear"])
        assert "session only" in answer.result
    assert field.load_settings()["sdr"]["program_paths"]["rtl_fm"] == "keep"
    assert bench.send("receivers.clear", name="rtl_test").state == "refused"
    probe.assert_called_once()


def test_review_binds_both_locations_and_confirmation_rechecks_file(desk):
    bench, field, probe, path = desk
    client = bench.client
    send = client.post
    change = None

    def interleave(*args, **kwargs):
        if kwargs["headers"].get("X-Workspace-Confirm"):
            change(kwargs["json"]["request"])
        return send(*args, **kwargs)

    with patch.object(client, "post", side_effect=interleave):
        change = lambda body: body.update(path=str(binary(path.parent / "other")))
        assert bench.send("receivers.save", name="rtl_test", path=str(path)).state == "refused"
        change = lambda _: field.patch_settings({"sdr": {"program_paths": {"rtl_test": "other"}}})
        assert bench.send("receivers.save", name="rtl_test", path=str(path)).state == "refused"
        change = lambda _: field.patch_settings({"sdr": {"program_paths": {"rtl_test": "different"}}})
        assert bench.send("receivers.clear", name="rtl_test").state == "refused"
        change = lambda _: None
        with patch.object(programs, "inspect", side_effect=[path, FileNotFoundError()]):
            assert bench.send("receivers.save", name="rtl_test", path=str(path)).state == "refused"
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
        assert str(path) not in str(bench.send("receivers.programs").result["rows"])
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
