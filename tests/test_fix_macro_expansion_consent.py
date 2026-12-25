"""Consent applies to the expanded macro. Later variable changes must never alter the
approved commands. A list records sends without hardware, host commands or a GUI event
loop.
"""
from __future__ import annotations

from src.core.macro_recorder import (
    Macro,
    MacroRecorder,
    MacroStep,
    is_offensive_macro,
    resolve_macro,
)
from tests.support.macro_runs import NO_BOARD


def _template(command: str = "{{ACTION}}", name: str = "Variable command") -> Macro:
    return Macro(name=name, steps=[MacroStep(command)])


def test_expanded_offensive_refused_without_arm(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path)
    sent: list[str] = []
    done: list = []
    rec.play(
        _template(), send_command=sent.append,
        variables={"ACTION": "attack -d -t all"}, armed=False, async_=False,
        complete_callback=lambda ok, msg: done.append((ok, msg)), **NO_BOARD
    )
    assert sent == [], "a template that expands to an attack must NOT transmit while un-armed"
    assert done and done[0][0] is False
    assert "not armed" in done[0][1].lower()


def test_expanded_offensive_plays_only_when_armed(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path)
    sent: list[str] = []
    rec.play(
        _template(), send_command=sent.append,
        variables={"ACTION": "attack -d -t all"}, armed=True, async_=False, **NO_BOARD
    )
    assert sent == ["attack -d -t all"], "explicitly armed => the expanded attack is sent verbatim"


def test_benign_expansion_plays_unarmed(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path)
    sent: list[str] = []
    done: list = []
    rec.play(
        _template(), send_command=sent.append,
        variables={"ACTION": "scan -t ap"}, armed=False, async_=False,
        complete_callback=lambda ok, msg: done.append((ok, msg)), **NO_BOARD
    )
    assert sent == ["scan -t ap"], "a benign expansion plays with no arm needed"
    assert done and done[0][0] is True


def test_confirmation_decision_uses_expanded_command():
    macro = _template()
    assert is_offensive_macro(macro) is False
    resolved = resolve_macro(macro, {"ACTION": "attack -d -t all"})
    assert is_offensive_macro(resolved) is True
    assert resolved.steps[0].command == "attack -d -t all"


def test_resolve_does_not_mutate_caller_inputs():
    macro = _template()
    variables = {"ACTION": "attack -d -t all"}
    resolved = resolve_macro(macro, variables)
    assert macro.steps[0].command == "{{ACTION}}", "the caller's template macro must be untouched"
    assert variables == {"ACTION": "attack -d -t all"}, "the caller's variables dict must be untouched"
    assert resolved is not macro and resolved.steps[0] is not macro.steps[0]
    # Metadata that classification depends on is preserved on the snapshot.
    assert resolved.name == macro.name
    assert resolved.device_protocol == macro.device_protocol


def test_post_gate_variable_mutation_cannot_change_sent_bytes(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path)
    variables = {"ACTION": "scan -t ap"}
    sent: list[str] = []

    def _send(cmd: str) -> None:
        # A racing caller flips the variable to an attack AFTER the snapshot was frozen at play().
        variables["ACTION"] = "attack -d -t all"
        sent.append(cmd)

    macro = Macro(name="two step", steps=[MacroStep("{{ACTION}}"), MacroStep("{{ACTION}}")])
    rec.play(macro, send_command=_send, variables=variables, armed=False, async_=False, **NO_BOARD)
    assert sent == ["scan -t ap", "scan -t ap"], (
        "both steps transmit the frozen snapshot; a mid-play dict mutation cannot inject an attack"
    )


def test_literal_offensive_macro_still_blocked_unarmed(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path)
    sent: list[str] = []
    done: list = []
    macro = Macro(name="Deauth", steps=[MacroStep("attack -d -t all")])
    rec.play(
        macro, send_command=sent.append, armed=False, async_=False,
        complete_callback=lambda ok, msg: done.append((ok, msg)), **NO_BOARD
    )
    assert sent == []
    assert done and done[0][0] is False
    assert "not armed" in done[0][1].lower()


def test_malformed_variable_value_does_not_kill_playback(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path)
    sent: list[str] = []
    done: list = []
    # A caller slipping a non-string value in must not raise TypeError inside re.sub (which, on the
    # daemon playback path, would be a silent thread death). It is coerced with str().
    rec.play(
        _template(), send_command=sent.append,
        variables={"ACTION": 1234}, armed=False, async_=False,  # type: ignore[dict-item]
        complete_callback=lambda ok, msg: done.append((ok, msg)), **NO_BOARD
    )
    assert sent == ["1234"], "a non-string value is coerced to str and sent, not dropped"
    assert done and done[0][0] is True


def test_unknown_placeholder_is_never_sent(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path)
    sent: list[str] = []
    done: list = []
    # No value supplied for ACTION: the literal ``{{ACTION}}`` must not reach the device, and the
    # refusal names the placeholder so the caller can ask for it.
    rec.play(_template(), send_command=sent.append, variables={}, armed=False, async_=False,
             complete_callback=lambda ok, msg: done.append((ok, msg)), **NO_BOARD)
    assert sent == []
    assert done and done[0][0] is False and "ACTION" in done[0][1]


def test_web_style_no_variables_offensive_refused_then_armed_plays(tmp_path):
    rec = MacroRecorder(macros_dir=tmp_path)
    macro = Macro(name="Deauth", steps=[MacroStep("attack -d -t all")])
    # Web computes `offensive` from the macro (no substitutions) and arms only on consent.
    offensive = is_offensive_macro(resolve_macro(macro, None))
    assert offensive is True

    refused: list[str] = []
    rec.play(macro, send_command=refused.append, armed=(offensive and False), async_=False, **NO_BOARD)
    assert refused == [], "no consent => no send (web parity)"

    played: list[str] = []
    rec.play(macro, send_command=played.append, armed=(offensive and True), async_=False, **NO_BOARD)
    assert played == ["attack -d -t all"], "consent => armed => the macro plays"
