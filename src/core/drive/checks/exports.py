from time import time

from src.core.drive import exports
from src.core.field.survey_keep import CheckResult, Difference

from . import Comparison, homes, same


def _answer(read, front, *args, **kwargs):
    try:
        result = read(front, *args, **kwargs)
    except (OSError, ValueError, OverflowError, RecursionError) as error:
        return type(error), str(error)
    return list(result) if result is not None else None


def check(pair: Comparison) -> CheckResult:
    folder, copy = homes(pair)
    key = pair.staged.session
    revision = copy.revision(key)
    differences = []

    def compare(name, read, *args, **kwargs):
        left = _answer(read, folder, key, *args, **kwargs)
        right = _answer(read, copy, key, *args, **kwargs)
        if not same(left, right):
            differences.append(Difference("exports", name, None, None, None))

    for fmt in ("wigle", "summary", "csv", "kml", "gpx", "geojson", "json"):
        compare(fmt, exports.export, fmt)
    for part in pair.projected.parts:
        compare(f"part-{part.index}", exports.export, "wigle", part.index)
    now = time()
    for fmt, table in exports.SNAPSHOTS.items():
        compare(table.name + ".jsonl", exports.snapshot_files, fmt, at=now)
    if copy.revision(key) != revision:
        differences.append(Difference("exports", "folder", None, None, None))
    return CheckResult(tuple(differences))
