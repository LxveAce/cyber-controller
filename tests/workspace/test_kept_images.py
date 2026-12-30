import json
import secrets
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.core import downloads, kept_files, safety
from src.core.firmware import drive_images, kept_images
from src.core.firmware.fetch import Purpose
from src.core.storage import paths
from tests.test_osfetch import HASH, IMAGE, SAID, URL
from tests.workspace.bench import Bench
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_disks import PAGE, offline

LIST = "os-images.kept"
DELETE = "os-images.delete-kept"


def test_signed_in_kept_images(tmp_path):
    with offline(tmp_path) as (client, _, _):
        bootstrap(client, PAGE)
        commands = {item["id"]: item for item in client.get(COMMANDS).json["commands"]
                    if item["page"] == "os-images"}
        assert {LIST, DELETE} <= commands.keys()
        assert commands[LIST]["dangerClass"] == ["READ"]
        assert commands[DELETE]["dangerClass"] == ["ERASES"]
        assert commands[DELETE]["confirmation"] == "required"
        for key in (LIST, DELETE):
            assert commands[key]["roles"] == ["operator"]
            assert commands[key]["prerequisites"] == [
                dict(capability="local", equals=True,
                     reason="Use this computer with remote access off.")]


@contextmanager
def opened(home):
    with (patch.dict("os.environ", CC_WEB_USER="test", CC_WEB_PASS=secrets.token_urlsafe(),
                     CC_DATA_DIR=str(home / ".cyber-controller")),
          patch.object(paths, "own_home", return_value=str(home)),
          patch.object(safety, "asking", return_value=False),
          patch.object(kept_files, "secure_file"),
          offline(home) as (client, _, local)):
        root = paths.cache_root() / "os_tails"
        key = drive_images._key(IMAGE.role, Purpose.OS, URL, SAID)
        path = root / key / IMAGE.name
        path.parent.mkdir(parents=True, mode=0o700)
        path.write_bytes(b"abc")
        facts = downloads.Record(URL, HASH, 3, "20260405_161718", firmware=SAID.firmware,
                                 release=SAID.release, build=SAID.build)
        downloads._write_record(str(path), facts)
        (root / "old-disk.img").write_bytes(b"older")
        (root / "other.img").write_bytes(b"other")
        yield client, path, local


@pytest.fixture
def desk(tmp_path):
    with opened(tmp_path) as (client, path, local):
        yield Bench(client, "os-images"), path, local


def rows(bench):
    reply = bench.send(LIST)
    assert reply.state == "done", reply.reason
    return {row["name"]: row for row in reply.result["images"]["rows"]}


def test_review_cancel_confirm_and_older_file(desk):
    bench, path, local = desk
    assert not bench.boot["capabilities"]["asking"]
    table = rows(bench)
    current, older = table["disk.img"], table["old-disk.img"]
    assert current["use"] == "Kept for reuse" and current["sha256"] == HASH
    assert older["release"] == "Unknown" and older["use"] == "Older file, not used"
    assert current["delete"]["fixed"] == {"ref": current["id"]}
    assert current["delete"]["$offer"] == DELETE
    before = {p: p.read_bytes() for p in path.parent.iterdir()}
    review = bench.send(current["delete"], confirm=False)
    assert review.status == 428
    for fact in ("disk.img", "3 B", "Release 7", "2026-04-05 16:17:18", HASH,
                 "Permanently delete this kept image and its record?", "prepared copies"):
        assert fact in review.review
    for private in (URL, str(path.parent), "address="):
        assert private not in review.review + json.dumps(table)
    assert {p: p.read_bytes() for p in path.parent.iterdir()} == before
    old = bench.send(older["delete"])
    assert "Permanently delete this older file? The app no longer uses it." in old.review
    assert old.result == {"message": "Older file deleted."}
    assert not (path.parents[1] / "old-disk.img").exists()
    result = bench.send(current["delete"])
    assert result.result == {"message": "Kept image and record deleted."}
    assert not path.parent.exists() and (local / "alpha.img").exists()
    assert bench.send(current["delete"]).code == "stale"


def test_filter_covers_every_row_and_totals_include_older_files(desk):
    bench, path, _ = desk
    for index in range(501):
        (path.parents[1] / f"previous-{index}.img").write_bytes(b"a")
    (path.parents[1] / "password=private-value.img").touch()
    (path.parents[1] / "unfinished.part").touch()
    whole = bench.send(LIST).result
    assert len(whole["images"]["rows"]) == 500 and whole["images"]["all"] == 505
    assert whole["totalBytes"] == 514 and "505 images" in whole["notice"]
    assert "Skipped 1" in whole["notice"] and "private-value" not in json.dumps(whole)
    one = bench.send(LIST, sift=dict(find="disk.img", sort="size", down=False)).result
    assert one["images"]["total"] == 2 and one["totalBytes"] == whole["totalBytes"]
    assert [row["size"] for row in one["images"]["rows"]] == [3, 5]


def test_scaled_total_and_partial_results(desk):
    bench, _, _ = desk
    found = kept_images.inventory()
    large = kept_images.Inventory(found.images, 7_400_000_000, 0, 0)
    with patch.object(kept_images, "inventory", return_value=large):
        assert bench.send(LIST).result["notice"] == "7.4 GB in 3 images."
    empty = kept_images.Inventory((), 0, 1, 2)
    with patch.object(kept_images, "inventory", return_value=empty):
        notice = bench.send(LIST).result["notice"]
        assert "No kept images." not in notice and "Skipped 1" in notice and "2 busy" in notice
    with patch.object(kept_images, "remove", return_value=kept_images.Removed(True, True)):
        result = bench.send(rows(bench)["disk.img"]["delete"]).result
        assert result["message"] == "Image deleted. Its record and folder remain."


def test_local_operator_only_and_no_client_paths(desk):
    bench, path, _ = desk
    ref = rows(bench)["disk.img"]["id"]
    with patch.object(kept_images, "inventory", side_effect=AssertionError), \
            patch.object(kept_images, "selected", side_effect=AssertionError):
        for bad in ("../file", str(path), "A" * 64, "a" * 63):
            assert bench.send(DELETE, ref=bad).state == "refused"
        assert bench.send(DELETE, ref=ref, path=str(path)).state == "refused"
        with patch.object(bench.client.application.extensions["cc_field"], "local_only", False):
            assert bench.send(LIST).state == bench.send(DELETE, ref=ref).state == "refused"
        with patch("src.ui.web.gate_api.state", return_value={"locked": True}):
            assert bench.send(LIST).state == bench.send(DELETE, ref=ref).state == "refused"
    assert bench.send(DELETE, ref="a" * 64).code == "stale"
    assert path.exists()


def test_confirmation_is_single_use_and_must_be_explicit(desk):
    bench, path, _ = desk
    ref = rows(bench)["disk.img"]["id"]
    event = dict(id=DELETE, documentId=bench.document,
                 registryRevision=bench.snapshot()["revision"],
                 revision=bench.boot["revision"], request={"ref": ref})
    headers = {"X-CSRF-Token": bench.csrf}

    def send(**extra):
        return bench.client.post(INVOKE, json=event, headers=headers | extra)

    assert send(**{"X-Forwarded-For": "192.0.2.1"}).status_code == 403
    question = send()
    assert question.status_code == 428 and not question.json.get("unasked")
    token = {"X-Workspace-Decision": question.json["decision"]}
    assert send(**token).status_code == 403
    token["X-Workspace-Confirm"] = "true"
    assert send(**token).status_code == 403
    assert path.exists()


@pytest.mark.parametrize("swap", ["file", "record", "folder"])
def test_change_after_dispatch_preserves_the_replacement(desk, swap, tmp_path):
    bench, path, _ = desk
    choice = rows(bench)["disk.img"]["delete"]
    original = kept_images.remove
    meta = path.with_name(path.name + ".meta")

    def changed(reviewed):
        target = {"file": path, "record": meta, "folder": path.parent}[swap]
        before = [(item, item.read_bytes()) for item in (path, meta)]
        target.rename(tmp_path / "original")
        for item, data in before:
            if not item.exists():
                item.parent.mkdir(exist_ok=True)
                item.write_bytes(data)
        return original(reviewed)

    with patch.object(kept_images, "remove", side_effect=changed) as remove:
        assert bench.send(choice).code == "stale"
        remove.assert_called_once()
    assert path.read_bytes() == b"abc" and meta.exists()


if __name__ == "__main__":
    with TemporaryDirectory() as home, opened(Path(home)) as (client, path, _):
        for line in sys.stdin:
            message = json.loads(line)
            if message.get("tell") == "change":
                (path.parents[1] / "other.img").write_bytes(b"changed")
                print("true", flush=True)
                continue
            message["data"] = message.pop("body")
            reply = client.open(**message)
            print(json.dumps(dict(status=reply.status_code, contentType=reply.content_type,
                                  body=reply.get_data(as_text=True))), flush=True)
