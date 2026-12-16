"""Synthetic, offline case references and inert report exports."""

import json

import pytest

from src.core.toolkit.case_index import CaseIndex, CaseReport, RecordSpec, SourceSpec


def test_reopen_keeps_source_and_record_identity_and_verifies_each_source(tmp_path):
    (tmp_path / "redacted-packets.json").write_text("one", encoding="utf-8")
    (tmp_path / "inventory.json").write_text("one", encoding="utf-8")
    specs = (SourceSpec("packet", "redacted-packets.json", "packet/2", "UTC"),
             SourceSpec("inventory", "inventory.json", "inventory/3", "local"))
    rows = (RecordSpec(0, "rows/1", "Same row", "2026-01-02T03:04:05Z"),
            RecordSpec(1, "rows/1", "Same row", "2026-01-02T03:04:05Z"),
            RecordSpec(0, "rows/1", "Same row", "2026-01-02T03:04:05Z"))
    path = tmp_path / "case.json"
    original = CaseIndex.create(path, tmp_path, specs, rows)
    saved = path.read_bytes()
    reopened = CaseIndex.open(path)
    assert reopened.to_dict() == original.to_dict()
    assert len({row.id for row in reopened.records}) == 3
    assert reopened.records[0].source_id != reopened.records[1].source_id
    assert [item.status for item in reopened.verify(tmp_path)] == ["verified", "verified"]
    assert path.read_bytes() == saved

    (tmp_path / "redacted-packets.json").write_text("changed", encoding="utf-8")
    (tmp_path / "inventory.json").unlink()
    verification = reopened.verify(tmp_path)
    assert [item.status for item in verification] == ["changed", "missing"]
    report = CaseReport(reopened, verification)
    assert report.to_dict()["omitted_records"] == 3
    assert report.to_dict()["source_counts"] == {"verified": 0, "changed": 1, "missing": 1}
    assert [row["status"] for row in json.loads(report.json())["records"]] == [
        "changed", "missing", "changed"]
    assert "Omitted records: 3" in report.text()
    assert "sha256:" in report.text()
    assert path.read_bytes() == saved


def test_report_html_escapes_summary_and_has_no_active_content(tmp_path):
    (tmp_path / "mesh.json").write_text("{}", encoding="utf-8")
    case = CaseIndex.create(tmp_path / "case.json", tmp_path,
                            (SourceSpec("mesh", "mesh.json", "mesh/1", "UTC"),),
                            (RecordSpec(0, "line/1", '<script>alert("x")</script>'),))
    page = CaseReport(case, case.verify(tmp_path)).html()
    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    assert "<a " not in page
    assert case.sources[0].digest in page


@pytest.mark.parametrize("path", [
    "/tmp/file", "C:/case/file", "C:\\case\\file", "../file", "a/../file",
    "https://example.org/file", "file://host/file", "//server/share", "a\\b", ".",
    "CON", "folder/COM1.txt", "folder/trailing.",
])
def test_rejects_absolute_remote_and_escaping_references(path):
    with pytest.raises(ValueError):
        SourceSpec("map", path, "map/1", "UTC")


def test_rejects_symlink_outside_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    link = root / "linked.json"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks unavailable")
    with pytest.raises(ValueError, match="escapes"):
        CaseIndex.create(root / "case.json", root,
                         (SourceSpec("map", "linked.json", "map/1", "UTC"),), ())


def test_does_not_replace_existing_case(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    real = root / "real.json"
    real.write_text("{}", encoding="utf-8")
    path = root / "case.json"
    CaseIndex.create(path, root, (SourceSpec("map", "real.json", "map/1", "UTC"),), ())
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        CaseIndex.create(path, root, (SourceSpec("map", "real.json", "map/1", "UTC"),), ())
    assert path.read_bytes() == before
