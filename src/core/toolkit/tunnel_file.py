"""Metadata-only reader for LORA Tunnel JSONL recorder sessions.

Version 1 is a newline-terminated sequence of one ``session`` record, zero
or more ``receive`` records, and one ``close`` record. The session requires
``version`` (integer 1), ``model`` (one of the supported model identifiers),
and a nonempty ``recorder_version``. Each receive requires ``record`` only.
The close requires nonnegative integer ``received``, ``dropped``, and
``write_faults`` plus boolean ``closed``. These fields are required for Wio
L2 Pro, Heltec V4-R8, and Cardputer ADV alike. Other fields are ignored and
never copied into the result. A closed session is clean only when the close
record is intact, counts agree, and both loss counters are zero.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import TextIO


MAX_LINE_CHARS = 64 * 1024
MAX_RECORDS = 1_000_000
MODELS = frozenset({"Wio L2 Pro", "Heltec V4-R8", "Cardputer ADV"})


class TunnelFileError(ValueError):
    """A session has an unsupported or invalid recorder structure."""


@dataclass(frozen=True)
class TunnelSummary:
    model: str
    recorder_version: str
    receive_total: int
    dropped: int | None
    write_faults: int | None
    close_state: str

    @property
    def clean(self) -> bool:
        return (self.close_state == "closed" and self.dropped == 0
                and self.write_faults == 0)


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise TunnelFileError("duplicate JSON field")
        result[key] = value
    return result


def _count(record: dict[str, object], name: str) -> int:
    value = record.get(name)
    if type(value) is not int or value < 0:
        raise TunnelFileError(f"invalid {name} count")
    return value


def parse_tunnel_file(stream: TextIO) -> TunnelSummary:
    """Read one session without returning message contents or raw records."""
    header: dict[str, object] | None = None
    footer: dict[str, object] | None = None
    receive_total = 0
    torn = False
    records = 0

    while line := stream.readline(MAX_LINE_CHARS + 1):
        if len(line) > MAX_LINE_CHARS:
            raise TunnelFileError("JSONL line exceeds limit")
        records += 1
        if records > MAX_RECORDS:
            raise TunnelFileError("too many JSONL records")
        if not line.endswith("\n"):
            torn = True
            break
        try:
            item = json.loads(line, object_pairs_hook=_unique_pairs)
        except (ValueError, TypeError) as exc:
            raise TunnelFileError("invalid JSONL record") from exc
        if not isinstance(item, dict):
            raise TunnelFileError("JSONL record must be an object")
        kind = item.get("record")
        if header is None:
            if kind != "session":
                raise TunnelFileError("session header required")
            if type(item.get("version")) is not int or item["version"] != 1:
                raise TunnelFileError("unsupported recorder format version")
            if not isinstance(item.get("model"), str) or item["model"] not in MODELS:
                raise TunnelFileError("unsupported source model")
            version = item.get("recorder_version")
            if not isinstance(version, str) or not version.strip():
                raise TunnelFileError("recorder version required")
            header = item
        elif footer is not None:
            raise TunnelFileError("record after close")
        elif kind == "receive":
            receive_total += 1
        elif kind == "close":
            _count(item, "received")
            _count(item, "dropped")
            _count(item, "write_faults")
            if type(item.get("closed")) is not bool:
                raise TunnelFileError("close state required")
            footer = item
        else:
            raise TunnelFileError("unknown session record")

    if header is None:
        raise TunnelFileError("session header required")
    if torn or footer is None:
        state = "torn" if torn else "missing_footer"
        return TunnelSummary(header["model"], header["recorder_version"],
                             receive_total, None, None, state)
    state = "closed" if footer["closed"] else "open"
    if footer["received"] != receive_total:
        state = "torn"
    return TunnelSummary(header["model"], header["recorder_version"],
                         receive_total, footer["dropped"],
                         footer["write_faults"], state)
