import json
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.core import wardrive, wardrive_import
from src.security import win_acl
from tests.test_web_map_files import CSV
from tests.workspace.bench import Bench
from tests.workspace.test_drivefiles import result
from tests.workspace.test_filefield import STAGE, headers, upload
from tests.workspace.test_maplogs import many_points, recordings

BROWSE = "library.browse"


@contextmanager
def desktop(folder, host="qtwebengine"):
    with recordings(folder) as desk, patch.object(
        win_acl, "secure_dir", return_value=win_acl.Protection("", True, False)
    ):
        desk.client.application.extensions["cc_workspace_host"] = host
        yield Bench(desk.client, "library")


def pick(page, data=CSV.encode(), name="local.csv"):
    reply = upload(page, data, command=BROWSE, name=name)
    assert reply.status_code == 200, reply.data[:200]
    return reply.json["key"]


@pytest.mark.parametrize("host", ["webview", "qtwebengine", "browser"])
def test_menu_and_map(tmp_path, host):
    with desktop(tmp_path, host) as page:
        snapshot = page.snapshot()
        ids = [c["id"] for c in snapshot["commands"]]
        print(host, len(ids), sum("No installed handler" in str(reason)
                                  for reason in snapshot["disabled"].values()))
        assert ids.count("library.open") == 1
        if host == "browser":
            assert BROWSE not in ids and "library.choose" in ids
            assert upload(page, command=BROWSE).status_code == 403
            return
        assert ids.count(BROWSE) == 1 and BROWSE not in snapshot["disabled"]
        preview = result(page, BROWSE, file=pick(page))
        assert preview["count"] == 1 and preview["format"] == "WiGLE CSV"
        assert "AA:BB" not in str(preview) and "Home" not in str(preview)
        report = result(page, preview["analyze"], nodes=2)
        assert report["summary"]["networks"] == 1
        for kind in ("kml", "gpx", "geojson"):
            offer = report[kind]
            assert page.send(offer, confirm=False).status == 428
            saved = page.send(offer)
            assert saved.state == "done" and "local.csv" in saved.review
            assert str(tmp_path) not in str(saved)
            path = tmp_path / "map-exports" / saved.result["name"]
            assert path.read_bytes() == getattr(wardrive, "wigle_csv_to_" + kind)(CSV).encode()
        kml = wardrive.wigle_csv_to_kml(CSV).encode()
        overlay = result(page, BROWSE, file=pick(page, kml, "points.kml"))
        assert overlay["map"] == preview["map"] and overlay["format"] == "KML"
        assert overlay["analyze"] is None
        assert page.send(report["gpx"]).state == "refused"
        assert result(page, "library.recordings")["recordings"]["total"] == 2


@pytest.mark.parametrize("case", ["clear", "change", "expire", "stop", "other"])
def test_unavailable_copy(tmp_path, case):
    with desktop(tmp_path) as page:
        key = pick(page)
        store = page.client.application.extensions["cc_staged"]
        if case == "clear":
            response = page.client.post(STAGE + "/clear", headers=headers(page, BROWSE), json={"key": key})
            assert response.status_code == 200
        elif case == "change":
            store.copies[key].handle.write(b"x")
        elif case == "expire":
            store.clock = lambda: float("inf")
        elif case == "stop":
            store.revoke(stop=True)
        else:
            page = Bench(page.client, "library")
        answer = page.send(BROWSE, file=key)
        assert answer.state == "refused" and str(tmp_path) not in str(answer)


def test_kml_tracks_and_skips(tmp_path):
    kml = b"""<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
    <Placemark><name>Empty</name></Placemark>
    <Placemark><LineString><coordinates>-4,50 -3,51</coordinates></LineString></Placemark>
    </Document></kml>"""
    with desktop(tmp_path) as page:
        preview = result(page, BROWSE, file=pick(page, kml, "track.kml"))
        assert preview["count"] == 2 and preview["rejected"] == 1
        assert preview["map"]["batches"][0][1]["lon"] == -3


def test_bad_input_and_limits(tmp_path):
    with desktop(tmp_path) as page:
        for data in (b"private-text", b"<foo>private-text</foo>", b"<kml>"):
            answer = page.send(BROWSE, file=pick(page, data))
            assert answer.state == "refused" and "private-text" not in str(answer)
        for data in (many_points(5001), wardrive.wigle_csv_to_kml(many_points(5001).decode()).encode()):
            answer = page.send(BROWSE, file=pick(page, data))
            assert answer.state == "refused" and "5000" in answer.reason


@pytest.mark.parametrize("stop", [False, True])
def test_revoked_during_read(tmp_path, stop):
    with desktop(tmp_path) as page:
        store = page.client.application.extensions["cc_staged"]
        key = pick(page)
        item = store.copies[key]
        read = wardrive_import.import_text

        def during(*args, **kwargs):
            assert item.busy
            if stop:
                store.revoke(stop=True)
            else:
                store.clear(item.owner, key)
            return read(*args, **kwargs)

        with patch.object(wardrive_import, "import_text", during):
            assert page.send(BROWSE, file=key).state == "refused"
        assert item.handle.closed


def test_changed_preview_never_exports(tmp_path):
    with desktop(tmp_path) as page:
        key = pick(page)
        preview = result(page, BROWSE, file=key)
        report = result(page, preview["analyze"])
        store = page.client.application.extensions["cc_staged"]
        store.copies[key].handle.seek(0)
        store.copies[key].handle.write(b"x")
        assert page.send(report["gpx"]).state == "refused"
        assert not (tmp_path / "map-exports").exists()


if __name__ == "__main__":
    with TemporaryDirectory() as folder, desktop(Path(folder)) as page:
        for line in sys.stdin:
            message = json.loads(line)
            message["data"] = message.pop("body")
            if message["headers"].get("origin") == "https://workspace.invalid":
                message["headers"]["origin"] = "http://localhost"
            response = page.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)
