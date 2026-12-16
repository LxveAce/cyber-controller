"""Execute a MissionPlan in order with delay_after between active steps. The planner performs no
I/O. The sender, classifier, ARMED check and sleep are injected so tests need no hardware.
device_manager_sender supplies the production serial sender.

Safety (never bypass :mod:`src.core.safety`):

* Every command is classified for the selected port's firmware. An unknown firmware uses the
  most dangerous catalog reading. The prior command-only reading remains a floor.
* An offensive verb is **refused on a device that is not ARMED** — recorded as ``refused-unsafe``
  with no byte reaching the port. This mirrors the Operate console, whose offensive-TX buttons stay
  disabled until the device is ARMED.
* The ARMED source is injected and **fails closed**: with nothing wired, every port reads SAFE, so
  an offensive step is refused rather than silently fired.

The runner never authors a transmit frame and never downgrades a danger level; it only gates and
forwards command strings the mission already contains.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import Enum

from src.config import settings
from src.core import safety
from src.core.device_manager import (
    FLIPPER_LINE_LOW,
    ConnectionBinding,
    DeviceManager,
    Origin,
    PortState,
    SendRefused,
)
from src.core.diagnostics import first_word
from src.core.macro_recorder import StepInputs
from src.core.mission_planner import (
    MissionContext,
    MissionPlan,
    PlannedStep,
    plan_mission,
)
from src.models.mission import Mission, StepCondition
from src.protocols import resolve_protocol_name

log = logging.getLogger(__name__)

#: Sends one command string to one port. Returns what a person should know of a command that
#: went, if anything; raises on failure.
Sender = Callable[[str, str], str | None]
#: True when a port is ARMED (offensive verbs allowed on it).
ArmedCheck = Callable[[str], bool]
#: Optional one-command danger classifier for callers that supply their own reading.
Classifier = Callable[[str], str]
#: Sleep for N seconds (injected so tests never actually wait).
Sleeper = Callable[[float], None]
#: Waits for the board on a port to answer the line just sent to it. Writes nothing.
AnswerWait = Callable[[str], None]
FirmwareByPort = Mapping[str, tuple[str, str]]


@dataclass(frozen=True)
class BoardSender:
    """A :data:`Sender` with the wait for a board's answer on the same connections. A
    :class:`MissionRunner` given one waits with it unless it was handed a wait of its own."""

    send: Sender
    wait_for_answer: AnswerWait

    def __call__(self, port: str, command: str) -> str | None:
        return self.send(port, command)


class StepStatus(Enum):
    """Outcome of a single mission step at run time."""

    SENT = "sent"
    FAILED = "failed"
    REFUSED_UNSAFE = "refused-unsafe"
    #: A step that runs only after the step before it succeeded, when that one did not.
    NOT_RUN = "not-run"
    #: A write that failed after its bytes may have reached the board.
    NOT_KNOWN = "not-known"


#: Why a step that runs only after the step before it succeeded was not sent.
AFTER_REFUSED = "The step before it was refused, so this step was not sent."
AFTER_NOT_RUN = "The step before it was not run, so this step was not sent."
AFTER_LINE_LOW = ("The step before it went while that board's command line was not open, so "
                  "this step was not sent.")
#: Why a step after one whose send failed, or may have reached its board, was not sent.
AFTER_BREAK = "A step before it failed or may have reached its board, so this step was not sent."
#: What is said of a step whose write failed in a way that may have put it on the board.
NOT_KNOWN = "The app cannot tell whether this reached {port}: {error}. Nothing after it was sent."
#: What is said of the steps of a run that Ctrl+C or an exit cut: the one whose line was being
#: written, and each that was not sent.
STOPPED_SENDING = ("The mission was stopped while this line was being sent. The app cannot tell "
                   "whether it reached {port}.")
STOPPED_BEFORE = "The mission was stopped before this step was sent."
#: What the sender made with bindings says of a port it was given none for.
NOT_BOUND = "No connection to {port} was opened and checked for this mission. Nothing was sent."

#: What ``--execute`` says of a port of the mission it cannot send to. Nothing goes to any board.
MISSING = "{port} is not among this computer's serial ports."
NOT_OPENED = ("{port} could not be opened: {error}. Another program, the app among them, may "
              "be using it.")
AT_GATE = ("{port} shows its Dead Man's Switch prompt. Unlock it in the workspace, then run the "
           "mission again.")
CLOSED = "The connection to {port} closed before the mission could send a line."
#: Said, after a port that could not be opened, shows a prompt or closed, of each port opened
#: before it and of each one after it.
REOPENED = "{port} was opened and closed again. Its board may have restarted."
NOT_TRIED = "{port} was not tried."
NOTHING_SENT = "Nothing was sent to any board."
#: What ``--execute`` says last of the ports lines went to, or may have gone to.
MAY_RUN = ("Lines went, or may have gone, to {ports}. A board may still be running what it was "
           "sent. This command does not stop it: unplug the board, or connect it in the "
           "workspace and stop it there.")
#: Said after :data:`MAY_RUN` when a line may have gone: how a person learns whether it did.
FIND_OUT = ("To learn whether a line that may have gone reached its board, connect the board in "
            "the workspace and read what it prints, or look at the board's own screen, before "
            "running the mission again: a second run sends the line a second time.")
#: Said before :data:`MAY_RUN`, or before :data:`NOTHING_SENT` when no line went, when Ctrl+C
#: stopped the run.
STOPPED = "The mission was stopped part way. "
#: What ``--execute`` says when Ctrl+C stopped it before the run began, with each port whose
#: open had begun, and then :data:`NOTHING_SENT`.
STOPPED_EARLY = "The mission was stopped before its first line."
OPENED_STOPPED = ("{port} was opened, or was being opened, and is closed again. Opening a port "
                  "can restart its board.")


class MissionRefused(Exception):
    """Structural errors prevent execution. Nothing is sent."""


@dataclass(frozen=True)
class StepResult:
    """What happened to one active step."""

    planned: PlannedStep
    status: StepStatus
    detail: str = ""

    @property
    def port(self) -> str:
        return self.planned.step.device_port

    @property
    def command(self) -> str:
        return self.planned.step.command


@dataclass(frozen=True)
class MissionRun:
    """One StepResult per active step in execution order."""

    mission_name: str
    results: tuple[StepResult, ...] = field(default_factory=tuple)

    @property
    def sent(self) -> tuple[StepResult, ...]:
        return tuple(r for r in self.results if r.status is StepStatus.SENT)

    @property
    def refused(self) -> tuple[StepResult, ...]:
        return tuple(r for r in self.results if r.status is StepStatus.REFUSED_UNSAFE)

    @property
    def failed(self) -> tuple[StepResult, ...]:
        return tuple(r for r in self.results if r.status is StepStatus.FAILED)

    @property
    def ok(self) -> bool:
        """True when no step failed to send and none may have (refused-unsafe and not-run are
        deliberate safety outcomes, not failures)."""
        return not any(r.status in (StepStatus.FAILED, StepStatus.NOT_KNOWN)
                       for r in self.results)


def _why_not_after(before: StepResult) -> str:
    """Why a step that runs only after *before* succeeded is not sent, or ``""`` when it is: a
    step that went while a Flipper's command line was low is no success: its sender said so with
    the warning made for its port."""
    if before.status is StepStatus.SENT:
        return AFTER_LINE_LOW if before.detail == FLIPPER_LINE_LOW.format(port=before.port) else ""
    return AFTER_REFUSED if before.status is StepStatus.REFUSED_UNSAFE else AFTER_NOT_RUN


def _default_armed(_port: str) -> bool:
    """Fail closed: with no ARMED source wired, every device reads SAFE so an offensive verb is
    refused rather than silently fired."""
    return False


def _danger_for(command: str, port: str, firmware_by_port: FirmwareByPort) -> tuple[str, bool]:
    firmware, relayed = firmware_by_port.get(port, ("", ""))
    known = resolve_protocol_name(firmware) is not None
    danger = (safety.command_danger(command, firmware, relayed) if known
              else safety.worst_catalog_danger(command))
    return safety.worst_of(safety.classify(command), danger), not known


def _report_plan(plan: MissionPlan) -> MissionPlan:
    """Keep the wire commands out of results, including skipped steps and planner errors."""
    commands = [p.step.command for p in plan.steps]
    inputs = StepInputs(commands)
    if commands == inputs.commands:
        return plan
    steps = []
    errors = plan.errors
    for planned, template in zip(plan.steps, inputs.commands):
        step = planned.step
        if errors and step.command != template:
            errors = tuple(e.replace(repr(step.command), repr(template)) for e in errors)
        shown = replace(step, command=template, description=inputs.hide_echoes(step.description))
        steps.append(replace(planned, step=shown))
    return replace(plan, steps=tuple(steps), errors=errors)


class MissionRunner:
    """Executes a :class:`MissionPlan`. All effects (send / arm-check / sleep) are injected."""

    def __init__(
        self,
        send: Sender,
        *,
        wait_for_answer: AnswerWait | None = None,
        classify: Classifier | None = None,
        firmware_by_port: FirmwareByPort | None = None,
        is_armed: ArmedCheck | None = None,
        sleep: Sleeper | None = None,
    ) -> None:
        self._send = send
        if wait_for_answer is None and isinstance(send, BoardSender):
            wait_for_answer = send.wait_for_answer
        self._wait_for_answer = (wait_for_answer if wait_for_answer is not None
                                 else lambda _port: None)
        self._classify = classify
        self._firmware_by_port = firmware_by_port if firmware_by_port is not None else {}
        self._is_armed = is_armed if is_armed is not None else _default_armed
        if sleep is not None:
            self._sleep = sleep
        else:
            import time

            self._sleep = time.sleep

    def run(self, plan: MissionPlan, ends: list[StepResult] | None = None) -> MissionRun:
        """Execute *plan*'s active steps in order.

        Refuses a non-runnable plan up front (raises :class:`MissionRefused` — nothing is sent). For
        each active step: a step that runs only after the one before it succeeded is recorded
        ``not-run`` unless that one was sent; an offensive verb on a non-ARMED port is recorded
        ``refused-unsafe`` and skipped; otherwise the command is sent and ``delay_after`` is
        honoured. A line to a board that was sent a line before waits first for its answer to
        that one. A send that raises **stops the chain** (later steps commonly depend on it): it
        is recorded ``failed`` when nothing was written, and ``not-known`` when the write may
        have reached the board, and every active step after it is recorded ``not-run``.

        Each step's end is appended to *ends*, an empty list when it is given, as the step ends.
        When an exception that is no ``Exception`` (Ctrl+C, an exit) cuts the run, the end of the
        step it was in is appended first, ``not-known`` once that step's write was entered and
        the port did not say it took none of it, and ``not-run`` for every active step not sent;
        then the same exception goes on.
        """
        report = _report_plan(plan)
        has_secrets = report is not plan
        if not plan.runnable:
            raise MissionRefused(
                f"Mission '{plan.mission_name}' is not runnable: {'; '.join(report.errors)}"
            )

        results: list[StepResult] = [] if ends is None else ends
        active = report.active_steps
        try:
            broken = False
            written: set[str] = set()  # the ports a line was sent to
            for original, pstep in zip(plan.active_steps, active):
                step = original.step
                port, command = step.device_port, step.command
                shown = pstep.step.command
                if broken:
                    results.append(StepResult(pstep, StepStatus.NOT_RUN, AFTER_BREAK))
                    continue

                # The planner runs such a step only after another active one, so a result is
                # there.
                if step.condition is StepCondition.PREVIOUS_SUCCESS and (
                        why := _why_not_after(results[-1])):
                    results.append(StepResult(pstep, StepStatus.NOT_RUN, why))
                    continue

                if self._classify is None:
                    danger, unknown = _danger_for(command, port, self._firmware_by_port)
                else:
                    danger, unknown = self._classify(command), False
                if danger and not self._is_armed(port):
                    log.info("mission '%s': refusing %s on un-ARMED %s (%s)",
                             plan.mission_name, danger, port, first_word(shown))
                    log.debug("mission '%s': refused command begins: %s",
                              plan.mission_name, first_word(shown))
                    results.append(
                        StepResult(
                            pstep,
                            StepStatus.REFUSED_UNSAFE,
                            f"'{shown}' is {danger}; "
                            + ("firmware not known; " if unknown else "")
                            + f"{port} is not ARMED",
                        )
                    )
                    continue

                entered = False
                try:
                    if port in written:
                        self._wait_for_answer(port)
                    entered = True
                    said = self._send(port, command)
                except BaseException as exc:  # noqa: BLE001 — every sender error ends its step
                    from src.core.action_resolver import _not_written

                    # Only a refusal, or the write's own receipt, says that nothing was written.
                    nothing = not entered or isinstance(exc, SendRefused) or _not_written(exc)
                    if not isinstance(exc, Exception):
                        if not nothing:
                            results.append(StepResult(pstep, StepStatus.NOT_KNOWN,
                                                      STOPPED_SENDING.format(port=port)))
                        raise
                    if nothing:
                        reason = "Nothing was sent." if has_secrets else str(exc)
                        results.append(StepResult(pstep, StepStatus.FAILED,
                                                  f"{type(exc).__name__}: {reason}"))
                    else:
                        reason = type(exc).__name__ if has_secrets else str(exc).rstrip(".")
                        results.append(StepResult(pstep, StepStatus.NOT_KNOWN, NOT_KNOWN.format(
                            port=port, error=reason)))
                    broken = True  # Stop the remaining steps after a failed send.
                    continue

                written.add(port)
                if has_secrets and said != FLIPPER_LINE_LOW.format(port=port):
                    said = ""
                results.append(StepResult(pstep, StepStatus.SENT, said or ""))
                if step.delay_after > 0:
                    self._sleep(step.delay_after)
        except BaseException as cut:
            if not isinstance(cut, Exception):
                results.extend(StepResult(pstep, StepStatus.NOT_RUN, STOPPED_BEFORE)
                               for pstep in active[len(results):])
            raise

        return MissionRun(mission_name=plan.mission_name, results=tuple(results))


def device_manager_sender(device_manager,
                          bindings: Mapping[str, ConnectionBinding] | None = None) -> BoardSender:
    """Build a :class:`BoardSender` that writes over the device manager's open serial
    connections and waits there for a board's answer (``DeviceManager.wait_for_answer``): a gate
    that answers a line with its prompt then gets no second one.

    Raises ``SendRefused`` for a port with no open connection, before anything is written, so the
    runner records it as a failed step rather than silently dropping the command. A command that
    went while the board's command line was not open gives ``device_manager.FLIPPER_LINE_LOW``.

    With *bindings*, the connection each port was opened and checked on, a line goes, and its
    answer is waited for, only on that connection. A port with none is refused.
    """
    no_connection = "No open connection to {port}. Nothing was sent."

    def _bound(port: str) -> ConnectionBinding:
        if bindings is None:
            bound = device_manager.bind(port)
            if bound is None:
                raise SendRefused(no_connection.format(port=port))
            return bound
        if port not in bindings:
            raise SendRefused(NOT_BOUND.format(port=port))
        return bindings[port]

    def _send(port: str, command: str) -> str:
        # A mission runs because a person started it: each line is a step of their run.
        if bindings is None:
            if device_manager.get_connection(port) is None:
                raise SendRefused(no_connection.format(port=port))
            went = device_manager.send_text(port, command, origin=Origin.STEP)
        else:
            went = device_manager.send_text(port, command, origin=Origin.STEP,
                                            bound=_bound(port))
        return "" if went else FLIPPER_LINE_LOW.format(port=port)

    def _wait(port: str) -> None:
        device_manager.wait_for_answer(_bound(port))

    return BoardSender(_send, _wait)


def run_mission(
    mission: Mission,
    *,
    send: Sender,
    context: MissionContext | None = None,
    armed_ports: Iterable[str] = (),
    classify: Classifier | None = None,
    firmware_by_port: FirmwareByPort | None = None,
    sleep: Sleeper | None = None,
) -> MissionRun:
    """Plan and run the mission. ``armed_ports`` is the explicit set of ARMED ports; any
    offensive verb on a port outside it is refused. Raises :class:`MissionRefused` if the
    mission does not validate.
    """
    plan = plan_mission(mission, context)
    armed = frozenset(armed_ports)
    runner = MissionRunner(
        send,
        classify=classify,
        firmware_by_port=firmware_by_port,
        is_armed=lambda p: p in armed,
        sleep=sleep,
    )
    return runner.run(plan)


def format_plan(plan: MissionPlan, *, armed_ports: Iterable[str] = (),
                firmware_by_port: FirmwareByPort | None = None) -> str:
    """Render a dry-run schedule without I/O. Show active steps, ARM refusals, reasons for
    skipping steps and the lower bound on duration.
    """
    armed = frozenset(armed_ports)
    selected = firmware_by_port if firmware_by_port is not None else {}
    report = _report_plan(plan)
    lines = [f"Mission: {plan.mission_name}"]
    if not plan.runnable:
        lines.append("  NOT RUNNABLE:")
        lines += [f"    - {e}" for e in report.errors]
        return "\n".join(lines)

    active = plan.active_steps
    lines.append(f"  {len(active)} active step(s), ~{plan.total_delay:g}s total delay:")
    before = ""  # what becomes of the step before, when it is not sent
    for i, (pstep, shown) in enumerate(zip(active, report.active_steps), 1):
        step = pstep.step
        danger, unknown = _danger_for(step.command, step.device_port, selected)
        identity = ", firmware not known" if unknown else ""
        if step.condition is StepCondition.PREVIOUS_SUCCESS and before:
            mark, before = f"NOT RUN (the step before it {before})", "will not run"
        elif danger and step.device_port not in armed:
            mark = f"REFUSED ({danger}{identity}, {step.device_port} not ARMED)"
            before = "will be refused"
        elif danger:
            mark, before = f"send [{danger}{identity}, ARMED]", ""
        else:
            mark, before = "send [firmware not known]" if unknown else "send", ""
        delay = f" then wait {step.delay_after:g}s" if step.delay_after > 0 else ""
        lines.append(f"    {i}. {step.device_port} <- {shown.step.command!r}  [{mark}]{delay}")

    return "\n".join(lines + _skipped(report))


def _skipped(plan: MissionPlan) -> list[str]:
    """The lines that name each step *plan* leaves out by its condition, with the reason."""
    skipped = [s for s in plan.steps if not s.will_run]
    if not skipped:
        return []
    return [f"  {len(skipped)} skipped:", *(
        f"    - {s.step.device_port} {s.step.command!r}: {s.skip_reason}" for s in skipped)]


def _account(plan: MissionPlan, results: Iterable[StepResult]) -> list[str]:
    """What ``--execute`` says of the steps of the file: how each step that was to run ended,
    then the steps the plan left out."""
    lines = [f"  {r.status.value:14} {r.port} <- {r.command!r}"
             + (f"  ({r.detail})" if r.detail else "") for r in results]
    return lines + _skipped(_report_plan(plan))


def _open_ports(dm: DeviceManager, ports: list[str], baud: int,
                begun: list[str]) -> tuple[dict[str, ConnectionBinding], list[str]]:
    """Open each of *ports* in turn at *baud*, give it its settle time to show a Dead Man's
    Switch prompt and bind it, before the next is opened. Nothing is written. Gives the binding
    of every port, or nothing and what is said of each port. Each port goes into *begun* as its
    open begins, so that a caller this is cut short in knows which boards an open may have
    restarted.

    An open can restart a board, so none is opened when a port is missing from the scan, and
    none after a port that could not be opened, shows a prompt or whose connection closed."""
    scanned = {device.port: device for device in dm.scan_ports()}
    missing = [MISSING.format(port=port) for port in ports if port not in scanned]
    if missing:
        return {}, missing
    bindings: dict[str, ConnectionBinding] = {}
    for index, port in enumerate(ports):
        dm.add_device(scanned[port])
        begun.append(port)
        try:
            dm.open_connection(port, baud)
        except Exception as error:  # noqa: BLE001 - the system's reason is told as it is
            why = NOT_OPENED.format(port=port, error=str(error).rstrip("."))
        else:
            state = dm.listen(port)
            bound = dm.bind(port)
            if state is not PortState.GATED and state is not None and bound is not None:
                bindings[port] = bound
                continue
            why = (AT_GATE if state is PortState.GATED else CLOSED).format(port=port)
        return {}, [*(REOPENED.format(port=before) for before in ports[:index]), why,
                    *(NOT_TRIED.format(port=after) for after in ports[index + 1:])]
    return bindings, []


def main(argv: list[str] | None = None) -> int:
    """CLI entry: ``py -m src.core.mission_runner MISSION.json`` — dry-runs by default.

    Loads a saved mission, plans it against the supplied context flags, and prints the schedule.
    ``--execute`` opens the port of each step that will run and sends there only when every one
    of them opened and shows no Dead Man's Switch prompt; any offensive verb is still refused
    unless its port is passed with ``--arm`` (safety is never bypassed).
    """
    import argparse
    import json

    parser = argparse.ArgumentParser(
        prog="mission_runner", description="Plan and (optionally) run a Cyber Controller mission."
    )
    parser.add_argument("mission_file", help="Path to a mission JSON file (Mission.to_dict shape).")
    parser.add_argument("--connected", action="append", default=[], metavar="PORT",
                        help="Mark a port connected for condition evaluation (repeatable).")
    parser.add_argument("--target-found", action="store_true", help="Context: a target was found.")
    parser.add_argument("--handshake", action="store_true", help="Context: a handshake captured.")
    parser.add_argument("--arm", action="append", default=[], metavar="PORT",
                        help="Treat a port as ARMED so offensive verbs may run on it (repeatable).")
    parser.add_argument("--execute", action="store_true",
                        help="Open the port of each step that will run, at the saved serial "
                             "baud, and send. Nothing is sent unless every one of them opens and "
                             "shows no Dead Man's Switch prompt. Close the port in the app first. "
                             "On Linux and macOS this command cannot tell whether another "
                             "program, a flash among them, is using the port.")
    args = parser.parse_args(argv)

    with open(args.mission_file, encoding="utf-8") as fh:
        mission = Mission.from_dict(json.load(fh))

    context = MissionContext(
        connected_ports=frozenset(args.connected),
        targets_found=args.target_found,
        handshake_captured=args.handshake,
    )
    plan = plan_mission(mission, context)

    if not args.execute:
        print(format_plan(plan, armed_ports=args.arm))
        print("\n(dry-run; no command was sent)")
        return 0 if plan.runnable else 1
    if not plan.runnable:
        print(format_plan(plan, armed_ports=args.arm))
        return 1

    ports = list(dict.fromkeys(pstep.step.device_port for pstep in plan.active_steps))
    baud = int(settings.load_settings().get("serial", {}).get("default_baud", 115200))
    armed = frozenset(args.arm)
    dm = DeviceManager()
    begun: list[str] = []
    ends: list[StepResult] = []
    try:
        bindings, said = _open_ports(dm, ports, baud, begun)
        if said:
            print("\n".join([*said, NOTHING_SENT]))
            return 1
        run = MissionRunner(device_manager_sender(dm, bindings),
                            is_armed=lambda p: p in armed).run(plan, ends)
    except KeyboardInterrupt:
        if ends:
            last = _last_words(ends) or [NOTHING_SENT]
            lines = [*_account(plan, ends), STOPPED + last[0], *last[1:]]
        else:
            lines = [STOPPED_EARLY, *(OPENED_STOPPED.format(port=p) for p in begun),
                     NOTHING_SENT]
        print("\n".join(lines))
        return 130
    finally:
        dm.shutdown()
    for line in [*_account(plan, run.results), *_last_words(run.results)]:
        print(line)
    return 0 if run.ok else 1


def _last_words(results: Sequence[StepResult]) -> list[str]:
    """What ``--execute`` says last of the ports a line went to, or may have gone to, in
    *results*, and how to find out whether a line that may have gone did. Nothing when no line
    went."""
    went = dict.fromkeys(r.port for r in results
                         if r.status in (StepStatus.SENT, StepStatus.NOT_KNOWN))
    if not went:
        return []
    unsure = any(r.status is StepStatus.NOT_KNOWN for r in results)
    return [MAY_RUN.format(ports=", ".join(went)), *([FIND_OUT] if unsure else [])]


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
