from dataclasses import replace
from types import SimpleNamespace

import pytest

from src.core.geo import place_cache as cache, place_packs as packs
from tests.test_place_packs import RIGHTS, pm, png

KEYS = ((0, 0, 0), (1, 0, 0), (1, 0, 1))


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source.pmtiles"
    path.write_bytes(pm({0: png(), 1: png(1), 2: png(2), 4: b"broken"}))
    with packs.open_pack(path, RIGHTS) as pack:
        yield pack


def review(pack, keys=KEYS, **overrides):
    options = dict(owner="A", root=pack.path.parent, quota=100000)
    return cache.review(pack, keys, **(options | overrides))


def save(pack, plan, cancelled=lambda: False):
    return cache.copy(pack, plan, authorized=lambda p: p == plan, cancelled=cancelled)


def test_review_copy_and_read(source):
    root = source.path.parent
    before = list(root.iterdir())
    plan = review(source, KEYS + KEYS)
    assert list(root.iterdir()) == before
    assert plan.needed == sum(len(png(i)) for i in range(3))
    assert plan.rights.credit == RIGHTS.credit
    assert save(source, plan) == cache.Counts(saved=3, saved_bytes=plan.needed)
    again = review(source)
    assert again.needed == 0
    assert save(source, again) == cache.Counts(present=3)
    for i, key in enumerate(KEYS):
        assert cache.read(again, key, authorized=lambda p: p == again) == png(i)
    assert review(source, owner="B").needed == plan.needed
    for field in ("source", "version", "credit"):
        with packs.open_pack(source.path, replace(RIGHTS, **{field: "other"})) as other:
            assert review(other).needed == plan.needed
            assert save(other, plan).stopped == "refused"


def test_corrupt_and_missing_never_overwrite(source):
    plan = review(source, KEYS + ((1, 1, 1), (1, 1, 0)))
    assert [i.status for i in plan.items[3:]] == ["unavailable", "unreadable"]
    assert save(source, plan).failed == 2
    path = cache._path(plan, KEYS[0])
    path.write_bytes(b"kept")
    again = review(source)
    assert again.items[0].status == "corrupt"
    assert save(source, again) == cache.Counts(present=2, failed=1)
    assert path.read_bytes() == b"kept"
    with pytest.raises(ValueError):
        cache.read(plan, KEYS[0], authorized=lambda _: True)


def test_partial_cancel_and_retry(source):
    plan = review(source)
    result = save(source, plan, lambda: cache._path(plan, KEYS[0]).exists())
    assert result == cache.Counts(saved=1, saved_bytes=len(png()), unattempted=2, stopped="cancelled")
    assert save(source, review(source)) == cache.Counts(
        present=1, saved=2, saved_bytes=len(png(1)) + len(png(2)))


@pytest.mark.parametrize("source_id", [*cache.map_tiles.PROVIDERS, "interactive", "http-cache"])
def test_refuse_upstream(source, source_id):
    with packs.open_pack(source.path, replace(RIGHTS, source=source_id)) as other:
        with pytest.raises(PermissionError):
            review(other)


def test_scope_and_caps(source, monkeypatch):
    for changes in ({"credit": ""}, {"copy": False}):
        with packs.open_pack(source.path, replace(RIGHTS, **changes)) as other:
            with pytest.raises(PermissionError):
                review(other)
    with pytest.raises(ValueError):
        review(source, KEYS * 22)
    plan = review(source)
    assert cache.copy(source, plan, authorized=lambda _: False, cancelled=lambda: False) == (
        cache.Counts(unattempted=3, stopped="refused"))
    assert save(source, review(source, limit=0)) == cache.Counts(unattempted=3, stopped="limit")
    assert save(source, review(source, quota=len(png()))) == (
        cache.Counts(saved=1, saved_bytes=len(png()), unattempted=2, stopped="space"))
    monkeypatch.setattr(cache.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    assert save(source, review(source)) == cache.Counts(present=1, unattempted=2, stopped="space")


def test_no_replace_race(source, monkeypatch):
    promote = cache.files.promote

    def competing(part, final):
        final.write_bytes(b"another copy")
        promote(part, final)

    monkeypatch.setattr(cache.files, "promote", competing)
    plan = review(source, KEYS[:1])
    assert save(source, plan) == cache.Counts(failed=1)
    assert cache._path(plan, KEYS[0]).read_bytes() == b"another copy"
