"""Offline case references to selected, redacted local evidence.

The case contains summaries and provenance, never a copy of source bytes.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal


Kind = Literal["packet", "inventory", "map", "mesh"]
_KINDS = {"packet", "inventory", "map", "mesh"}
_FORMAT = "cc-case-index/1"


def _text(value: str) -> str:
    if type(value) is not str or not value or not value.isprintable():
        raise ValueError("Expected nonempty printable text")
    return value


def _relative_path(value: str) -> str:
    _text(value)
    path = PurePosixPath(value)
    if ("\\" in value or ":" in value or "//" in value or path.is_absolute()
            or PureWindowsPath(value).is_absolute() or not path.parts or path.parts[0] == "."
            or any(part in ("..", "") or part.rstrip(". ") != part or re.fullmatch(
                r"(?i)(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part)
                for part in value.split("/"))):
        raise ValueError("Evidence paths must be local relative paths")
    return value


def _digest(path: Path) -> str:
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            checksum.update(chunk)
    return checksum.hexdigest()


def _source_path(root: Path, relative: str) -> Path:
    path = (root / _relative_path(relative)).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError("Evidence path escapes the case root")
    return path


def _id(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class SourceSpec:
    kind: Kind
    path: str
    parser_version: str
    time_basis: str

    def __post_init__(self) -> None:
        if self.kind not in _KINDS:
            raise ValueError("Unknown evidence kind")
        _relative_path(self.path)
        _text(self.parser_version)
        _text(self.time_basis)


@dataclass(frozen=True, slots=True)
class RecordSpec:
    source: int
    locator: str
    summary: str
    observed_at: str | None = None

    def __post_init__(self) -> None:
        if type(self.source) is not int or self.source < 0:
            raise ValueError("Invalid source number")
        _text(self.locator)
        _text(self.summary)
        if self.observed_at is not None:
            _text(self.observed_at)


@dataclass(frozen=True, slots=True)
class CaseSource:
    id: str
    kind: Kind
    path: str
    digest: str
    parser_version: str
    time_basis: str


@dataclass(frozen=True, slots=True)
class CaseRecord:
    id: str
    source_id: str
    locator: str
    summary: str
    observed_at: str | None


@dataclass(frozen=True, slots=True)
class SourceVerification:
    source: CaseSource
    status: Literal["verified", "changed", "missing"]


class CaseIndex:
    def __init__(self, sources: tuple[CaseSource, ...], records: tuple[CaseRecord, ...]):
        self.sources = sources
        self.records = records

    @classmethod
    def create(cls, case_path: Path, root: Path, sources: tuple[SourceSpec, ...],
               records: tuple[RecordSpec, ...]) -> CaseIndex:
        root = Path(root).resolve()
        if type(sources) is not tuple or type(records) is not tuple:
            raise ValueError("Sources and records must be tuples")
        if any(type(item) is not SourceSpec for item in sources):
            raise ValueError("Invalid source specification")
        if any(type(item) is not RecordSpec for item in records):
            raise ValueError("Invalid record specification")
        indexed = []
        for number, spec in enumerate(sources):
            path = _source_path(root, spec.path)
            digest = _digest(path)
            indexed.append(CaseSource(_id(number, spec.path, digest, spec.parser_version,
                                          spec.time_basis), spec.kind, spec.path, digest,
                                      spec.parser_version, spec.time_basis))
        rows = []
        for number, spec in enumerate(records):
            if spec.source >= len(indexed):
                raise ValueError("Record names an absent source")
            source_id = indexed[spec.source].id
            rows.append(CaseRecord(_id(source_id, spec.locator, number), source_id,
                                   spec.locator, spec.summary, spec.observed_at))
        if any(_digest(_source_path(root, source.path)) != source.digest for source in indexed):
            raise ValueError("Evidence changed during case creation")
        case = cls(tuple(indexed), tuple(rows))
        with Path(case_path).open("x", encoding="utf-8") as output:
            output.write(case.json() + "\n")
        return case

    @classmethod
    def open(cls, case_path: Path) -> CaseIndex:
        document = json.loads(Path(case_path).read_text(encoding="utf-8"))
        if type(document) is not dict or set(document) != {"format", "sources", "records"}:
            raise ValueError("Invalid case document")
        if document["format"] != _FORMAT or type(document["sources"]) is not list or type(document["records"]) is not list:
            raise ValueError("Unsupported case format")
        sources = tuple(CaseSource(**entry) for entry in document["sources"])
        records = tuple(CaseRecord(**entry) for entry in document["records"])
        for number, source in enumerate(sources):
            SourceSpec(source.kind, source.path, source.parser_version, source.time_basis)
            if not re.fullmatch(r"[0-9a-f]{64}", source.digest) or source.id != _id(
                    number, source.path, source.digest, source.parser_version, source.time_basis):
                raise ValueError("Invalid source identity")
        ids = {source.id for source in sources}
        for number, row in enumerate(records):
            RecordSpec(0, row.locator, row.summary, row.observed_at)
            if row.source_id not in ids or row.id != _id(row.source_id, row.locator, number):
                raise ValueError("Invalid record identity")
        return cls(sources, records)

    def verify(self, root: Path) -> tuple[SourceVerification, ...]:
        result = []
        for source in self.sources:
            path = _source_path(Path(root).resolve(), source.path)
            try:
                actual = _digest(path)
            except FileNotFoundError:
                status = "missing"
            else:
                status = "verified" if actual == source.digest else "changed"
            result.append(SourceVerification(source, status))
        return tuple(result)

    def to_dict(self) -> dict:
        return {"format": _FORMAT, "sources": [asdict(source) for source in self.sources],
                "records": [asdict(row) for row in self.records]}

    def json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=True, separators=(",", ":"))


class CaseReport:
    def __init__(self, case: CaseIndex, verification: tuple[SourceVerification, ...]):
        if tuple(item.source for item in verification) != case.sources:
            raise ValueError("Verification does not match the case")
        self.case = case
        self.verification = verification

    def to_dict(self) -> dict:
        statuses = {item.source.id: item.status for item in self.verification}
        counts = {"verified": 0, "changed": 0, "missing": 0}
        for item in self.verification:
            counts[item.status] += 1
        return {"format": "cc-case-report/1", "sources": [
            {**asdict(item.source), "status": item.status} for item in self.verification],
            "records": [{**asdict(row), "status": statuses[row.source_id]}
                        for row in self.case.records],
            "omitted_records": sum(statuses[row.source_id] != "verified"
                                   for row in self.case.records),
            "source_counts": counts}

    def json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=True)

    def text(self) -> str:
        report = self.to_dict()
        lines = ["Case report", f"Omitted records: {report['omitted_records']}"]
        for source in report["sources"]:
            lines.append(f"Source {source['id']} | {source['status']} | {source['kind']} | "
                         f"{source['path']} | sha256:{source['digest']} | "
                         f"{source['parser_version']} | {source['time_basis']}")
        for row in report["records"]:
            lines.append(f"{row['id']} | {row['status']} | {row['locator']} | {row['summary']}")
        return "\n".join(lines) + "\n"

    def html(self) -> str:
        report = self.to_dict()
        source_rows = "".join("<tr>" + "".join(
            f"<td>{html.escape(str(source[key]), quote=True)}</td>"
            for key in ("id", "status", "kind", "path", "digest", "parser_version", "time_basis"))
            + "</tr>" for source in report["sources"])
        rows = "".join("<tr>" + "".join(
            f"<td>{html.escape(str(row[key]), quote=True)}</td>"
            for key in ("id", "status", "locator", "summary")) + "</tr>"
            for row in report["records"])
        return ("<!doctype html><html><head><meta charset=\"utf-8\"><title>Case report</title>"
                "</head><body><h1>Case report</h1><p>Omitted records: "
                f"{report['omitted_records']}</p><h2>Sources</h2><table>{source_rows}</table>"
                f"<h2>Records</h2><table>{rows}</table></body></html>")
