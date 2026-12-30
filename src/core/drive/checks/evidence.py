from itertools import zip_longest

from src.core.drive.recorder import drive_evidence
from src.core.field.streams import EVIDENCE
from src.core.field.survey_keep import CheckResult, Difference

from . import Comparison, homes


def _differing(line=None):
    return CheckResult((Difference(EVIDENCE.name, f"{EVIDENCE.name}.jsonl", line, None, None),))


def check(pair: Comparison) -> CheckResult:
    """The lines as the app reads them. What the Evidence page counts, it counts from these."""
    folder, copy = homes(pair)
    id = pair.projected.id
    # Only a drive without evidence is copied where other accounts may read, and there its log
    # refuses to be read.
    kept = drive_evidence(copy, id).lines() if copy.database.opened.private else ()
    try:
        for expected, found in zip_longest(drive_evidence(folder, id).lines(), kept):
            if expected != found:
                return _differing((expected or found).ord)
    except ValueError:
        # The app does not read a file that has a second name, so nothing says the copy is equal.
        return _differing()
    return CheckResult(())
