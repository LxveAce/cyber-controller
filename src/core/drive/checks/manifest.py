from src.core.field.survey_keep import CheckResult, Difference

from . import Comparison, same


def compare(pair, expected, name):
    found = pair.staged.store.session(pair.staged.session)
    left, right = expected.to_json(), found.to_json()
    left["next_part"], right["next_part"] = expected.next_index(), found.next_index()
    if pair.folder.interrupted and right["warnings"] and right["stopped_at"] is not None:
        right["stopped_at"] = left["stopped_at"]
        right["warnings"][-1]["since"] = left["warnings"][-1]["since"]
    if not same(left, right):
        yield Difference(name, "session.json", None, None, None)


def check(pair: Comparison) -> CheckResult:
    return CheckResult(tuple(compare(pair, pair.projected, "manifest")))
