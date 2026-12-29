from src.core.field.streams import ALERTS
from src.core.field.survey_keep import CheckResult

from . import Comparison, pending


def check(pair: Comparison) -> CheckResult:
    return pending(ALERTS.name)
