"""Offline report exports keep citations and counts without sharing source content."""

import json

import pytest

from src.core.toolkit.case_index import CaseIndex, RecordSpec, SourceSpec
from src.core.toolkit.case_report import CaseReport, Exclusion, Finding, verify_bundle


def test_multisource_report_reopens_and_detects_changed_member(tmp_path):
    planted = "SECRET-TOKEN-123 <script>alert('bad')</script> user@example.org 12.345678,-98.765432"
    for name in ("alpha.json", "beta.json"):
        (tmp_path / name).write_text(planted, encoding="utf-8")
    case_file = tmp_path / "case.json"
    CaseIndex.create(case_file, tmp_path,
                            (SourceSpec("packet", "alpha.json", "packet/2", "UTC"),
                             SourceSpec("map", "beta.json", "map/1", "UTC")),
                            (RecordSpec(0, "precise:12.345678,-98.765432", planted),
                             RecordSpec(1, "private-id-123", planted),
                             RecordSpec(1, "third", planted)))
    reopened = CaseIndex.open(case_file)
    report = CaseReport(reopened, tmp_path,
                        (Finding(reopened.records[0].id, "observation", "low"),
                         Finding(reopened.records[1].id, "discrepancy", "high")),
                        (Exclusion(reopened.records[2].id, "privacy"),))
    folder = tmp_path / "export"
    manifest = report.save(folder)
    parsed = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert parsed["coverage"] == {"verified_sources": 2, "changed_sources": 0,
                                   "missing_sources": 0, "included_records": 2,
                                   "omitted_records": 1, "findings": 2}
    assert len(parsed["sources"]) == 2
    assert {item["kind"] for item in parsed["findings"]} == {"observation", "discrepancy"}
    assert parsed["omissions"][0]["reason"] == "privacy"
    assert verify_bundle(folder)
    assert set(manifest["files"]) == {"report.txt", "report.html", "report.json"}
    for name in ("report.txt", "report.html"):
        rendered = (folder / name).read_text(encoding="utf-8")
        for key, value in parsed["coverage"].items():
            label = f"{key}={value}" if name.endswith(".txt") else f"{key}: {value}"
            assert label in rendered
    for name in manifest["files"]:
        content = (folder / name).read_text(encoding="utf-8")
        for forbidden in (planted, "SECRET-TOKEN-123", "user@example.org", "12.345678",
                          "private-id-123", "<script>", "alpha.json", "beta.json"):
            assert forbidden not in content
        for source in reopened.sources:
            assert source.id in content
            assert source.digest in content
    page = (folder / "report.html").read_text(encoding="utf-8")
    assert "default-src 'none'" in page
    assert "<a " not in page and "<script" not in page
    (folder / "report.html").write_text(page + "tampered", encoding="utf-8")
    assert not verify_bundle(folder)


def test_changed_source_omits_its_records_and_findings(tmp_path):
    source = tmp_path / "source.json"
    source.write_text("original", encoding="utf-8")
    case = CaseIndex.create(tmp_path / "case.json", tmp_path,
                            (SourceSpec("inventory", "source.json", "inventory/1", "UTC"),),
                            (RecordSpec(0, "row/1", "selected"),))
    source.write_text("changed", encoding="utf-8")
    data = CaseReport(CaseIndex.open(tmp_path / "case.json"), tmp_path,
                      (Finding(case.records[0].id, "correlation", "medium"),)).to_dict()
    assert data["coverage"]["changed_sources"] == 1
    assert data["coverage"]["omitted_records"] == 1
    assert data["coverage"]["findings"] == 0
    assert data["omissions"][0]["reason"] == "source_changed"


def test_rejects_invalid_or_conflicting_entries(tmp_path):
    source = tmp_path / "source.json"
    source.write_text("safe", encoding="utf-8")
    case = CaseIndex.create(tmp_path / "case.json", tmp_path,
                            (SourceSpec("mesh", "source.json", "mesh/1", "UTC"),),
                            (RecordSpec(0, "row/1", "summary"),))
    with pytest.raises(ValueError):
        Finding(case.records[0].id, "invented", "high")
    with pytest.raises(ValueError):
        CaseReport(case, tmp_path, (Finding("missing", "observation", "low"),))
    with pytest.raises(ValueError):
        CaseReport(case, tmp_path, (Finding(case.records[0].id, "observation", "low"),),
                   (Exclusion(case.records[0].id, "privacy"),))
