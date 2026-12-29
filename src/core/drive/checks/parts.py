from hashlib import sha256

from src.core.drive import legacy_folder as old
from src.core.field.source import FileKind
from src.core.field.streams import OBSERVATIONS
from src.core.field.survey_keep import CheckResult, Difference, PartNote
from src.core.field.survey_rows import MAX_BODY, object_of

from . import Comparison, logical, same


class _Summary:
    def __init__(self):
        self.count = self.last = 0
        self.positions = sha256()
        self.content = sha256()

    def add(self, line):
        self.count += 1
        self.last = line.ord
        self.positions.update(line.ord.to_bytes(8))
        self.content.update(line.text.encode())
        self.content.update(b"\n")

    def totals(self):
        return self.count, self.positions.digest(), self.content.digest()


def _assigned(pair):
    select = old.part_of(pair.folder, manifest=pair.projected)
    for line in logical(pair.folder, OBSERVATIONS.name):
        index = select(line)
        if line.text is not None:
            yield index, line


def _stored(pair, index):
    return pair.staged.store.lines(pair.staged.session, OBSERVATIONS, part=index)


def _locate(pair, wrong, differences):
    # Each kind advances through its parts in order. Release its batch at the last position.
    readers = {}
    for index, expected in _assigned(pair):
        if index not in wrong or index in differences:
            continue
        if index not in readers:
            readers[index] = _stored(pair, index)
        found = next(readers[index], None)
        if expected != found:
            differences[index] = min(expected.ord, found.ord) if found else expected.ord
            del readers[index]
        elif expected.ord == wrong[index]:
            extra = next(readers.pop(index), None)
            differences[index] = extra.ord if extra else None
    for index in wrong.keys() - differences.keys():
        extra = next(_stored(pair, index), None)
        differences[index] = extra.ord if extra else None


def _assignments(pair, notes, differences):
    parts = pair.projected.parts
    totals = {p.index: _Summary() for p in parts}
    gap = pair.projected.next_index() > len(parts) + 1
    for index, line in _assigned(pair):
        if index is not None:
            totals[index].add(line)
        elif gap and not notes:
            notes.append(PartNote("unassigned", None, line.ord))
    wrong = {}
    for part in parts:
        index = part.index
        found = _Summary()
        for line in _stored(pair, index):
            if line.text is None:
                differences[index] = line.ord
                break
            found.add(line)
        if totals[index].totals() != found.totals():
            wrong[index] = totals[index].last
    if wrong:
        _locate(pair, wrong, differences)
    return totals, gap


def _matches(data, line, incomplete):
    if line.text is None:
        return False
    row = object_of(line.text)
    if incomplete:
        row.pop("seq", None)
    return same(data, row)


def _coverage(path, part, rows, forward):
    incomplete = part is not None and part.state == "incomplete"
    number = 0
    old._check_path(path, "recording part")
    with path.open("rb") as stream:
        while raw := stream.readline(MAX_BODY + 2):
            number += 1
            data = object_of(raw) if len(raw) <= MAX_BODY + 1 and raw.endswith(b"\n") else None
            if data is None:
                return number
            if incomplete:
                data.pop("seq", None)
            for line in rows:
                if _matches(data, line, incomplete):
                    break
                if not forward:
                    return number
            else:
                return number
    if part and not incomplete and number != part.rows:
        return min(number, part.rows) + 1
    if not forward and next(rows, None):
        return number + 1


def _number(name):
    digits = name[5:-6].lstrip("0") or "0"
    return len(digits), digits


def check(pair: Comparison) -> CheckResult:
    notes, differences = [], {}
    totals, gap = _assignments(pair, notes, differences)
    files = {item.name: item for item in pair.folder.files
             if old._role(item.name) == "recording part"}
    listed = {}
    for p in pair.projected.parts:
        total = totals[p.index]
        if p.kind == FileKind.CC_JSON:
            if p.filename in files:
                listed[p.filename] = p
            else:
                kind = ("missing_unknown" if not p.sha256 else
                        "missing_match" if total.content.hexdigest() == p.sha256
                        else "missing_mismatch")
                notes.append(PartNote(kind, p.index))
        if total.count < p.rows:
            notes.append(PartNote("short", p.index))
    # Gaps and torn positions can put a file's rows outside the part the reader assigns.
    forward = (gap or files.keys() != listed.keys() or pair.folder.interrupted
               or any(p.state == "incomplete" for p in listed.values())
               or any(f.torn and f.name == "observations.jsonl" for f in pair.staged.files))
    remaining = (line for _, line in _assigned(pair))
    for name in sorted(files, key=_number):
        part = listed.get(name)
        length, digits = _number(name)
        index = part.index if part else (int(digits) if length <= 19 else 0)
        if (not forward and totals[index].count == part.rows
                and files[name].sha256 == part.sha256 == totals[index].content.hexdigest()):
            continue
        rows = remaining if forward else _stored(pair, index)
        line = _coverage(pair.folder.path / name, part, rows, forward)
        if line is not None:
            differences.setdefault(index, line)
    return CheckResult(tuple(Difference("parts", f"part-{i}", line, None, None)
                             for i, line in differences.items()), tuple(notes))
