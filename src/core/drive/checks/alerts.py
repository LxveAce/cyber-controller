import json

from src.core.drive.recorder import latest_alerts
from src.core.field.streams import ALERTS
from src.core.field.survey_keep import CheckResult, Difference
from src.core.field.survey_rows import columns_of, latest_tables

from . import Comparison, homes, logical, same


def _last_rows(folder, table):
    """The last row of each alert in the order of first notice, as the database's table keeps them.
    A row no alert's reader accepts is among them."""
    last = {}
    for line in logical(folder, ALERTS.name):
        if line.text is not None:
            row = json.loads(line.text)
            last[columns_of(table, row, line.ord).key] = row
    return list(last.values())


def check(pair: Comparison) -> CheckResult:
    folder, copy = homes(pair)
    id = pair.projected.id
    expected, found = ([one.to_json() for one in latest_alerts(front, id)]
                       for front in (folder, copy))
    table, = latest_tables(ALERTS)
    if same(expected, found) and same(_last_rows(pair.folder, table), list(copy.rows(id, table))):
        return CheckResult(())
    return CheckResult((Difference(ALERTS.name, f"{ALERTS.name}.jsonl", None, None, None),))
