import gzip
import io
import re
from dataclasses import replace
from datetime import date
from hashlib import sha256

import pytest

from src.core.geo import place_extract as area, place_packs as packs
from src.core.geo.pmtiles import tile
from tests.test_place_packs import LAYERS, ROAD, pm

SOURCE = area.Build("https://mirror.example.invalid/builds/2026-01-02.pmtiles",
                    date(2026, 1, 2), "terms-3", "Embedded range permission", ("Extra credit",),
                    maximum=1, cost="free")
WORLD = (-180, -85, 180, 85)
A = gzip.compress(ROAD)
B = gzip.compress(ROAD.replace(b"\x0c", b"\x08"))
DATA = pm({0: A, 1: A, 2: B, 4: A}, "pbf", compressed=True)


class Mirror:
    def __init__(self, data=DATA):
        self.data = data
        self.calls = []

    def __call__(self, url, headers, timeout, cancelled=None):
        assert url == SOURCE.url and 0 < timeout <= 120
        assert headers["Accept-Encoding"] == "identity"
        assert headers.get("If-Match") == ('"v1"' if self.calls else None)
        assert set(headers) <= {"Range", "Accept-Encoding", "If-Match"}
        start, end = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", headers["Range"]).groups())
        assert 0 <= start <= end < len(self.data)
        self.calls.append((start, end))
        return area.RangeResponse(url, 206, {"Content-Range": f"bytes {start}-{end}/{len(self.data)}",
                                             "ETag": '"v1"'}, io.BytesIO(self.data[start:end + 1]))


def preview(root, box=WORLD, lo=0, hi=1, source=SOURCE, **kwargs):
    return area.Extraction(source, box, lo, hi, destination=root / "region.pmtiles",
                           user="owner", document="private", revision=3, **kwargs)


def grant(p):
    return area.Permission(p, SOURCE, True, True, True, 64 << 20)


def confirm(job, mirror, permission=grant, cancelled=lambda: False):
    return job.confirm(permission=permission, request=mirror, cancelled=cancelled)


def test_preview_and_region(tmp_path):
    mirror = Mirror()
    job = preview(tmp_path)
    plan = job.preview
    assert plan.source.host == "mirror.example.invalid"
    assert plan.estimate == (1 << 20) + 5 * 32768
    assert plan.staging_bytes == plan.limits.output and plan.disclosure
    assert [level.count for level in plan.levels] == [1, 4]
    assert not list(tmp_path.iterdir()) and not mirror.calls
    receipt = confirm(job, mirror)
    assert receipt.requests == 4
    assert receipt.transferred == len(DATA)
    assert (receipt.present, receipt.gaps, receipt.runs, receipt.contents) == (4, 1, 3, 2)
    assert receipt.digest == sha256(plan.destination.read_bytes()).hexdigest()
    assert receipt.size == plan.destination.stat().st_size
    with packs.open_pack(receipt.destination, receipt.rights, digest=receipt.digest) as pack:
        assert pack.get(0, 0, 0).data == pack.get(1, 0, 0).data == pack.get(1, 1, 0).data == A
        assert pack.get(1, 0, 1).vector.canvas.lines and pack.get(1, 1, 1) is None
        assert pack.metadata["source"] == SOURCE.url
        assert pack.metadata["date"] == SOURCE.snapshot.isoformat()
        assert pack.metadata["acquired"] == receipt.acquired.isoformat()
        assert pack.metadata["notices"] == list(SOURCE.notices)
        assert pack.metadata["attribution"] == area.CREDIT and pack.metadata["license"] == area.LICENCE
    with pytest.raises(PermissionError):
        confirm(job, mirror)


def test_wrapped_and_sparse(tmp_path):
    plan = preview(tmp_path, (179, -1, -179, 1), hi=3, source=replace(SOURCE, maximum=3)).preview
    assert [level.count for level in plan.levels] == [1, 4, 4, 4]
    assert plan.levels[-1].columns == ((0, 1), (7, 8))
    job = preview(tmp_path, (-180, 0, 0, 85), lo=1)
    receipt = confirm(job, Mirror())
    assert receipt.present == 1 and not receipt.gaps
    with packs.open_pack(receipt.destination, receipt.rights) as pack:
        assert pack.low == pack.high == 1
        assert pack.get(1, 0, 0).data == A and pack.get(1, 0, 1) is None


def test_run_spans_zoom_boundary(tmp_path):
    job = preview(tmp_path, (-180, 0, 0, 85))
    receipt = confirm(job, Mirror())
    assert receipt.runs == 1 and receipt.present == 2
    assert tile.deserialize_header(receipt.destination.read_bytes())["max_zoom"] == 1


@pytest.mark.parametrize("change", [
    {"clearance": ""}, {"terms_revision": ""}, {"cost": "unknown"},
    {"url": "http://mirror.example.invalid/2026-01-02.pmtiles"},
    {"url": "https://mirror.example.invalid/2025-01-02.pmtiles"},
    {"url": "https://127.0.0.1/2026-01-02.pmtiles"}])
def test_no_approved_source(tmp_path, change):
    with pytest.raises(ValueError):
        preview(tmp_path, source=replace(SOURCE, **change))


def test_daily_build_name_is_bound_to_the_catalogue_date(tmp_path):
    source = replace(SOURCE, url="https://build.protomaps.com/20261215.pmtiles",
                     snapshot=date(2026, 12, 15))
    assert preview(tmp_path, source=source).preview.source == source
    for url in ("https://build.protomaps.com/20261214.pmtiles", source.url + "?redirect=1",
                "https://build.protomaps.com:443/20261215.pmtiles", source.url + "#fragment"):
        with pytest.raises(ValueError):
            preview(tmp_path, source=replace(source, url=url))


def test_transport_receives_stop_during_read(tmp_path):
    stopped = False
    bodies = []

    def request(url, headers, timeout, cancelled=None):
        class Stalled(io.BytesIO):
            def read(self, size):
                nonlocal stopped
                stopped = True
                if cancelled and cancelled():
                    raise InterruptedError("transport stopped")
                pytest.fail("transport cannot observe Stop")

        reply = Mirror()(url, headers, timeout)
        body = Stalled()
        bodies.append(body)
        return replace(reply, body=body)

    with pytest.raises(InterruptedError, match="transport stopped"):
        confirm(preview(tmp_path), request, cancelled=lambda: stopped)
    assert bodies[0].closed
    assert not list(tmp_path.iterdir())


def test_each_request_has_a_short_timeout(tmp_path):
    timeouts = []
    mirror = Mirror()

    def request(url, headers, timeout, cancelled=None):
        timeouts.append(timeout)
        return mirror(url, headers, timeout, cancelled)

    confirm(preview(tmp_path), request)
    assert timeouts and all(0 < t <= 5 for t in timeouts)


@pytest.mark.parametrize("box,lo,hi", [
    (WORLD, -1, 0), (WORLD, 1, 0), (WORLD, 0, 16), (WORLD, 0, 15),
    ((1, 2, 1, 3), 0, 1), ((180, 0, -180, 1), 0, 1), ((1, 0, 3, 90), 0, 1)])
def test_bounds(tmp_path, box, lo, hi):
    with pytest.raises(ValueError):
        preview(tmp_path, box, lo, hi, source=replace(SOURCE, maximum=15))


@pytest.mark.parametrize("problem", ["etag", "weak", "short", "long", "range", "total", "encoding",
                                    "200", "redirect", "host"])
def test_bad_response(tmp_path, problem):
    mirror = Mirror()

    def request(*args):
        r = mirror(*args)
        if len(mirror.calls) == 1:
            return r
        if problem in ("short", "long"):
            data = r.body.read()
            return replace(r, body=io.BytesIO(data[:-1] if problem == "short" else data + b"!"))
        if problem == "200":
            return replace(r, status=200)
        if problem == "redirect":
            return replace(r, redirected=True)
        if problem == "host":
            return replace(r, url="https://other.invalid/")
        r.headers.update({
            "etag": {"ETag": '"v2"'}, "weak": {"ETag": 'W/"v1"'},
            "range": {"Content-Range": "bytes 1-2/3"},
            "total": {"Content-Range": r.headers["Content-Range"].split("/")[0] + "/99999"},
            "encoding": {"Content-Encoding": "gzip"},
        }[problem])
        return r

    with pytest.raises(ValueError):
        confirm(preview(tmp_path), request)
    assert len(mirror.calls) == 2 and not list(tmp_path.iterdir())


@pytest.mark.parametrize("problem", ["rights", "scope", "quota", "cancel", "network", "writes", "shares"])
def test_recheck_each_range(tmp_path, problem):
    job, mirror = preview(tmp_path), Mirror()

    def permission(p):
        if not mirror.calls:
            return grant(p)
        return replace(grant(p), **{
            "scope": {"preview": replace(p, user="other")},
            "rights": {"source": replace(SOURCE, terms_revision="new")},
            "quota": {"remaining_quota": 0}, "network": {"network": False},
            "writes": {"writes": False}, "shares": {"shares": False}, "cancel": {},
        }[problem])

    with pytest.raises(OSError):
        confirm(job, mirror, permission, lambda: problem == "cancel" and bool(mirror.calls))
    assert len(mirror.calls) == 1 and not job.preview.destination.exists()


@pytest.mark.parametrize("limits", [area.Limits(requests=1), area.Limits(transfer=126), area.Limits(output=32)])
def test_budget(tmp_path, limits):
    mirror = Mirror()
    with pytest.raises(ValueError):
        confirm(preview(tmp_path, limits=limits), mirror)
    assert len(mirror.calls) <= limits.requests
    assert sum(b - a + 1 for a, b in mirror.calls) <= limits.transfer
    assert not list(tmp_path.iterdir())


def test_no_data_or_corrupt_input(tmp_path):
    with pytest.raises(ValueError):
        confirm(preview(tmp_path, (1, -80, 100, -10), 1), Mirror())
    with pytest.raises(ValueError):
        confirm(preview(tmp_path), Mirror(DATA[:-1] + b"!"))
    assert not list(tmp_path.iterdir())


def test_concurrent_destination(tmp_path, monkeypatch):
    job = preview(tmp_path)
    promote = area.files.promote

    def race(part, path):
        path.write_bytes(b"kept")
        promote(part, path)

    monkeypatch.setattr(area.files, "promote", race)
    with pytest.raises(FileExistsError):
        confirm(job, Mirror())
    assert job.preview.destination.read_bytes() == b"kept"
    assert len(list(tmp_path.glob("*.pmtiles"))) == 1
    assert not list(tmp_path.glob("*.part"))


def test_corrupt_private_stage(tmp_path, monkeypatch):
    write = area.files._write_private
    monkeypatch.setattr(area.files, "_write_private", lambda fd, data: write(fd, data[:-1]))
    with pytest.raises(ValueError):
        confirm(preview(tmp_path), Mirror())
    assert not list(tmp_path.iterdir())


def test_stop_after_staging(tmp_path):
    with pytest.raises(InterruptedError):
        confirm(preview(tmp_path), Mirror(), cancelled=lambda: any(tmp_path.glob("*.part")))
    assert not list(tmp_path.iterdir())


def test_stage_name_collision_leaves_other_file_intact(tmp_path, monkeypatch):
    name = "a" * 32
    prior = tmp_path / (name + ".part")
    prior.write_bytes(b"kept")
    monkeypatch.setattr(area.secrets, "token_hex", lambda _: name)
    with pytest.raises(FileExistsError):
        confirm(preview(tmp_path), Mirror())
    assert prior.read_bytes() == b"kept"


def test_fetch_only_selected_leaf(tmp_path):
    header = tile.deserialize_header(DATA)
    entries = tile.deserialize_directory(DATA[127:header["metadata_offset"]])
    first = tile.serialize_directory(entries[:1])
    second = tile.serialize_directory(entries[1:])
    root = tile.serialize_directory([tile.Entry(0, 0, len(first), 0),
                                     tile.Entry(2, len(first), len(second), 0)])
    meta = DATA[header["metadata_offset"]:header["tile_data_offset"]]
    payload = DATA[header["tile_data_offset"]:]
    leaf = 127 + len(root) + len(meta)
    header.update(root_length=len(root), metadata_offset=127 + len(root),
                  leaf_directory_offset=leaf, leaf_directory_length=len(first) + len(second),
                  tile_data_offset=leaf + len(first) + len(second))
    mirror = Mirror(tile.serialize_header(header) + root + meta + first + second + payload)
    receipt = confirm(preview(tmp_path, (-180, 0, 0, 85)), mirror)
    assert receipt.present == 2 and receipt.contents == 1
    assert (leaf, leaf + len(first) - 1) in mirror.calls
    assert not any(a <= leaf + len(first) <= b for a, b in mirror.calls)


@pytest.mark.parametrize("fields", [{"date": "2020-06-05"}, {"notices": ["unreviewed"]},
                                    {"license": "changed"}])
def test_changed_source_metadata(tmp_path, fields):
    mirror = Mirror(pm({0: A, 2: B}, "pbf", compressed=True, meta=LAYERS | fields))
    with pytest.raises(ValueError):
        confirm(preview(tmp_path), mirror)
    assert len(mirror.calls) == 3 and not list(tmp_path.iterdir())


def test_no_first_range_before_permission(tmp_path):
    mirror = Mirror()
    with pytest.raises(PermissionError):
        confirm(preview(tmp_path), mirror, lambda p: replace(grant(p), network=False))
    with pytest.raises(InterruptedError):
        confirm(preview(tmp_path), mirror, cancelled=lambda: True)
    assert not mirror.calls
