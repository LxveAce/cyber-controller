import json
import os
import secrets
import stat
import sys
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from src.core import downloads, firmware_coverage, firmware_files, flash_core, kept_files, releases
from src.ui.web.workspace.handlers import boardfiles
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import bootstrap, factory, sign_in

PAGE = "/work/devices/firmware?pane=files"
FILES = "firmware-files.files"
COVERAGE = "firmware-files.coverage"
DOWNLOADS = "firmware-files.downloads"
DATA = b"test data"


def pane(client):
    bench = Bench(client, "firmware")
    assert bench.send(FILES).state == "refused"
    _, bench.boot, _ = bootstrap(client, PAGE)
    bench.document = bench.boot["documentId"]
    return bench


def keep(root, name="sample.bin", firmware="sample", release="v1", fetched="20261005_120000"):
    path = root / "downloads" / name
    path.write_bytes(DATA)
    record = downloads.Record("https://example.invalid/private", sha256(DATA).hexdigest(),
                              len(DATA), fetched, firmware=firmware, release=release,
                              build="demo", chip="test", label="private-label")
    Path(str(path) + ".meta").write_text(
        "".join(f"{key}={value}\n" for key, value in record._asdict().items()), encoding="utf-8")
    return path


@contextmanager
def opened(root):
    for store in ("backups", "firmware-files", "downloads", "releases"):
        (root / store).mkdir()
    saved = root / "backups" / "private-label.bin"
    saved.write_bytes(DATA)
    meta = saved.with_suffix(".bin.meta")
    meta.write_text("chip=sample\ntimestamp=20261005_120000\nport=private-port\n"
                    "label=Before update\nsize_detected=False\nsha256=" + sha256(DATA).hexdigest(),
                    encoding="utf-8")
    own = root / "firmware-files" / "display.bin"
    own.write_bytes(DATA)
    build = keep(root)
    ask = Mock(return_value=b'{"tag_name":"v1"}')
    profile = SimpleNamespace(repo="example/repo", cfg={"resolver_params": {"api_url": "fake"}})

    def latest():
        answer = releases.latest(profile.cfg["resolver_params"]["api_url"], ask)
        return answer.tag, answer.assets

    profile.latest_release = latest
    with (
        patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe()),
        patch("socket.socket.connect", side_effect=AssertionError),
        patch("serial.Serial.open", side_effect=AssertionError),
        patch("subprocess.Popen", side_effect=AssertionError),
        patch.object(kept_files.Kept, "folder", lambda self: str(root / self.name)),
        patch.dict(flash_core.PROFILES, sample=profile),
        factory() as app,
    ):
        app.config.update(WORKSPACE_ENABLED=True, TESTING=True)
        field = app.extensions["cc_field"]
        field.audit = Mock()
        client, headers = sign_in(app)
        yield SimpleNamespace(client=client, field=field, headers=headers, own=own,
                              saved=saved, meta=meta, bench=pane(client), root=root,
                              build=build, ask=ask, profile=profile)


@pytest.fixture
def desk(tmp_path):
    with opened(tmp_path) as state:
        yield state


def read(bench, command=FILES, **fields):
    reply = bench.send(command, **fields)
    assert reply.state == "done", reply
    return reply.result


def rows(desk):
    return read(desk.bench)["rows"]["rows"]


def test_roles_scope_and_keys(desk):
    saved, own = rows(desk)
    assert "Before update" in saved["found"]
    assert "private" not in str(saved) and "incomplete" in str(saved)
    assert own["item"] == desk.own.name and own["size"] == len(DATA)
    assert read(desk.bench, saved["check"])["status"] == "ok"
    assert pane(desk.client).send(saved["check"]).state == "refused"
    assert desk.bench.send("firmware-files.delete", **own["erase"]["fixed"]).state == "refused"
    assert desk.bench.send("firmware-files.remove", key="../bad").state == "refused"
    with patch.object(desk.field, "behind_proxy", True):
        visible, = rows(desk)
        assert visible["item"] == own["item"] and "$offer" not in str(visible)
        assert desk.bench.send(saved["check"]).status == 403
        assert desk.bench.send(saved["erase"]).status == 403
        assert desk.bench.send(own["erase"], confirm=False).status == 403
    with patch.object(desk.field, "local_only", False):
        visible, = rows(desk)
        assert visible["item"] == own["item"] and "$offer" not in str(visible)
        assert desk.bench.send(own["erase"]).status == 403
        assert read(desk.bench, COVERAGE)["total"] > 0


def test_status_and_old_route(desk):
    def verdict(status):
        assert read(desk.bench, rows(desk)[0]["check"])["status"] == status
        reply = desk.client.post("/api/backups/check", json={"name": desk.saved.name},
                                 headers=desk.headers)
        assert reply.json == {"status": status}

    verdict("ok")
    desk.saved.write_bytes(b"corrupted")
    verdict("mismatch")
    desk.meta.write_bytes(b"\xff")
    verdict("unreadable")
    assert len(rows(desk)) == 2
    desk.meta.write_bytes(b"chip=sample")
    verdict("no_sha")
    desk.meta.unlink()
    verdict("no_meta")
    row = rows(desk)[0]
    desk.saved.unlink()
    assert "Backup missing" in str(desk.bench.send(row["check"]))
    assert "already gone" in desk.bench.send(row["erase"]).reason


def test_store_failure_and_empty(desk):
    with patch.object(firmware_files, "known", side_effect=PermissionError):
        data = read(desk.bench)
        assert "Cannot list" in data["note"] and len(data["rows"]["rows"]) == 1
    desk.saved.unlink()
    desk.own.unlink()
    data = read(desk.bench)
    assert "No saved backups." in data["note"] and "No stored firmware files." in data["note"]


def test_legacy_routes_keep_their_response(desk):
    for api, path in (("backups", desk.saved), ("firmware-files", desk.own),
                      ("downloads", desk.build)):
        url = f"/api/{api}/{path.name}"
        assert desk.client.delete(url).status_code == 403
        assert path.read_bytes() == DATA
        assert desk.client.delete(url, headers=desk.headers).json == {"deleted": path.name}
        assert desk.client.delete(url, headers=desk.headers).status_code == 404


def test_linked_record_is_never_read_or_removed(desk):
    islink = os.path.islink
    stamp = boardfiles._stamp

    def linked(path):
        return Path(path) == desk.meta or islink(path)

    def linked_stamp(path):
        info = stamp(path)
        return info._replace(mode=stat.S_IFLNK) if Path(path) == desk.meta else info

    with patch.object(os.path, "islink", linked), patch.object(boardfiles, "_stamp", linked_stamp):
        row = rows(desk)[0]
        assert row["when"] == "Date unknown"
        assert read(desk.bench, row["check"])["status"] == "unreadable"
        assert desk.bench.send(row["erase"]).reason == boardfiles.UNREADABLE
    assert desk.meta.exists()


def test_bad_csrf_and_old_document(desk):
    saved, own = rows(desk)
    with patch.object(desk.bench, "csrf", "invalid"):
        assert desk.bench.send(saved["check"]).status == 403
        assert desk.bench.send(own["erase"]).status == 403
    desk.bench.boot["revision"] += 1
    assert desk.bench.send(saved["erase"]).state == "refused"
    assert desk.saved.exists() and desk.own.exists()


@pytest.mark.parametrize("index", [0, 1])
def test_removal(desk, index):
    target, sibling = (desk.saved, desk.own) if not index else (desk.own, desk.saved)
    row = rows(desk)[index]
    offer = row["erase"]
    cancelled = desk.bench.send(offer, confirm=False)
    assert row["item"] in cancelled.review and "9 bytes" in cancelled.review
    assert "cannot be undone" in cancelled.review and target.read_bytes() == DATA
    with patch.object(kept_files, "remove_file", side_effect=kept_files.NotDeleted("Busy.")):
        assert desk.bench.send(offer).reason == "Busy."
    assert "Removed" in read(desk.bench, offer)["message"]
    assert not target.exists() and sibling.read_bytes() == DATA and desk.meta.exists() == bool(index)
    assert "already gone" in desk.bench.send(offer).reason
    assert all(name not in str(desk.field.audit.call_args_list) for name in ("private", "display.bin"))


def test_leftover_record(desk):
    remove = os.remove

    def refuse_record(path):
        if Path(path) == desk.meta:
            raise PermissionError
        remove(path)

    with patch.object(os, "remove", refuse_record):
        reply = read(desk.bench, rows(desk)[0]["erase"])
    assert "record may remain" in reply["message"] and desk.meta.exists() and not desk.saved.exists()


@pytest.mark.parametrize("index", [0, 1])
def test_change_before_unlink(desk, index):
    offer = rows(desk)[index]["erase"]
    target = (desk.meta, desk.own)[index]
    original = kept_files.Kept.delete

    def swap(self, *args, **kwargs):
        before = target.stat()
        target.write_bytes(b"z" * before.st_size)
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        return original(self, *args, **kwargs)

    with patch.object(kept_files.Kept, "delete", swap):
        assert "changed" in desk.bench.send(offer).reason
    assert desk.saved.exists() and desk.own.exists() and desk.meta.exists()


def test_coverage(desk):
    old = desk.client.get("/api/firmware-files?coverage=1").json["coverage"]
    data = read(desk.bench, COVERAGE)
    assert data["total"] == len(old) > 0
    assert data["verified"] == sum(r["status"] == "Verified offline" for r in old)
    assert data["rows"]["rows"] == [dict(r, profile=r["id"]) for r in old]


def test_missing_support_file(tmp_path):
    home = tmp_path / "downloads"
    home.mkdir()
    (home / "app.bin").write_bytes(DATA)
    pin = dict(source="stable", sha256=sha256(DATA).hexdigest())
    profile = dict(id="example", resolver="pinned_release", image_model=flash_core.IMAGE_MULTI,
                   boards=[dict(chip="sample")],
                   resolver_params=dict(url_sources={"stable": "https://example.invalid/release"},
                                        assets=[dict(name="app.bin", chip="sample", **pin)]),
                   support_files=dict(source="pinned", pinned_files={"support.bin": pin}))
    with patch.object(firmware_coverage.paths, "root", return_value=tmp_path):
        assert firmware_coverage._payload_status(profile)[0] == "Unverified"
        support = home / "example_support.bin"
        support.write_bytes(DATA)
        assert firmware_coverage._payload_status(profile)[0] == "Verified offline"
        support.write_bytes(b"corrupted")
        assert firmware_coverage._payload_status(profile)[0] == "Unverified"


def test_large_file_hashed_only_at_unlink(desk):
    with desk.own.open("r+b") as stream:
        stream.truncate(64 * 1024 * 1024 + 1)
    with patch.object(boardfiles, "_sha256_file", wraps=flash_core._sha256_file) as digest:
        offer = rows(desk)[1]["erase"]
        assert desk.bench.send(offer, confirm=False).status == 428
        digest.assert_not_called()
        assert desk.bench.send(offer).state == "done"
        digest.assert_called_once_with(str(desk.own))
        assert not desk.own.exists()


def test_catalogue_and_store_revision(desk):
    snapshot = desk.bench.snapshot()
    recorded = json.loads(Path(__file__).with_name("declared_items.json").read_text("utf-8"))
    for command in boardfiles.panel.commands:
        item = next(c for c in snapshot["commands"] if c["id"] == command.id)
        assert item == next(c for c in recorded["commands"] if c["id"] == command.id)
    saved, own = rows(desk)
    desk.meta.write_bytes(b"chip=other")
    desk.own.write_bytes(b"replaced")
    for offer in (saved["erase"], saved["check"], own["erase"]):
        assert desk.bench.send(offer).reason == boardfiles.CHANGED
    assert desk.saved.exists() and desk.own.exists()


def test_confirmation_rechecks_digest(desk):
    offer = rows(desk)[1]["erase"]
    client = desk.client
    post = client.post

    def press(*args, **kwargs):
        reply = post(*args, **kwargs)
        if reply.status_code == 428:
            before = desk.own.stat()
            desk.own.write_bytes(b"replaced!")
            os.utime(desk.own, ns=(before.st_atime_ns, before.st_mtime_ns))
        return reply

    with patch.object(client, "post", press):
        answer = desk.bench.send(offer)
    assert answer.review and answer.state == "refused"
    assert desk.own.read_bytes() == b"replaced!"


def test_download_list_and_review(desk):
    data = read(desk.bench, DOWNLOADS)
    item, = data["rows"]["rows"]
    assert item["name"] == desk.build.name and item["release"] == "v1"
    assert "private" not in str(data)
    assert "sample.bin" in desk.bench.send(item["forget"], confirm=False).review
    assert desk.build.exists()
    offer = data["updates"]
    review = desk.bench.send(offer, confirm=False)
    assert "sample.bin" in review.review and "Ask GitHub" in review.review
    desk.ask.assert_not_called()
    answer = read(desk.bench, offer)
    assert answer["current"] == answer["total"] == 1
    assert "latest release" in answer["results"][0]["said"]
    assert read(desk.bench, offer)["current"] == 1
    desk.ask.assert_called_once()
    with patch.object(desk.field, "behind_proxy", True):
        assert "$offer" not in str(read(desk.bench, DOWNLOADS))
        assert desk.bench.send(offer).status == 403
        assert desk.bench.send(item["forget"]).status == 403


def test_downloads_recovery_and_routes(desk):
    folder = desk.build.parent
    aside = folder / ".recovery"
    aside.mkdir()
    restored = keep(desk.root, "newer.bin", fetched="20261005_120001")
    restored.rename(aside / restored.name)
    (aside / "waiting.bin").write_bytes(DATA)
    (folder / "unrecorded.bin").write_bytes(DATA)
    (folder / "bundle").mkdir()
    (folder / "bundle" / "hidden.bin").write_bytes(DATA)
    answer = read(desk.bench, DOWNLOADS)
    assert restored.read_bytes() == DATA
    route = desk.client.get("/api/downloads").json
    assert answer["warning"] == route["storage_warning"]
    assert "waiting.bin" in answer["warning"]
    for builds in (answer["rows"]["rows"], route["downloads"]):
        assert [b["name"] for b in builds] == ["newer.bin", "sample.bin"]
    desk.ask.assert_not_called()
    assert desk.client.post("/api/firmware-updates").status_code == 403
    updates = desk.client.post("/api/firmware-updates", headers=desk.headers).json
    assert updates["firmwares"][0]["current"] and updates["unknown"] == []
    desk.ask.assert_called_once()


def test_download_busy_and_removal(desk):
    sibling = keep(desk.root, "other.bin")
    item = read(desk.bench, DOWNLOADS)["rows"]["rows"][0]
    assert item["name"] == desk.build.name
    offer = item["forget"]
    assert "9 bytes" in desk.bench.send(offer, confirm=False).review
    with flash_core._path_lock(str(desk.build)):
        assert "in use by a flash" in desk.bench.send(offer).reason
    assert desk.build.exists()
    assert read(desk.bench, offer)["message"] == "Removed sample.bin."
    assert not desk.build.exists() and not desk.build.with_suffix(".bin.meta").exists()
    assert "already gone" in desk.bench.send(offer).reason
    assert sibling.read_bytes() == DATA
    assert "sample.bin" not in str(desk.field.audit.call_args_list)


@pytest.mark.parametrize("record", [False, True])
def test_download_swap_under_hold(desk, record):
    offer = read(desk.bench, DOWNLOADS)["rows"]["rows"][0]["forget"]
    path = desk.build.with_suffix(".bin.meta") if record else desk.build
    lock = flash_core._path_lock(str(desk.build))

    class Hold:
        def acquire(self, blocking):
            assert not blocking and lock.acquire(blocking=False)
            before = path.stat()
            path.write_bytes(b"z" * before.st_size)
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
            return True

        def release(self):
            lock.release()

    with patch.object(flash_core, "_path_lock", return_value=Hold()):
        assert desk.bench.send(offer).reason == boardfiles.CHANGED
    assert not lock.locked() and desk.build.exists()


def test_download_leftover_empty_and_unavailable(desk):
    offer = read(desk.bench, DOWNLOADS)["rows"]["rows"][0]["forget"]
    remove = os.remove

    def refuse(path):
        if str(path).endswith(".meta"):
            raise PermissionError
        remove(path)

    with patch.object(os, "remove", refuse):
        assert "record may remain" in read(desk.bench, offer)["message"]
    empty = read(desk.bench, DOWNLOADS)
    assert empty["warning"] == "No kept downloads."
    assert "No firmware kept." in str(read(desk.bench, empty["updates"]))
    desk.ask.assert_not_called()
    with patch.object(downloads, "kept_and_waiting", side_effect=PermissionError):
        failed = read(desk.bench, DOWNLOADS)
        assert "Cannot list downloads" in failed["warning"] and "$offer" not in str(failed)


@pytest.mark.parametrize("change", ["release", "destination", "firmware", "name"])
def test_hidden_batch_change(desk, change):
    other = keep(desk.root, "other.bin")
    post = desk.client.post
    original = boardfiles.listed
    with patch.object(boardfiles, "listed", lambda rows, sift: original(rows, sift, limit=1)):
        data = read(desk.bench, DOWNLOADS)
    assert [r["name"] for r in data["rows"]["rows"]] == ["sample.bin"]

    def press(*args, **kwargs):
        reply = post(*args, **kwargs)
        if reply.status_code == 428:
            if change == "destination":
                desk.profile.cfg["resolver_params"]["api_url"] = "other"
            elif change == "name":
                keep(desk.root, "another.bin")
            else:
                keep(desk.root, other.name, **{change: "different"})
        return reply

    with patch.object(desk.client, "post", press):
        answer = desk.bench.send(data["updates"])
    assert other.name in answer.review and desk.build.name in answer.review
    assert answer.reason == "Kept downloads changed. Refresh and review again."
    desk.ask.assert_not_called()


def test_updates_require_github_and_all_kept_tags(desk):
    keep(desk.root, "unknown.bin", firmware="")
    keep(desk.root, "gone.bin", firmware="missing")
    keep(desk.root, "older.bin", release="v0")
    offer = read(desk.bench, DOWNLOADS)["updates"]
    assert pane(desk.client).send(offer).state == "refused"
    desk.ask.assert_not_called()
    answer = read(desk.bench, offer)
    assert answer["current"] == 0 and answer["total"] == 2
    assert "Firmware unknown." in answer["unknown"][0]
    missing, sample = answer["results"]
    assert "no profile" in missing["said"]
    assert sample["kept"] == ["v0", "v1"] and not sample["current"]
    desk.ask.assert_called_once()
    assert "sample.bin" not in str(desk.field.audit.call_args_list)


def test_stale_cache_during_rate_limit(desk):
    offer = read(desk.bench, DOWNLOADS)["updates"]
    assert read(desk.bench, offer)["current"] == 1
    with patch.object(releases, "PICKER_SECONDS", 0), patch.object(releases, "_held_until", float("inf")):
        result = read(desk.bench, offer)
    assert result["current"] == 0 and "no more requests" in str(result)
    desk.ask.assert_called_once()


def test_pinned_and_unavailable(desk):
    offer = read(desk.bench, DOWNLOADS)["updates"]
    with patch.object(desk.profile, "latest_release", return_value=("v1", [])):
        pinned = read(desk.bench, offer)
        assert pinned["current"] == 0 and "pins" in pinned["results"][0]["said"]
    with patch.object(releases, "_held_until", float("inf")):
        limited = read(desk.bench, offer)
        assert "no more requests" in str(limited) and "flash" not in str(limited)
    desk.ask.assert_not_called()
    desk.ask.side_effect = ValueError("private details")
    failed = read(desk.bench, offer)
    assert failed["current"] == 0 and "private" not in str(failed)
    assert "Release unknown." in failed["results"][0]["said"]


if __name__ == "__main__":
    with TemporaryDirectory() as folder, opened(Path(folder)) as state:
        for line in sys.stdin:
            message = json.loads(line)
            message["data"] = message.pop("body")
            response = state.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
