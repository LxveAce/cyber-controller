"""Show one firmware command as a Biscuit OperationDetail. src.core.op_spec supplies the
title, modes and help. Start passes op_spec.op_command(ci, arg) through
operate_tab._send for classification, two-factor arm checks and confirmation. It never
reimplements the safety floor, and never one-taps an offensive op.

refresh_ready disables Start and displays the reason until ready. The guarded send still
decides whether a write is allowed.
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from PyQt5.QtWidgets import QVBoxLayout, QWidget

from src.core import op_spec
from src.ui.qt.biscuit import OperationDetail


class OpPanel(QWidget):
    """Use the console's guarded send(cmd, ci). An optional ready_fn returns (ready,
    reason) for Start. Stop sends stop_cmd if supplied and does nothing for a
    self-terminating operation without it.
    """

    def __init__(self, ci: Any, send: Callable[[str, Any], None], *,
                 ready_fn: "Optional[Callable[[], tuple]]" = None,
                 stop_cmd: "Optional[str]" = None,
                 arg: str = "",
                 parent: "Optional[QWidget]" = None) -> None:
        super().__init__(parent)
        self._ci = ci
        self._send = send
        self._ready_fn = ready_fn
        self._stop_cmd = stop_cmd
        self._arg = arg or ""
        self._detail = OperationDetail(
            title=(getattr(ci, "description", "") or op_spec.pretty_label(ci) or "op"),
            modes=op_spec.op_modes(ci),
            help_spec=op_spec.op_help_spec(ci),
        )
        self._detail.start_requested.connect(self._on_start)
        self._detail.stop_requested.connect(self._on_stop)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._detail)
        self.refresh_ready()

    @property
    def detail(self) -> OperationDetail:
        return self._detail

    def set_arg(self, arg: str) -> None:
        """Set the argument string a 'Manual' op will send (from the ModeSegment / an arg field)."""
        self._arg = arg or ""

    def refresh_ready(self) -> None:
        """Recompute Start's enabled-ness from the readiness provider (the arm staircase). With no
        provider, the op is always ready (a safe op on a connected device)."""
        if self._ready_fn is None:
            self._detail.set_ready(True)
            return
        try:
            ready, reason = self._ready_fn()
        except Exception:   # a readiness probe must never break the panel
            ready, reason = True, ""
        self._detail.set_ready(bool(ready), reason or "")

    def set_running(self, running: bool, status: str = "") -> None:
        """Reflect the real op state (the host sets this once the op actually starts/stops)."""
        self._detail.set_running(running, status)

    def set_stats(self, stats: dict) -> None:
        self._detail.set_stats(stats)

    def _on_start(self) -> None:
        # Send through the shared checks for classification, arming and confirmation. Selecting
        # an operation never authorizes a write.
        self._send(op_spec.op_command(self._ci, self._arg), self._ci)

    def _on_stop(self) -> None:
        if self._stop_cmd:
            self._send(self._stop_cmd, self._ci)
