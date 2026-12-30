from dataclasses import dataclass

from src.core.drive import legacy_folder as old
from src.core.field.drive import DriveSession
from src.core.field.lines import Line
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
