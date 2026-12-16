"""The access gate's unlock prompt, drawn by Windows itself.

A face of ``src.security.gate_prompt.Unlock``, which says what the prompt asks for and when it
closes. The Qt dialog is the other face, and it has the same title and the same words.
"""

from __future__ import annotations

from src.security.gate_prompt import Asks, Unlock
from src.ui.native import win32_dialog
from src.ui.native.win32_dialog import Button, Edit, Row, Status, Text

TITLE = "Cyber Controller — Locked"


def rows(asks: Asks, key_line: str) -> list[Row]:
    """The prompt of a gate that asks for *asks*, from top to bottom."""
    shown: list[Row] = [Text("This Cyber Controller is locked.", heading=True), Text(asks.policy)]
    if asks.password:
        shown += [Text("Admin password:"), Edit("password", password=True)]
    if asks.key:
        shown.append(Text(key_line, id="key", lines=1))
    if asks.recovery:
        # Shown as it is typed: 28 characters copied from paper, by someone already locked out.
        shown += [Text("Password forgotten or key lost? Recovery code:"), Edit("code")]
    shown.append(Status("status"))
    if asks.key:
        shown.append(Button("recheck", "Recheck key", left=True))
    return [*shown, Button("unlock", "Unlock", default=True),
            Button("cancel", "Cancel", cancel=True)]


def ask_native(words: str, yes: str = "Yes, go on without a recovery code") -> bool:
    """The question once the gate is passed (src.ui.dialogs.ask_after_unlock). True for yes."""
    rows = [Text(words), Button("yes", yes),
            Button("later", "Not now", default=True, cancel=True)]
    return win32_dialog.run(TITLE, rows, lambda dialog, pressed: dialog.close(pressed)) == "yes"


def recovery_input_native(words: str) -> str | None:
    rows = [Text("Recover the access gate", heading=True), Text(words),
            Edit("secret", password=True), Button("continue", "Continue", default=True),
            Button("cancel", "Cancel", cancel=True)]
    answer = None

    def on_press(dialog, pressed: str) -> None:
        nonlocal answer
        if pressed == "continue":
            answer = dialog.text("secret")
        dialog.close(pressed)

    pressed = win32_dialog.run(TITLE, rows, on_press)
    return answer if pressed == "continue" else None


def unlock_native() -> tuple[bool, str | None]:
    """Show the prompt and wait for it. Returns whether the gate opened, and with what."""
    unlock = Unlock()
    asks = unlock.asks
    opened: list[str | None] = []

    def on_press(dialog, pressed: str) -> None:
        if pressed == "cancel":
            dialog.close("cancel")
            return
        if pressed == "recheck":
            dialog.set("key", unlock.key_line()[0])
            return
        answer = unlock.attempt(dialog.text("password") if asks.password else "",
                                dialog.text("code") if asks.recovery else "")
        if answer.granted:
            opened.append(answer.secret)
            dialog.close("unlock")
            return
        if asks.password:
            dialog.clear("password")
            dialog.focus("password")
        if asks.key:
            dialog.set("key", unlock.key_line()[0])
        dialog.set("status", answer.message)
        if answer.over:
            # No attempt is left, or this one set the duress wipe off. After a wipe the start
            # that follows says what happened.
            dialog.close("cancel")

    pressed = win32_dialog.run(TITLE, rows(asks, unlock.key_line()[0] if asks.key else ""),
                               on_press)
    granted = pressed == "unlock" and len(opened) == 1
    return granted, (opened[0] if granted else None)
