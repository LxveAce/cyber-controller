import json
from dataclasses import dataclass
from itertools import islice

from src.core.drive import legacy_folder as old
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field.codec import Page
from src.core.field.drive import DriveSession
from src.core.field.lines import Line
from src.core.field.streams import OBSERVATIONS
from src.core.field.survey_keep import CheckResult, Difference, Staged


@dataclass(frozen=True)
class Comparison:
    folder: old.OldFolder
    projected: DriveSession
    staged: Staged


def pending(name: str) -> CheckResult:
    return CheckResult((Difference(name, "pending", None, None, None),))


def logical(folder, name):
    number = 0
    for line in old.file_lines(folder, name):
        number = line.ord
        yield line
    for number, text in enumerate(old.recovered_rows(folder, name), number + 1):
        yield Line(number, text)


def same(left, right):
    try:
        return _same(left, right)
    except RecursionError:
        # The JSON decoder can accept deeper nesting than the comparison can prove equal.
        return False


def _same(left, right):
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    return left == right


class _NoFolders:
    """The folder store's reading calls, with no drive to answer for."""

    def folder(self, id):
        raise FileNotFoundError("unknown session")

    def session_dir(self, id):
        raise FileNotFoundError("unknown session")

    def list(self):
        return []

    def catalogue(self):
        return self.list(), {}


class _Projected(_NoFolders):
    """The one folder as the importer moves it, with the rows only its journal still had."""

    def __init__(self, pair: Comparison):
        self._folder, self._session = pair.folder, pair.projected
        self._open = {}

    def session_dir(self, id):
        if id != self._session.id:
            raise FileNotFoundError("unknown session")
        return self._folder.path

    def folder(self, id):
        return self.session_dir(id)

    def load(self, id):
        self.session_dir(id)
        return self._session

    def list(self):
        return [self._session]

    def read(self, id, name, cursor, limit):
        self.session_dir(id)
        # Every line is decoded on the way to a cursor, so a walk goes on where its last page ended.
        at, lines = self._open.pop(name, (None, None))
        if at != cursor:
            lines = islice(logical(self._folder, name), cursor, None)
        rows, dropped = [], 0
        for line in lines:
            cursor = line.ord
            if line.text is None:
                dropped += 1
                continue
            rows.append(json.loads(line.text))
            if len(rows) == limit:
                break
        self._open[name] = cursor, lines
        return Page(rows, cursor, dropped)

    def snapshot_data(self, id, name):
        self.session_dir(id)
        return b"".join(
            line.raw + b"\n" * line.ended if line.text is None else line.text.encode() + b"\n"
            for line in logical(self._folder, name))

    def lines_with(self, id, name, needles):
        self.session_dir(id)
        for line in logical(self._folder, name):
            text = (line.raw if line.text is None else line.text.encode()).upper()
            if any(needle.upper() in text for needle in needles):
                yield line.ord - 1, None if line.text is None else json.loads(line.text)

    def read_file(self, id, group, name, *, exact=False):
        self.session_dir(id)
        return SessionStore._read_listed(self, self._session, group, name, exact)

    def part_rows(self, id, part):
        self.session_dir(id)
        select = old.part_of(self._folder, manifest=self._session)
        return [json.loads(line.text) for line in logical(self._folder, OBSERVATIONS.name)
                if select(line) == part.index and line.text is not None]


def homes(pair: Comparison) -> tuple[Front, Front]:
    """The drive read from its folder as projected, and from the staged copy. Each holds that one
    drive, and neither can answer for the other."""
    return Front(_Projected(pair), None, ""), Front(_NoFolders(), pair.staged.store, "")
