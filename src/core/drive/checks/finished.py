from src.core.field.survey_keep import CheckResult

from . import Comparison, pending


def check(pair: Comparison) -> CheckResult:
    return pending("finished_files")
