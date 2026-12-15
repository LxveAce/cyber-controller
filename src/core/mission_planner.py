"""Resolve a Mission and its MissionContext into an ordered MissionPlan without side effects or
serial I/O. Mark each step with will_run or a skip_reason. Skipped steps add no delay because
they never execute.

ALWAYS is unconditional. DEVICE_CONNECTED checks the step's port or its explicit port
override. TARGET_FOUND and HANDSHAKE_CAPTURED use the supplied context. PREVIOUS_SUCCESS can
only be ruled out statically if no earlier step is active. The runner checks whether the
preceding active step was sent and records dependent steps as not run otherwise.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from src.core.serial_handler import command_payload
from src.models.mission import Mission, MissionStep, StepCondition

#: What a plan says of a step that will run whose line the serial writer refuses before any byte
#: of it. Such a plan is not runnable, so nothing of the mission is sent.
CONTROL_CHARACTER = ("Step {index}: command {command!r} holds a control character, which a line "
                     "to a board cannot carry.")
NOT_UTF8 = "Step {index}: command {command!r} cannot be written as UTF-8."


@dataclass(frozen=True)
class MissionContext:
    """A snapshot of the runtime facts the step conditions are evaluated against.

    All fields default to the empty/false state so an unparameterised plan shows exactly which steps
    are gated waiting on the world (connected devices, a found target, a captured handshake).
    """

    connected_ports: frozenset[str] = frozenset()
    targets_found: bool = False
    handshake_captured: bool = False


@dataclass(frozen=True)
class PlannedStep:
    """One entry in the expanded execution schedule."""

    seq: int             # 0-based position in the full expanded schedule
    iteration: int       # which repeat pass this belongs to (0-based)
    step_index: int      # index of the step within the mission's step list
    step: MissionStep
    will_run: bool
    skip_reason: str     # "" when will_run is True
    start_offset: float  # cumulative seconds of prior running steps' delays before this step


@dataclass(frozen=True)
class MissionPlan:
    """The resolved, ordered plan for a mission BEFORE anything is sent."""

    mission_name: str
    steps: tuple[PlannedStep, ...] = field(default_factory=tuple)
    errors: tuple[str, ...] = field(default_factory=tuple)

    @property
    def runnable(self) -> bool:
        """True when the mission validated cleanly (no structural errors)."""
        return not self.errors

    @property
    def active_steps(self) -> tuple[PlannedStep, ...]:
        """Only the steps that will actually execute, in order."""
        return tuple(s for s in self.steps if s.will_run)

    @property
    def total_delay(self) -> float:
        """Sum delay_after for active steps as a lower bound on duration."""
        return sum(s.step.delay_after for s in self.active_steps)


def _condition_met(step: MissionStep, ctx: MissionContext, prior_active: bool) -> tuple[bool, str]:
    """Evaluate a step's gate. Returns (met, reason_when_not_met)."""
    cond = step.condition
    if cond is StepCondition.ALWAYS:
        return True, ""
    if cond is StepCondition.DEVICE_CONNECTED:
        port = step.condition_args.get("port", step.device_port)
        if port in ctx.connected_ports:
            return True, ""
        return False, f"device '{port}' not connected"
    if cond is StepCondition.TARGET_FOUND:
        return (True, "") if ctx.targets_found else (False, "no target found yet")
    if cond is StepCondition.HANDSHAKE_CAPTURED:
        return (True, "") if ctx.handshake_captured else (False, "no handshake captured yet")
    if cond is StepCondition.PREVIOUS_SUCCESS:
        if prior_active:
            return True, ""
        return False, "no prior step will run to succeed"
    # Unknown condition: fail closed with a clear reason rather than silently running.
    return False, f"unknown condition '{cond}'"


def _unwritable(index: int, command: str) -> str:
    """Why the serial writer refuses the line of step *index* before any byte of it, or ``""``
    when it takes it."""
    try:
        command_payload(command)
    except UnicodeEncodeError:
        return NOT_UTF8.format(index=index, command=command)
    except ValueError:
        return CONTROL_CHARACTER.format(index=index, command=command)
    return ""


def plan_mission(mission: Mission, context: MissionContext | None = None) -> MissionPlan:
    """Expand repeat_count + 1 passes, including one pass for zero. Resolve conditions in order,
    keeping skipped steps and their reasons without adding delay. Return the schedule even if
    validation fails or the serial writer rejects an active line. Include those errors and
    mark the plan non-runnable. No side effects.
    """
    ctx = context if context is not None else MissionContext()
    errors = tuple(mission.validate())

    planned: list[PlannedStep] = []
    seq = 0
    offset = 0.0
    any_active = False  # whether any earlier step in the whole schedule will run
    iterations = max(1, mission.repeat_count + 1)

    for iteration in range(iterations):
        for step_index, step in enumerate(mission.steps):
            met, reason = _condition_met(step, ctx, prior_active=any_active)
            planned.append(
                PlannedStep(
                    seq=seq,
                    iteration=iteration,
                    step_index=step_index,
                    step=step,
                    will_run=met,
                    skip_reason="" if met else reason,
                    start_offset=offset,
                )
            )
            if met:
                any_active = True
                offset += step.delay_after
            seq += 1

    running = sorted({p.step_index for p in planned if p.will_run})
    errors += tuple(why for index in running
                    if (why := _unwritable(index, mission.steps[index].command)))
    return MissionPlan(mission_name=mission.name, steps=tuple(planned), errors=errors)
