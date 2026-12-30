import json
import stat
import struct
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core import os_catalog
from src.core.os_work import _Job
from src.core.toolkit import disk_layout
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/devices/os-images"
LIST = "os-images.choices"
INSPECT = "os-images.inspect"
STATUS = "os-images.work-status"
WORK = "r" * 24


def image(last):
    data = bytearray(512 * (last + 1))
    struct.pack_into("<B3xB3xII", data, 446, 0, 0x83, 1, last)
    data[510:512] = b"\x55\xaa"
    return bytes(data)


@contextmanager
def offline(home):
    folder = home / ".cyber-controller" / "os-images"
    folder.mkdir(parents=True)
    (folder / "alpha.img").write_bytes(image(3))
    (folder / "beta.img").write_bytes(image(7))
    disk = dict(name="Test card", size=3072, bus="SD", identity="first", device="card-a",
                medium_id="medium-a", disk_id="disk-a", removable=True, fixed=False,
                system=False, boot=False, labels=[], labels_known=True)
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen", "serial.Serial.open",
            "src.core.backends.sd_backend.detect_sd_cards",
            "src.core.backends.sd_backend.discover_images",
            "src.core.backends.sd_backend.write_image",
            "src.core.os_work.OSWorkService.start", "src.core.os_work.OSWorkService.confirm",
            "src.core.os_catalog.write_prepared_image",
        )]
        app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        work = app.extensions["cc_os_work"]
        entry = os_catalog.load_catalog()[0]
        prepared = os_catalog.PreparedImage(
            entry, os_catalog.resolve(entry, lambda line: None, online=False),
            str(folder / "alpha.img"), "d" * 64, 2048, "unverified",
        )
        owner = headers["X-CSRF-Token"]
        work._jobs[WORK] = _Job(WORK, owner, disk, str(folder), None, phase="ready",
                                prepared=prepared, confirmation="private-decision",
                                question="private-question", ready_at=work._clock())
        work._jobs["s" * 24] = _Job("s" * 24, "other", disk, "", None, terminal=True)
        with client.session_transaction() as session:
            session["sd_drives"] = [disk]
        stack.enter_context(patch("pathlib.Path.home", return_value=home))
        try:
            yield client, headers, folder
        finally:
            work._jobs[WORK].phase = "failure"
            work._jobs[WORK].terminal = True
    for boundary in blocked:
        boundary.assert_not_called()


@pytest.fixture
def opened(tmp_path):
    with offline(tmp_path) as (client, headers, folder):
        _, boot, _ = bootstrap(client, PAGE)
        registry = client.get(COMMANDS).json
        assert "fixture" not in boot["capabilities"]
        commands = {item["id"]: item for item in registry["commands"]
                    if item["page"] == "os-images"}
        assert commands.keys() == {LIST, INSPECT, STATUS, "os-images.kept", "os-images.delete-kept"}
        for key in (LIST, INSPECT, STATUS):
            command = commands[key]
            assert key not in registry["disabled"]
            assert command["dangerClass"] == ["READ"] and command["confirmation"] == "none"

        def post(key, data, *, extra=None, **changes):
            event = dict(id=key, documentId=boot["documentId"], revision=boot["revision"],
                         registryRevision=registry["revision"],
                         request=dict(atRevision=boot["revision"], generation=1, **data))
            return client.post(INVOKE, json=event | changes, headers=headers | (extra or {}))

        choices = post(LIST, {}).json["result"]
        yield client, folder, post, choices


def inspection(choices, index=0):
    return dict(image=choices["images"][index]["ref"], target=choices["targets"][0]["ref"],
                capacity=3072, sectorSize=512)


def test_real_layout_and_capacity(opened):
    _, folder, post, choices = opened
    assert [row["name"] for row in choices["images"]] == ["alpha.img", "beta.img"]
    assert choices["work"] == [WORK]
    assert {p["id"] for p in choices["profiles"]} == {"pwnagotchi", "raspyjack"}
    assert [i["id"] for i in choices["catalog"]] == [i.id for i in os_catalog.load_catalog()]
    assert str(folder) not in json.dumps(choices)
    for index, last in enumerate((3, 7)):
        expected = folder / choices["images"][index]["name"]

        def read_local(path, mode):
            assert path == expected and mode == "rb"
            return open(path, mode)

        with patch.object(disk_layout, "open", create=True, side_effect=read_local) as reader:
            result = post(INSPECT, inspection(choices, index)).json["result"]
            reader.assert_called_once_with(expected, "rb")
        layout = disk_layout.inspect_image(image(last), capacity_bytes=3072)
        assert result["layout"] == json.loads(json.dumps(asdict(layout)))
        assert result["layout"]["partitions"][0]["last_lba"] == last
        assert result["fits"] is layout.fits_capacity is (index == 0)
    manual = dict(inspection(choices), target="", capacity=2048)
    assert post(INSPECT, manual).json["result"]["fits"]
    assert post(INSPECT, dict(manual, capacity=0)).json["result"]["fits"] is None
    (folder / "bad.img").write_bytes(b"partial")
    current = post(LIST, {}).json["result"]
    bad = post(INSPECT, inspection(current, 1)).json["result"]
    assert bad["layout"]["issues"] == ["Partial final sector", "Missing first sector"]


def test_no_lookup_for_device_names_or_linked_sources(opened):
    _, folder, post, _ = opened
    device = folder / "COM1.img"
    link = folder / "linked.img"
    original = Path.lstat

    def checked(path):
        assert path != device
        if path == link:
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        return original(path)

    with (patch.object(Path, "iterdir", return_value=iter([device, link])),
          patch.object(Path, "lstat", checked),
          patch.object(disk_layout, "open", create=True, side_effect=AssertionError) as reader):
        assert post(LIST, {}).json["result"]["images"] == []
        reader.assert_not_called()


def test_status_owned_and_withheld(opened):
    client, _, post, choices = opened
    work = client.application.extensions["cc_os_work"]
    job = work._jobs[WORK]
    original = work.status(WORK, job.owner)
    result = post(STATUS, {"work": choices["work"][0]}).json["result"]["status"]
    assert result["phase"] == original["phase"] == "ready"
    assert result["preview"]["verification"] == "unverified"
    assert result["preview"]["confirmation"] == "[withheld]"
    assert "private-" not in json.dumps(result)
    assert post(STATUS, {"work": "s" * 24}).status_code == 404
    job.phase, job.terminal, job.may_be_incomplete = "failure", True, True
    job.message = "private-diagnostic"
    failure = post(STATUS, {"work": WORK}).json["result"]["status"]
    assert failure == dict(work.status(WORK, job.owner), message="[withheld]")
    assert failure["may_be_incomplete"] is True


def test_changed_stale_and_denied_before_inspection(opened):
    client, folder, post, choices = opened
    request = inspection(choices)
    with patch.object(disk_layout, "inspect_image", side_effect=AssertionError) as engine:
        assert post(INSPECT, request, extra={"X-CSRF-Token": "bad"}).status_code == 403
        assert post(INSPECT, request, extra={"X-Forwarded-For": "192.0.2.1"}).status_code == 403
        assert post(INSPECT, request, documentId="expired").status_code == 409
        assert post(INSPECT, dict(request, capacity=2048)).status_code == 409
        assert post(INSPECT, dict(request, sectorSize=1)).status_code == 400
        assert post(INSPECT, dict(request, device="unexpected")).status_code == 409
        with patch.object(Path, "open", side_effect=AssertionError) as opened_file:
            assert post(INSPECT, dict(request, image=r"\\.\PhysicalDrive9")).status_code == 403
            assert post(INSPECT, dict(request, target="/dev/sda")).status_code == 403
            opened_file.assert_not_called()
        with client.session_transaction() as session:
            session["sd_drives"] = [dict(session["sd_drives"][0], medium_id="changed")]
        assert post(INSPECT, request).status_code == 409
        manual = dict(request, target="")
        (folder / "alpha.img").write_bytes(image(9))
        assert post(INSPECT, manual).status_code == 409
        other = dict(inspection(choices, 1), target="")
        devices = client.application.extensions["cc_field"].device_manager
        devices.get_device("USB-B").connected = True
        assert post(INSPECT, other).status_code == 409
        engine.assert_not_called()


def serve():
    with TemporaryDirectory() as home, offline(Path(home)) as (client, _, _):
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            assert (path in (PAGE, COMMANDS, INVOKE) or path.startswith("/work/assets/")
                    or path == "/api/work/describe?page=os-images" and message["method"] == "GET")
            response = client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    serve()
