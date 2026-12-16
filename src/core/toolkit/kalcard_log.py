"""Check the provenance of a claimed KALCARD GPS export offline."""

from dataclasses import dataclass, field

from src.core.toolkit.kalcard_board import kalcard_reference


@dataclass(frozen=True)
class KalcardLogCheck:
    module_context: str
    status: str = field(init=False, default="unsupported")
    reason: str = field(
        init=False,
        default=(
            "The KALCARD board reference does not include the Piglet export writer. "
            "A filename, XIAO module or WiGLE header cannot establish which firmware "
            "wrote the file. GPS positions and rows were not checked."
        ),
    )


def check_kalcard_log(
    data: str | bytes, *, module: str | None = None, filename: str | None = None
) -> KalcardLogCheck:
    """Leave the name and contents untouched until a specific writer is verified."""
    if not isinstance(module, str) or len(module) > 64:
        module = None
    return KalcardLogCheck(module_context=kalcard_reference(module))
