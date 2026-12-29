from itertools import islice, zip_longest

from src.core.drive import legacy_folder as old
from src.core.field import streams
from src.core.field.lines import Line
from src.core.field.survey_keep import CheckResult, Difference

from . import Comparison, manifest


def check(pair: Comparison) -> CheckResult:
    staged = pair.staged
    counts = {item.name: item.lines for item in staged.files}
    differences = []
    for name in old.ROW_FILES:
        file = name + ".jsonl"
        count = counts.get(file, 0)
        lines = staged.store.lines(staged.session, streams.stream(name))
        extra = old.recovered_rows(pair.folder, name)
        for i, (text, line) in enumerate(zip_longest(extra, islice(lines, count, None)), count + 1):
            if text is None or line != Line(i, text):
                differences.append(Difference("recovery", file, i, None, None))
                break
    if pair.folder.interrupted:
        expected = old.recovered_manifest(pair.folder, now=pair.projected.stopped_at)
        differences.extend(manifest.compare(pair, expected, "recovery"))
    return CheckResult(tuple(differences))
