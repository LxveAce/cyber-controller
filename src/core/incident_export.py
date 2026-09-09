"""Export a self-contained, redacted IncidentReport. Preview and output use the same fixed
fields, independent of the source file and screen views.

Omit names and paths, addresses, coordinates, node and source IDs, raw strings and arbitrary
type text throughout. Known categories use fixed CC labels. Unknown ones export as
``unsupported`` with only the position and a fixed reason. Preserve coverage and clock
uncertainty so the report cannot imply an all-clear. No external resources or executable
links.
"""
from __future__ import annotations

import json
from typing import Any, Dict

from src.core.incident_import import IncidentReport

EXPORT_FORMAT = "cc-incident-report-v1"


def export_projection(report: IncidentReport) -> Dict[str, Any]:
    """Use the same fields for preview and bytes. Keep only the file digest, coverage, clock
    uncertainty, admitted positions with fixed labels and claimed clocks, and unsupported or
    malformed positions with fixed reasons. No raw data or identifiers.
    """
    return {
        "format": EXPORT_FORMAT,
        "report_identity": {"file_sha256": report.file_sha256, "file_bytes": report.file_bytes},
        "coverage": {
            **report.counts,
            "truncated": report.truncated,
            "truncation_reason": report.truncation_reason,
            "final_line_without_newline": report.final_line_without_newline,
        },
        "clock_uncertainty": dict(report.clock_uncertainty),
        "events": [{"line": e.line, "category": e.category, "ts": e.ts, "epoch": e.epoch}
                   for e in report.events],
        "unsupported": [{"line": u["line"], "reason": u["reason"]} for u in report.unsupported],
        "malformed": [{"line": m["line"], "reason": m["reason"]} for m in report.malformed],
    }


def export_preview(report: IncidentReport) -> Dict[str, Any]:
    """Preview the exact fixed fields written to the export."""
    return export_projection(report)


def export_bytes(report: IncidentReport) -> bytes:
    """Serialize the projection to self-contained JSON bytes. ``ensure_ascii`` keeps the output portable; the
    projection carries no external resource, URL, or executable link."""
    return json.dumps(export_projection(report), ensure_ascii=True, sort_keys=True, indent=2).encode("utf-8")
