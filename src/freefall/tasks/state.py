"""Explicit task execution state machine wrapping Freefall's TaskStore.

Provides the 8-state lifecycle (IDLE, PLANNING, WAITING_FOR_APPROVAL,
EXECUTING, VERIFYING, COMPLETED, FAILED, CANCELLED), validated transitions,
bounded retry tracking (never repeating a completed action), timeout checks,
and UI-friendly progress snapshots — without altering the wire protocol or
breaking the existing SQLite TaskStore ('active', 'queued', 'done').
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from ..typed_text import scrub as scrub_typed


class TaskState(str, Enum):
    IDLE = "IDLE"
    PLANNING = "PLANNING"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL_STATES = frozenset({TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED})

# Valid transitions between task states. Terminal states accept no outgoing edges.
ALLOWED_TRANSITIONS: dict[TaskState, frozenset[TaskState]] = {
    TaskState.IDLE: frozenset({TaskState.PLANNING, TaskState.CANCELLED}),
    TaskState.PLANNING: frozenset(
        {
            TaskState.WAITING_FOR_APPROVAL,
            TaskState.EXECUTING,
            TaskState.VERIFYING,
            TaskState.COMPLETED,
            TaskState.FAILED,
            TaskState.CANCELLED,
        }
    ),
    TaskState.WAITING_FOR_APPROVAL: frozenset(
        {
            TaskState.EXECUTING,
            TaskState.PLANNING,
            TaskState.FAILED,
            TaskState.CANCELLED,
        }
    ),
    TaskState.EXECUTING: frozenset(
        {
            TaskState.WAITING_FOR_APPROVAL,
            TaskState.VERIFYING,
            TaskState.PLANNING,
            TaskState.COMPLETED,
            TaskState.FAILED,
            TaskState.CANCELLED,
        }
    ),
    TaskState.VERIFYING: frozenset(
        {
            TaskState.COMPLETED,
            TaskState.PLANNING,
            TaskState.EXECUTING,
            TaskState.FAILED,
            TaskState.CANCELLED,
        }
    ),
    TaskState.COMPLETED: frozenset(),
    TaskState.FAILED: frozenset(),
    TaskState.CANCELLED: frozenset(),
}


class InvalidTransitionError(ValueError):
    """Raised when a task attempts an illegal lifecycle transition."""


@dataclass
class ActionRecord:
    action_id: str
    description: str
    attempts: int = 0
    status: str = "pending"  # pending | completed | failed
    error: str = ""
    started_at: float | None = None
    finished_at: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "description": scrub_typed(self.description),
            "attempts": self.attempts,
            "status": self.status,
            "error": scrub_typed(self.error),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }


@dataclass(frozen=True)
class Transition:
    from_state: TaskState
    to_state: TaskState
    reason: str
    at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "from": self.from_state.value,
            "to": self.to_state.value,
            "reason": scrub_typed(self.reason),
            "at": self.at,
        }


@dataclass
class TaskExecution:
    task_id: int
    description: str
    state: TaskState = TaskState.IDLE
    timeout_s: float = 120.0
    max_retries: int = 2
    planned_actions: list[ActionRecord] = field(default_factory=list)
    completed_actions: list[ActionRecord] = field(default_factory=list)
    failed_actions: list[ActionRecord] = field(default_factory=list)
    result: str = ""
    error: str = ""
    created_at: float = field(default_factory=time.monotonic)
    updated_at: float = field(default_factory=time.monotonic)
    history: list[Transition] = field(default_factory=list)
    _by_id: dict[str, ActionRecord] = field(default_factory=dict, repr=False, compare=False)
    _on_transition: Callable[[Transition, TaskExecution], None] | None = field(
        default=None, repr=False, compare=False
    )

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def legacy_status(self) -> str:
        """Map to existing SQLite TaskStore status values ('active'|'queued'|'done')."""
        if self.state == TaskState.IDLE:
            return "queued"
        if self.state in TERMINAL_STATES:
            return "done"
        return "active"

    def transition(self, target: TaskState, reason: str = "", *, now: float | None = None) -> Transition:
        if target not in ALLOWED_TRANSITIONS[self.state]:
            raise InvalidTransitionError(f"cannot transition task #{self.task_id} from {self.state.value} to {target.value}")
        at = self.updated_at if now is None else now
        if now is None:
            at = time.monotonic()
        tr = Transition(self.state, target, reason, at)
        self.state = target
        self.updated_at = at
        self.history.append(tr)
        if self._on_transition is not None:
            self._on_transition(tr, self)
        return tr

    def add_action(self, action_id: str, description: str) -> ActionRecord:
        if action_id in self._by_id:
            raise ValueError(f"duplicate action_id {action_id!r} in task #{self.task_id}")
        rec = ActionRecord(action_id=action_id, description=description)
        self._by_id[action_id] = rec
        self.planned_actions.append(rec)
        return rec

    def _get_action(self, action_id: str) -> ActionRecord:
        if action_id not in self._by_id:
            raise KeyError(f"unknown action_id {action_id!r} in task #{self.task_id}")
        return self._by_id[action_id]

    def can_retry(self, action_id: str) -> bool:
        """True only if the action has not completed and has retries left.

        Never blindly repeat an action that may already have succeeded.
        """
        rec = self._get_action(action_id)
        if rec.status == "completed":
            return False
        if self.is_terminal:
            return False
        return rec.attempts < (1 + self.max_retries)

    def start_action(self, action_id: str, *, now: float | None = None) -> ActionRecord:
        rec = self._get_action(action_id)
        if rec.status == "completed":
            raise ValueError(f"action {action_id!r} already completed; refusing duplicate execution")
        if not self.can_retry(action_id):
            raise ValueError(f"action {action_id!r} cannot be retried (attempts={rec.attempts}, max={self.max_retries})")
        rec.attempts += 1
        rec.status = "pending"
        rec.started_at = time.monotonic() if now is None else now
        self.updated_at = rec.started_at
        return rec

    def mark_completed(self, action_id: str, *, now: float | None = None) -> None:
        rec = self._get_action(action_id)
        if rec.status == "completed":
            return
        rec.status = "completed"
        rec.error = ""
        rec.finished_at = time.monotonic() if now is None else now
        self.updated_at = rec.finished_at
        self.completed_actions.append(rec)

    def mark_failed(self, action_id: str, error: str, *, now: float | None = None) -> None:
        rec = self._get_action(action_id)
        rec.status = "failed"
        rec.error = error
        rec.finished_at = time.monotonic() if now is None else now
        self.updated_at = rec.finished_at
        self.failed_actions.append(rec)

    def complete(self, result: str = "", *, now: float | None = None) -> None:
        self.result = result
        self.transition(TaskState.COMPLETED, result or "completed", now=now)

    def fail(self, error: str, *, now: float | None = None) -> None:
        self.error = error
        self.transition(TaskState.FAILED, error, now=now)

    def cancel(self, reason: str = "cancelled by user", *, now: float | None = None) -> None:
        if self.is_terminal:
            return
        self.error = reason
        self.transition(TaskState.CANCELLED, reason, now=now)

    def is_timed_out(self, *, now: float | None = None) -> bool:
        if self.is_terminal or self.timeout_s <= 0:
            return False
        current = time.monotonic() if now is None else now
        return (current - self.created_at) >= self.timeout_s

    def check_timeout(self, *, now: float | None = None) -> bool:
        """Fail the task if it exceeded `timeout_s`. Returns True when timed out."""
        if self.is_timed_out(now=now):
            self.fail(f"task timed out after {self.timeout_s:.1f}s", now=now)
            return True
        return False

    @property
    def total_retries(self) -> int:
        return sum(max(0, a.attempts - 1) for a in self.planned_actions)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "description": self.description,
            "state": self.state.value,
            "legacy_status": self.legacy_status,
            "planned_actions": [a.to_dict() for a in self.planned_actions],
            "completed_actions": [a.to_dict() for a in self.completed_actions],
            "failed_actions": [a.to_dict() for a in self.failed_actions],
            "retries": self.total_retries,
            "max_retries": self.max_retries,
            "timeout_s": self.timeout_s,
            "result": scrub_typed(self.result),
            "error": scrub_typed(self.error),
            "history": [t.to_dict() for t in self.history],
        }
