import json

from src.core.drive import legacy_folder as old
from src.core.field import streams
from src.core.field.codec import Page
from src.core.field.survey_keep import CheckResult, Difference

from . import Comparison, logical, same


def iter_pages(folder, name, limit):
    cursor = dropped = 0
    rows = []
    for line in logical(folder, name):
        cursor = line.ord
        if line.text is None:
            dropped += 1
        else:
            rows.append(json.loads(line.text))
            if len(rows) == limit:
                yield Page(rows, cursor, dropped)
                rows, dropped = [], 0
    if rows or dropped:
        yield Page(rows, cursor, dropped)
    yield Page([], cursor, 0)


def check(pair: Comparison) -> CheckResult:
    staged = pair.staged
    differences = []
    for name in old.ROW_FILES:
        if name == "evidence":
            continue
        for limit in (2000, 4096):
            cursor = 0
            for page in iter_pages(pair.folder, name, limit):
                found = staged.store.page(staged.session, streams.stream(name), cursor, limit)
                if not (same(page.next_cursor, found.next_cursor)
                        and same(page.dropped, found.dropped) and same(page.rows, found.rows)):
                    diff = Difference("pages", name + ".jsonl", cursor + 1, None, None)
                    if diff not in differences:
                        differences.append(diff)
                cursor = page.next_cursor
                del page, found
    return CheckResult(tuple(differences))
