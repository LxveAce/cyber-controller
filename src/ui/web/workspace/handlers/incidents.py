"""Local incident reports and the references a person pairs with them."""

import json
import re
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from typing import Annotated

from src.core import incident_import
from src.ui.web import incident_workspace_api

from ..kit import staging
from ..kit.commands import FileRef, Limit, Need, Panel, Refused, Shown
from ..kit.web_context import STAGED

report = Panel("incidents", "report", "Incident report")
case = Panel("incidents", "case", "Case references")
MENU = ("File", "Reports", "Incidents")
LOCAL = (Need("madeHere", "Open Incidents on this computer."),
         Need("localOnly", "Requires local-only access."))
DIGEST = re.compile("[0-9a-f]{64}")
ERRORS = {
    "unsupported-content-type": "Choose a report that can be sent as raw bytes.",
    "length-required": "The file length is unknown. Choose the file again.",
    "payload-too-large": "Choose a report up to 2 MiB.",
    "incomplete-body": "The upload ended early. Choose the file again.",
    "invalid-body": "Could not read the file. Choose another report.",
}


@dataclass(frozen=True)
class IncidentFile:
    file: Annotated[FileRef, Limit(high=incident_import.MAX_FILE_BYTES),
                    Shown(label="Choose incidents.jsonl")]


@dataclass(frozen=True)
class Body:
    text: str
    sha256: str
    size: int


@dataclass(frozen=True)
class Report:
    body: Annotated[Body, Shown(view="incident-report")]


@dataclass(frozen=True)
class CaseFile:
    file: Annotated[FileRef, Limit(high=incident_import.MAX_FILE_BYTES),
                    Shown(label="Choose case export")]


@dataclass(frozen=True)
class Source:
    citation: str
    kind: str
    sha256: str
    status: str


@dataclass(frozen=True)
class Finding:
    record: str
    source: str
    kind: str
    severity: str


@dataclass(frozen=True)
class Case:
    sha256: str
    sources: list[Source]
    findings: list[Finding]


@dataclass(frozen=True)
class Paired:
    case: Annotated[Case, Shown(view="case-references")]


def _staged(call, file):
    owner = staging.Owner(staging.session_id(), call.user, call.document_id,
                          call.command["id"], "file", call.revision)
    with call.services.get(STAGED).borrow(owner, file.key) as item:
        data = item.handle.read(incident_import.MAX_FILE_BYTES + 1)
        if len(data) != item.ref.size or sha256(data).hexdigest() != item.digest:
            raise Refused("conflict", "The file changed. Choose it again.")
        return data, item.digest


@report.query("incidents.preview", label="Choose incidents.jsonl", menu=MENU, load="edit",
              roles=("operator",), context=("document",), needs=LOCAL)
def preview(call, request: IncidentFile) -> Report:
    data, _ = _staged(call, request.file)
    status, body, _ = incident_workspace_api.import_response(
        content_type="application/octet-stream", content_length=len(data),
        read_body=BytesIO(data).read,
    )
    if status != 200:
        code = json.loads(body)["error"]
        raise Refused("invalid", ERRORS.get(code, "Import rejected. Choose another report."))
    return Report(Body(body.decode("utf-8"), sha256(body).hexdigest(), len(body)))


def _references(data, digest):
    value = json.loads(data)
    if (value["format"] != "cc-case-export/1" or not isinstance(value["sources"], list)
            or not isinstance(value["findings"], list)):
        raise ValueError
    sources = []
    citations = set()
    for row in value["sources"]:
        source = Source(row["citation"], row["kind"], row["sha256"], row["status"])
        if (not DIGEST.fullmatch(source.citation) or not DIGEST.fullmatch(source.sha256)
                or source.citation in citations
                or source.kind not in ("inventory", "map", "mesh", "packet")
                or source.status not in ("verified", "changed", "missing")):
            raise ValueError
        citations.add(source.citation)
        sources.append(source)
    findings = []
    records = set()
    for row in value["findings"]:
        finding = Finding(row["record"], row["source"], row["kind"], row["severity"])
        if (not DIGEST.fullmatch(finding.record) or finding.record in records
                or finding.source not in citations
                or finding.kind not in ("observation", "discrepancy", "correlation")
                or finding.severity not in ("info", "low", "medium", "high")):
            raise ValueError
        records.add(finding.record)
        findings.append(finding)
    return Case(digest, sources, findings)


@case.query("incidents.pair", label="Choose case export", menu=MENU, load="edit",
            roles=("operator",), context=("document",), needs=LOCAL)
def pair(call, request: CaseFile) -> Paired:
    data, digest = _staged(call, request.file)
    try:
        return Paired(_references(data, digest))
    except (KeyError, TypeError, ValueError, RecursionError):
        raise Refused("invalid", "Choose a valid cc-case-export/1 file.") from None
