from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from flask import Flask

from src.core import local_paths, tool_process
from src.core.hostradio import deepscan
from src.core.sdr import programs
from src.core.stop_order import StopOrder
from src.ui.web import qm_import_api, scanners_api
from tests.receiver_binary import binary

SCANNER = "/api/scanners/firmware/folder"
IMPORT = "/api/qm/import/folder"
UPLOAD = "/api/qm/import/files"


@pytest.fixture
def workspace(monkeypatch):
    app = Flask(__name__)
    app.testing = True
    services = {"drive_store": object()}
    ctx = SimpleNamespace(requires_auth=lambda f: f, requires_csrf=lambda f: f,
                          requires_csrf_header=lambda f: f, local_only=True,
                          behind_proxy=False, admit=StopOrder().admit,
                          service=Mock(side_effect=services.get))
    scanners_api.register(app, ctx)
    qm_import_api.register(app, ctx)
    ctx.service.reset_mock()
    manifest = Mock(return_value={"first": []})
    importer = Mock()
    importer.return_value.import_folder.return_value = {"files": []}
    importer.return_value.stage.return_value = {"rows": 1}
    monkeypatch.setattr(scanners_api.firmware, "read_manifest", manifest)
    monkeypatch.setattr(qm_import_api, "Importer", importer)
    return SimpleNamespace(client=app.test_client(), manifest=manifest, importer=importer,
                           service=ctx.service)


@pytest.fixture
def unsafe(monkeypatch, request):
    monkeypatch.setattr(local_paths, "ON_WINDOWS", True)
    blocked = Mock(side_effect=AssertionError("Unexpected file or program access"))
    monkeypatch.setattr(Path, "is_file", blocked)
    monkeypatch.setattr(tool_process, "capture", blocked)
    monkeypatch.setattr(programs, "_automatic", blocked)
    monkeypatch.setattr(Path, "resolve", blocked)
    return request.param + "/PrivateHome"


UNSAFE = pytest.mark.parametrize("unsafe", [
    r"\\server\share", "//server/share", r"/\server/share", r"\/server/share",
    r"\\?\C:\logs", r"\\.\pipe", r"\??\C:\logs", "//?/UNC/server/share",
    "relative", "C:relative", "/rooted", "C:/data/../logs", "C:/logs:stream",
    "C:/bad\0name", "C:/bad\nname", "C:/NUL.txt", "C:/aux", "C:/conout$",
    "C:/com3 .log", "C:/LPT².dat", "C:/prn/.", "C:/folder. ",
], indirect=True)


@UNSAFE
def test_unsafe_folders_never_reach_readers_or_storage(workspace, unsafe):
    for url, field in ((SCANNER, "folder"), (IMPORT, "path")):
        response = workspace.client.post(url, json={field: unsafe})
        assert response.status_code == 400
        assert field in response.text.lower()
        assert "PrivateHome" not in response.text
    workspace.manifest.assert_not_called()
    workspace.importer.assert_not_called()
    workspace.service.assert_not_called()


def tshark_context(path):
    return SimpleNamespace(load_settings=lambda: {"hostradio": {"tshark_path": path}})


@UNSAFE
def test_unsafe_program_paths_never_reach_disk_search_or_probe(unsafe):
    path = unsafe + "/rtl_test.exe"
    with pytest.raises(ValueError, match="rtl_test") as error:
        programs.verify(path, "rtl_test")
    assert "PrivateHome" not in str(error.value)
    assert programs.find("rtl_test", path) is None
    found, reason = deepscan._tshark(tshark_context(unsafe + "/tshark.exe"))
    assert found is None and "TShark" in reason and "path" in reason
    assert "PrivateHome" not in reason


def test_discovered_reader_must_also_be_local(monkeypatch):
    monkeypatch.setattr(deepscan.shutil, "which", lambda name: "//server/PrivateHome/tshark")
    found, reason = deepscan._tshark(tshark_context(""))
    assert found is None and "TShark" in reason and "PrivateHome" not in reason


def test_invalid_saved_reader_stops_before_other_lookups(monkeypatch):
    blocked = Mock(side_effect=AssertionError("Unexpected lookup"))
    monkeypatch.setattr(deepscan.sys, "platform", "linux")
    monkeypatch.setattr(deepscan, "_default_route", blocked)
    monkeypatch.setattr(deepscan.shutil, "which", blocked)
    monkeypatch.setattr(tool_process, "capture", blocked)
    monkeypatch.setattr(programs, "load_settings",
                        lambda: {"sdr": {"program_paths": {"rtl_test": "relative/rtl_test"}}})
    assert programs.find("rtl_test") is None
    ctx = tshark_context("relative/tshark")
    ctx.service = lambda name: None
    scan = deepscan.DeepScan(ctx)
    assert scan.capabilities() == []
    assert "TShark path" in scan.start("balanced", [])["reason"]


def test_native_path_rules_preserve_local_names(monkeypatch):
    monkeypatch.setattr(local_paths, "ON_WINDOWS", False)
    assert local_paths.is_local_path("/opt/aux/survey", folder=True)
    assert local_paths.is_local_filename("NUL.csv")
    assert not local_paths.is_local_path("C:/relative/on/posix")
    monkeypatch.setattr(local_paths, "ON_WINDOWS", True)
    assert local_paths.is_local_path("C:/Données/Survey files", folder=True)


@pytest.mark.parametrize("name", [
    "PrivateHome%2Flog.csv", "C%3A%5CPrivateHome%5Clog.csv", "NUL.csv", "COM1 .log",
    "PrivateHome%00.csv", "..", "",
])
def test_import_checks_decoded_filename_before_staging(workspace, monkeypatch, name):
    monkeypatch.setattr(local_paths, "ON_WINDOWS", True)
    response = workspace.client.post(UPLOAD, headers={"X-Filename": name}, data=b"log")
    assert response.status_code == 400
    assert "file name" in response.text.lower() and "PrivateHome" not in response.text
    workspace.importer.assert_not_called()
    workspace.service.assert_not_called()


def test_local_folders_and_upload_reach_their_readers(workspace, tmp_path):
    folder = str(tmp_path / "Survey data")
    assert workspace.client.post(SCANNER, json={"folder": folder}).json == {"first": []}
    workspace.manifest.assert_called_once_with(folder)
    assert workspace.client.post(IMPORT, json={"path": folder}).json == {"files": []}
    workspace.importer.return_value.import_folder.assert_called_once_with(folder)
    upload = workspace.client.post(UPLOAD, headers={"X-Filename": "survey.csv"}, data=b"log")
    assert upload.json == {"rows": 1}
    workspace.importer.return_value.stage.assert_called_once_with("survey.csv", b"log")


def test_remote_folder_requests_stop_before_validation_or_storage(workspace):
    for url in (SCANNER, IMPORT):
        response = workspace.client.post(url, json={}, headers={"X-Forwarded-For": "127.0.0.1"})
        assert response.status_code == 403
    workspace.manifest.assert_not_called()
    workspace.service.assert_not_called()


def test_valid_local_readers_still_need_matching_banners(monkeypatch, tmp_path):
    rtl = binary(tmp_path)
    tshark = str(tmp_path / "tshark.exe")
    monkeypatch.setattr(Path, "is_file", lambda path: path in (rtl, Path(tshark)))
    capture = Mock(return_value=tool_process.CaptureResult(1, "", "Usage: rtl_test", True))
    monkeypatch.setattr(tool_process, "capture", capture)
    assert programs.find("rtl_test", rtl).path == str(rtl)
    capture.assert_called_once_with([str(rtl), "--help"], whole=3)
    ctx = tshark_context(tshark)
    assert deepscan._tshark(ctx)[0] is None
    capture.return_value = tool_process.CaptureResult(0, "TShark 4.0", "", True)
    assert deepscan._tshark(ctx) == (tshark, "")
    capture.assert_called_with([tshark, "--version"], whole=3)
    with pytest.raises(ValueError):
        programs.verify(rtl, "rtl_test")
