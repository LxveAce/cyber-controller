from src.core.drive import report
from src.core.field.survey_keep import CheckResult, Difference

from . import Comparison, homes, same


def _answer(front, key, part):
    try:
        return report._summary(front, front.session(key), part)
    except (OSError, ValueError, OverflowError, RecursionError) as error:
        return type(error), str(error)


def check(pair: Comparison) -> CheckResult:
    folder, copy = homes(pair)
    key = pair.staged.session
    revision = copy.revision(key)
    differences = []
    for index in (None, *(part.index for part in pair.projected.parts)):
        if not same(_answer(folder, key, index), _answer(copy, key, index)):
            name = "session.json" if index is None else f"part-{index}"
            differences.append(Difference("report", name, None, None, None))
    if copy.revision(key) != revision:
        differences.append(Difference("report", "folder", None, None, None))
    return CheckResult(tuple(differences))
