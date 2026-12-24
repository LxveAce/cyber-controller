"""Ordered missions across multiple devices."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

log = logging.getLogger(__name__)

#: What the log says of a saved step that still carries the timeout earlier versions wrote.
TIMEOUT_NOT_USED = ("Mission step {index} sets a timeout of {value!r}. A mission step has no "
                    "timeout and the value is not used.")


class StepCondition(Enum):
    """Conditions that gate whether a mission step executes."""

    ALWAYS = "always"
    DEVICE_CONNECTED = "device_connected"
    TARGET_FOUND = "target_found"
    PREVIOUS_SUCCESS = "previous_success"
    HANDSHAKE_CAPTURED = "handshake_captured"


class MissionStatus(Enum):

    DRAFT = "draft"
    READY = "ready"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    ABORTED = "aborted"


@dataclass
class MissionStep:
    """Send the command to device_port only when the condition passes with
    condition_args. delay_after is the wait in seconds after sending.
    """

    device_port: str
    command: str
    delay_after: float = 0.0
    condition: StepCondition = StepCondition.ALWAYS
    condition_args: dict[str, Any] = field(default_factory=dict)
    description: str = ""

    def to_dict(self) -> dict:
        return {
            "device_port": self.device_port,
            "command": self.command,
            "delay_after": self.delay_after,
            "condition": self.condition.value,
            "condition_args": self.condition_args,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: dict, index: int = 0) -> MissionStep:
        data = dict(data)
        if "timeout" in data:
            log.warning(TIMEOUT_NOT_USED.format(index=index + 1, value=data.pop("timeout")))
        data["condition"] = StepCondition(data.get("condition", "always"))
        return cls(**data)


@dataclass
class Mission:
    """Reusable plan with required device ports and ordered steps. created_at is UTC.
    Tags are arbitrary labels. repeat_count counts loops over the steps, with zero
    meaning one run.
    """

    name: str
    description: str = ""
    devices: list[str] = field(default_factory=list)
    steps: list[MissionStep] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    status: MissionStatus = MissionStatus.DRAFT
    tags: list[str] = field(default_factory=list)
    repeat_count: int = 0

    def add_step(
        self,
        device_port: str,
        command: str,
        *,
        delay_after: float = 0.0,
        condition: StepCondition = StepCondition.ALWAYS,
        description: str = "",
    ) -> MissionStep:
        step = MissionStep(
            device_port=device_port,
            command=command,
            delay_after=delay_after,
            condition=condition,
            description=description,
        )
        self.steps.append(step)
        return step

    def validate(self) -> list[str]:
        """Return a list of validation errors (empty = valid)."""
        errors: list[str] = []
        if not self.name.strip():
            errors.append("Mission name is required.")
        if not self.steps:
            errors.append("Mission must have at least one step.")
        for i, step in enumerate(self.steps):
            if step.device_port not in self.devices:
                errors.append(
                    f"Step {i}: device_port '{step.device_port}' not in mission devices list."
                )
            if not step.command.strip():
                errors.append(f"Step {i}: command is empty.")
        return errors

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "devices": self.devices,
            "steps": [s.to_dict() for s in self.steps],
            "created_at": self.created_at.isoformat(),
            "status": self.status.value,
            "tags": self.tags,
            "repeat_count": self.repeat_count,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Mission:
        data = dict(data)
        data["steps"] = [MissionStep.from_dict(s, index)
                         for index, s in enumerate(data.get("steps", []))]
        data["status"] = MissionStatus(data.get("status", "draft"))
        if isinstance(data.get("created_at"), str):
            data["created_at"] = datetime.fromisoformat(data["created_at"])
        return cls(**data)
