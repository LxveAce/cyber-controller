import json
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest

from src.core import wardrive, wardrive_import
from src.core.geo import place_kml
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


@pytest.mark.parametrize("name", ["a//b", r"\o/", "FBI data: van"])
def test_kml_from_own_export_ignores_network_names(tmp_path, name):
    second = CSV.splitlines(True)[-1].replace("EE:01", "EE:02").replace("-122.3", "-121.3")
    data = wardrive.wigle_csv_to_kml(CSV.replace("Home", name) + second).encode()
    assert name.encode() in data
    with pytest.raises(ValueError):
        place_kml.read_kml(data)
    with desktop(tmp_path) as page:
        preview = result(page, BROWSE, file=pick(page, data, "river.kml"))
        assert preview["count"] == 2 and preview["rejected"] == 0
        assert {point["lon"] for point in preview["map"]["batches"][0]} == {-122.3, -121.3}
        assert json.dumps(name)[1:-1] not in json.dumps(preview)
        assert "Home" not in str(preview) and "AA:BB" not in str(preview)


@pytest.mark.parametrize("namespace", ["", ' xmlns="http://www.opengis.net/kml/2.2"'])
def test_google_earth_style_only_maps_placemark_geometry(tmp_path, namespace):
    data = f"""<kml{namespace}><Document><open>1</open>
      <Style id="s"><IconStyle><Icon><href>https://tiles.invalid/private</href></Icon></IconStyle></Style>
      <Folder><visibility>1</visibility><Placemark><styleUrl>#s</styleUrl>
        <LookAt><longitude>10</longitude><latitude>20</latitude></LookAt>
        <ExtendedData><Point><coordinates>10,20</coordinates></Point></ExtendedData>
        <Point><coordinates>-122.3,47.6,0</coordinates></Point>
      </Placemark></Folder></Document></kml>"""
    with desktop(tmp_path) as page:
        preview = result(page, BROWSE, file=pick(page, data.encode(), "earth.kml"))
        assert preview["map"]["batches"] == [[dict(id="1", lat=47.6, lon=-122.3)]]
        assert "tiles.invalid" not in str(preview)


def test_kml_unique_locations_in_first_seen_order(tmp_path):
    data = b"""<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
      <Placemark><Point><coordinates>5,40,0</coordinates></Point></Placemark>
      <Placemark><MultiGeometry><Point><coordinates>-3,42</coordinates></Point>
      <Point><coordinates>5.0,40.0,1</coordinates></Point></MultiGeometry></Placemark>
    </Document></kml>"""
    with desktop(tmp_path) as page:
        preview = result(page, BROWSE, file=pick(page, data, "repeat.kml"))
        assert preview["count"] == 2 and preview["rejected"] == 0
        assert [p["lon"] for p in preview["map"]["batches"][0]] == [5, -3]


def test_kml_tracks_and_skips(tmp_path):
    kml = b"""<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
    <Placemark><name>Empty</name></Placemark>
    <Placemark><LineString><coordinates>-4,50 -3,51</coordinates></LineString></Placemark>
    </Document></kml>"""
    with desktop(tmp_path) as page:
        preview = result(page, BROWSE, file=pick(page, kml, "track.kml"))
        assert preview["count"] == 2 and preview["rejected"] == 1
        assert preview["map"]["batches"][0][1]["lon"] == -3


def test_kml_preview_rejects_unsafe_or_excessive_xml(tmp_path):
    point = b"<Placemark><Point><coordinates>12,45</coordinates></Point></Placemark>"
    valid = b"<kml>" + point + b"</kml>"
    deep = b"<Folder>" * place_kml.MAX_DEPTH + point + b"</Folder>" * place_kml.MAX_DEPTH
    oversized = b"<name>" + b"x" * place_kml.MAX_BYTES + b"</name>"
    repeated = b"<Placemark><LineString><coordinates>" + b"1,2 " * (wardrive_import.POINT_LIMIT + 1)
    repeated += b"</coordinates></LineString></Placemark>"
    with desktop(tmp_path) as page:
        for data in (
            b"<!DOCTYPE kml>" + valid,
            valid.replace(b"12,45", b"181,45"),
            valid.replace(b"12,45", b"12,91"),
            valid.replace(b"12,45", b"NaN,45"),
            b"<other>" + point + b"</other>",
            b"<kml>" + deep + b"</kml>",
            b"<kml>" + point + oversized + b"</kml>",
            b"<kml>" + repeated + b"</kml>",
        ):
            answer = page.send(BROWSE, file=pick(page, data, "invalid.kml"))
            assert answer.state == "refused" and not answer.result


def test_kml_track_vertices_ignore_metadata(tmp_path):
    data = b"""<kml xmlns="http://www.opengis.net/kml/2.2" xmlns:gx="http://www.google.com/kml/ext/2.2">
    <Placemark><gx:MultiTrack><gx:Track><when>2026-01-01T00:00:00Z</when>
    <when>2026-01-01T00:00:01Z</when><gx:coord/><gx:coord>-4 51 3</gx:coord>
    </gx:Track></gx:MultiTrack></Placemark>
    <Placemark><gx:Track><gx:coord> </gx:coord></gx:Track></Placemark></kml>"""
    with desktop(tmp_path) as page:
        preview = result(page, BROWSE, file=pick(page, data, "trip.kml"))
        assert preview["map"]["batches"] == [[dict(id="1", lat=51, lon=-4)]]
        assert preview["rejected"] == 1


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
        changed = CSV.replace("-122.3", "-121.3").encode()
        assert len(changed) == len(CSV.encode()) and changed != CSV.encode()
        assert wardrive_import.import_text(changed)["points"][0][1] == -121.3
        store.copies[key].handle.seek(0)
        store.copies[key].handle.write(changed)
        answer = page.send(report["gpx"])
        assert answer.state == "refused" and "log changed" in answer.reason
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
