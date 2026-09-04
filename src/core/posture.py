"""Process-wide Recon/Defense or Offense indicator for display only. The toggle never gates
commands. The safety model is (1) a one-time first-run authorized-use consent and (2) the
per-command pre-execution confirm (``safety.should_confirm``), plus the arm gate where a
firmware implements it (``safety.tx_hard_block``).

page_layout imports these canonical strings. PageLayoutBinder mirrors the visible toggle
through set_posture.
"""
from __future__ import annotations

POSTURE_RECON = "recon"      # passive recon / defence (the default)
POSTURE_OFFENSE = "offense"  # display only, never gates commands

_VALID = (POSTURE_RECON, POSTURE_OFFENSE)
_POSTURE = POSTURE_RECON     # process global; the shell's binder mirrors the visible toggle here


def set_posture(posture: str) -> None:
    """Set the global posture indicator. Any value but the two valid ones is ignored."""
    global _POSTURE
    if posture in _VALID:
        _POSTURE = posture


def get_posture() -> str:
    """Current posture (recon/offense) for display only."""
    return _POSTURE
