import copy
from dataclasses import replace

import pytest

from src.core.drive import legacy_folder as old
from tests import drive_folders as drives


def no_cache(*args):
    pytest.fail("recovery retained the physical stream")


def test_projection_reads_only_the_overlap(tmp_path, monkeypatch):
    folder = old.read_folder(drives.journal_conflict(tmp_path))
    monkeypatch.setattr(old, "_physical", no_cache)
    assert len(old.recovered_rows(folder, "observations")) == 1
    assert old.recovered_rows(folder, "alerts") == ()
    assert old.recovered_rows(folder, "mesh_packets") == ()
    assert old.recovered_manifest(folder, now=1700001000).parts == folder.manifest.parts
    assert not old._cache_for(folder).streams


def test_projected_part_selector(tmp_path):
    folder = old.read_folder(drives.crash_after_journal(tmp_path))
    manifest = old.recovered_manifest(folder, now=1700001000)
    original = old.part_of(folder)
    select = old.part_of(folder, manifest=manifest)
    lines = [*old.file_lines(folder, "observations")]
    lines.append(old.Line(3, old.recovered_rows(folder, "observations")[0]))
    assert list(map(original, lines)) == [1, 1, None]
    assert list(map(select, lines)) == [1, 1, 2]
    with pytest.raises(ValueError, match="read_folder"):
        old.part_of(copy.copy(folder))
    with pytest.raises(ValueError):
        old.part_of(folder, manifest=replace(manifest, id="20261201-000000"))
