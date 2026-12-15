"""Saved decoder jobs and their append-only output."""

import json
from collections.abc import Iterator
from dataclasses import fields, replace
from pathlib import Path

from src.core.field import files
from src.core.field.codec import Page, csv_field, integer, pattern
from src.core.field.sdr import DecoderJob, DecoderRecord


_job_id = pattern(r"[a-f0-9]{32}")


class JobStore:
    def __init__(self, root: Path):
        self.root = root
        self._bookmarks: dict[str, tuple[int, int]] = {}

    def create(self, job: DecoderJob) -> None:
        folder = self.root / _job_id(job.id)
        folder.mkdir(parents=True)
        files.append_bytes(folder / "output.txt", b"")
        files.append_bytes(folder / "records.jsonl", b"")
        self.save(job)

    def save(self, job: DecoderJob) -> None:
        path = self.root / _job_id(job.id) / "job.json"
        files.atomic_write(path, json.dumps(job.to_json()).encode())

    def delete(self, job_id: str) -> None:
        folder = self.root / _job_id(job_id)
        if (folder.is_symlink() or folder.is_junction()
                or folder.resolve().parent != self.root.resolve()):
            raise ValueError("Invalid decoder job folder.")
        files.remove_tree(folder, reason="The user requested deletion of this finished decoder job.")
        self._bookmarks.pop(job_id, None)

    def load(self) -> Iterator[DecoderJob]:
        for folder in self.root.glob("*"):
            try:
                _job_id(folder.name)
                if folder.is_symlink() or folder.is_junction():
                    continue
                job = DecoderJob.from_json(json.loads((folder / "job.json").read_bytes()))
                if job.id != folder.name:
                    continue
                if job.state not in ("ended", "failed"):
                    with (folder / "records.jsonl").open("rb") as stream:
                        count = sum(line.endswith(b"\n") for line in stream)
                    job = replace(job, state="failed", records=count,
                                  end_words="The decoder stopped before it saved its status.")
            except (OSError, ValueError, RecursionError):
                continue
            yield job

    def output(self, job_id: str, line: str) -> None:
        files.append_lines(self.root / _job_id(job_id) / "output.txt", [line])

    def append(self, record: DecoderRecord) -> None:
        files.append_lines(self.root / _job_id(record.job_id) / "records.jsonl",
                           [json.dumps(record.to_json())])

    def _rows(self, job: DecoderJob, cursor: int, end: int) -> Iterator[dict]:
        if cursor >= end:
            return
        with (self.root / _job_id(job.id) / "records.jsonl").open("rb") as stream:
            seq, offset = self._bookmarks.get(job.id, (0, 0))
            if seq <= cursor:
                stream.seek(offset)
            else:
                seq = 0
            for _ in range(seq, cursor):
                if not stream.readline():
                    raise ValueError("Incomplete decoder records.")
            for expected in range(cursor + 1, end + 1):
                row = DecoderRecord.from_json(json.loads(stream.readline()))
                if row.job_id != job.id or row.seq != expected:
                    raise ValueError("Invalid decoder record sequence.")
                yield row.to_json()
            self._bookmarks[job.id] = end, stream.tell()

    def records(self, job: DecoderJob, cursor: int, limit: int) -> Page:
        start = min(integer(cursor), job.records)
        end = min(start + min(integer(limit, 1), 500), job.records)
        return Page(list(self._rows(job, start, end)), end, job.dropped)

    def export(self, job: DecoderJob, fmt: str) -> Iterator[bytes]:
        rows = self._rows(job, 0, job.records)
        if fmt == "jsonl":
            return ((json.dumps(row) + "\n").encode() for row in rows)
        if fmt == "csv":
            return _csv(rows)
        raise ValueError("Choose CSV or JSON lines.")


def _csv(rows: Iterator[dict]) -> Iterator[bytes]:
    columns = [field.name for field in fields(DecoderRecord)]
    yield (",".join(map(csv_field, columns)) + "\r\n").encode()
    for row in rows:
        row["fields"] = json.dumps(row["fields"])
        yield (",".join(csv_field(row[key]) for key in columns) + "\r\n").encode(errors="replace")
