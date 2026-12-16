"""Deterministic, local exports of a case index without source payloads."""

from __future__ import annotations

import hashlib
import html
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from src.core.toolkit.case_index import CaseIndex


FindingKind = Literal["observation", "discrepancy", "correlation"]
Severity = Literal["info", "low", "medium", "high"]
ExclusionReason = Literal["privacy", "duplicate", "irrelevant", "unsupported"]
_KINDS = {"observation", "discrepancy", "correlation"}
_SEVERITIES = {"info", "low", "medium", "high"}
_REASONS = {"privacy", "duplicate", "irrelevant", "unsupported"}
_DESCRIPTIONS = {
    "observation": "An indexed observation was selected for review.",
    "discrepancy": "An indexed discrepancy was selected for review.",
    "correlation": "An indexed correlation was selected for review.",
}
_NAMES = ("report.txt", "report.html", "report.json")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True, slots=True)
class Finding:
    record_id: str
    kind: FindingKind
    severity: Severity

    def __post_init__(self) -> None:
        if self.kind not in _KINDS or self.severity not in _SEVERITIES:
            raise ValueError("Unknown finding type or severity")


@dataclass(frozen=True, slots=True)
class Exclusion:
    record_id: str
    reason: ExclusionReason

    def __post_init__(self) -> None:
        if self.reason not in _REASONS:
            raise ValueError("Unknown exclusion reason")


class CaseReport:
    def __init__(self, case: CaseIndex, root: Path, findings: tuple[Finding, ...],
                 exclusions: tuple[Exclusion, ...] = ()) -> None:
        if not isinstance(case, CaseIndex) or type(findings) is not tuple or type(exclusions) is not tuple:
            raise ValueError("Expected a case and tuple inputs")
        if any(type(item) is not Finding for item in findings) or any(
                type(item) is not Exclusion for item in exclusions):
            raise ValueError("Invalid report entry")
        records = {row.id: row for row in case.records}
        if any(item.record_id not in records for item in (*findings, *exclusions)):
            raise ValueError("Entry names an absent record")
        if len({item.record_id for item in findings}) != len(findings) or len({
                item.record_id for item in exclusions}) != len(exclusions):
            raise ValueError("Duplicate report entry")
        if {item.record_id for item in findings} & {item.record_id for item in exclusions}:
            raise ValueError("A finding cannot also be excluded")
        self.case = case
        self.root = Path(root)
        self.findings = findings
        self.exclusions = exclusions

    def to_dict(self) -> dict:
        verification = self.case.verify(self.root)
        status = {item.source.id: item.status for item in verification}
        records = {row.id: row for row in self.case.records}
        excluded = {item.record_id: item.reason for item in self.exclusions}
        coverage = {"verified_sources": 0, "changed_sources": 0, "missing_sources": 0,
                    "included_records": 0, "omitted_records": 0, "findings": 0}
        sources = []
        for item in verification:
            source = item.source
            coverage[item.status + "_sources"] += 1
            parser = source.parser_version if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*/[0-9]+", source.parser_version) else "unreported"
            sources.append({"citation": source.id, "kind": source.kind,
                            "sha256": source.digest, "parser_version": parser,
                            "status": item.status})
        omissions = []
        for row in self.case.records:
            reason = "source_" + status[row.source_id] if status[row.source_id] != "verified" else excluded.get(row.id)
            if reason:
                coverage["omitted_records"] += 1
                omissions.append({"record": row.id, "source": row.source_id, "reason": reason})
            else:
                coverage["included_records"] += 1
        listed = []
        for finding in self.findings:
            row = records[finding.record_id]
            if status[row.source_id] != "verified":
                continue
            listed.append({"record": row.id, "source": row.source_id,
                           "kind": finding.kind, "severity": finding.severity,
                           "description": _DESCRIPTIONS[finding.kind]})
        coverage["findings"] = len(listed)
        return {"format": "cc-case-export/1", "coverage": coverage, "sources": sources,
                "findings": listed, "omissions": omissions}

    def json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n"

    def text(self) -> str:
        return self._text(self.to_dict())

    @staticmethod
    def _text(data: dict) -> str:
        lines = ["Case report", "Coverage: " + ", ".join(
            f"{key}={value}" for key, value in data["coverage"].items())]
        for source in data["sources"]:
            lines.append("Source {citation}: {kind}, {status}, sha256:{sha256}, parser {parser_version}".format(**source))
        for finding in data["findings"]:
            lines.append("Finding {kind} ({severity}), record {record}, source {source}: {description}".format(**finding))
        for omission in data["omissions"]:
            lines.append("Omitted record {record}, source {source}: {reason}".format(**omission))
        return "\n".join(lines) + "\n"

    def html(self) -> str:
        return self._html(self.to_dict())

    @staticmethod
    def _html(data: dict) -> str:
        esc = lambda value: html.escape(str(value), quote=True)
        lines = ["<!doctype html><html><head><meta charset=\"utf-8\">",
                 "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; base-uri 'none'; form-action 'none'\">",
                 "<title>Case report</title></head><body><h1>Case report</h1>",
                 "<h2>Coverage</h2><ul>"]
        for key, value in data["coverage"].items():
            lines.append(f"<li>{esc(key)}: {esc(value)}</li>")
        lines.append("</ul><h2>Sources</h2><ul>")
        for source in data["sources"]:
            lines.append("<li>" + esc("{citation}: {kind}, {status}, sha256:{sha256}, parser {parser_version}".format(**source)) + "</li>")
        lines.append("</ul><h2>Findings</h2><ul>")
        for finding in data["findings"]:
            lines.append("<li>" + esc("{kind} ({severity}), record {record}, source {source}: {description}".format(**finding)) + "</li>")
        lines.append("</ul><h2>Omissions</h2><ul>")
        for omission in data["omissions"]:
            lines.append("<li>" + esc("record {record}, source {source}: {reason}".format(**omission)) + "</li>")
        lines.append("</ul></body></html>")
        return "\n".join(lines) + "\n"

    def save(self, directory: Path) -> dict:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        data = self.to_dict()
        payloads = {"report.txt": self._text(data).encode("utf-8"),
                    "report.html": self._html(data).encode("utf-8"),
                    "report.json": (json.dumps(data, sort_keys=True, ensure_ascii=True,
                                                separators=(",", ":")) + "\n").encode("utf-8")}
        manifest = {"format": "cc-case-manifest/1", "files": {
            name: {"sha256": _sha(payloads[name]), "bytes": len(payloads[name])}
            for name in _NAMES}}
        if any((directory / name).exists() for name in (*_NAMES, "manifest.json")):
            raise FileExistsError("Report already exists")
        for name in _NAMES:
            with (directory / name).open("xb") as output:
                output.write(payloads[name])
        with (directory / "manifest.json").open("x", encoding="utf-8") as output:
            output.write(json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n")
        return manifest


def verify_bundle(directory: Path) -> bool:
    directory = Path(directory)
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("format") != "cc-case-manifest/1" or set(manifest.get("files", {})) != set(_NAMES):
            return False
        for name in _NAMES:
            data = (directory / name).read_bytes()
            entry = manifest["files"][name]
            if entry != {"sha256": _sha(data), "bytes": len(data)}:
                return False
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return False
    return True
