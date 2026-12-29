"""Tests for the 8-state task execution lifecycle machine."""

from __future__ import annotations

import pytest

from freefall.tasks.state import InvalidTransitionError, TaskExecution, TaskState
from freefall.typed_text import forget_all, remember


def test_happy_path_lifecycle_and_legacy_status():
    seen = []
    task = TaskExecution(task_id=1, description="open VS Code", _on_transition=lambda tr, _: seen.append(tr.to_state))
    assert task.state == TaskState.IDLE
    assert task.legacy_status == "queued"

    task.transition(TaskState.PLANNING, "start")
    assert task.legacy_status == "active"

    task.transition(TaskState.WAITING_FOR_APPROVAL, "risky step")
    task.transition(TaskState.EXECUTING, "approved")
    task.add_action("a1", "launch code")
    task.start_action("a1")
    task.mark_completed("a1")
    task.transition(TaskState.VERIFYING, "check window")
    task.complete("VS Code opened")

    assert task.state == TaskState.COMPLETED
    assert task.is_terminal
    assert task.legacy_status == "done"
    assert task.total_retries == 0
    assert seen == [
        TaskState.PLANNING,
        TaskState.WAITING_FOR_APPROVAL,
        TaskState.EXECUTING,
        TaskState.VERIFYING,
        TaskState.COMPLETED,
    ]


def test_invalid_transitions_rejected():
    task = TaskExecution(task_id=2, description="bad jumps")
    with pytest.raises(InvalidTransitionError):
        task.transition(TaskState.EXECUTING)

    task.transition(TaskState.PLANNING)
    task.complete("done")
    with pytest.raises(InvalidTransitionError):
        task.transition(TaskState.PLANNING)


def test_no_duplicate_execution_of_completed_action():
    task = TaskExecution(task_id=3, description="idempotent", max_retries=2)
    task.transition(TaskState.PLANNING)
    task.transition(TaskState.EXECUTING)
    task.add_action("a1", "create folder")
    task.start_action("a1")
    task.mark_completed("a1")

    assert task.can_retry("a1") is False
    with pytest.raises(ValueError, match="already completed"):
        task.start_action("a1")


def test_bounded_retry_on_failure():
    task = TaskExecution(task_id=4, description="retryable", max_retries=1)
    task.transition(TaskState.PLANNING)
    task.transition(TaskState.EXECUTING)
    task.add_action("a1", "click button")

    assert task.can_retry("a1") is True
    task.start_action("a1")
    task.mark_failed("a1", "transient timeout")
    assert task.can_retry("a1") is True

    task.start_action("a1")
    task.mark_failed("a1", "still failing")
    assert task.can_retry("a1") is False
    assert task.total_retries == 1
    with pytest.raises(ValueError, match="cannot be retried"):
        task.start_action("a1")


def test_timeout_and_cancel_are_safe():
    t1 = TaskExecution(task_id=5, description="slow task", timeout_s=10.0, created_at=100.0, updated_at=100.0)
    t1.transition(TaskState.PLANNING, now=101.0)
    assert t1.check_timeout(now=109.9) is False
    assert t1.check_timeout(now=110.0) is True
    assert t1.state == TaskState.FAILED

    t2 = TaskExecution(task_id=6, description="user stop")
    t2.transition(TaskState.PLANNING)
    t2.cancel("Esc pressed")
    assert t2.state == TaskState.CANCELLED
    t2.cancel("duplicate cancel is no-op")
    assert t2.state == TaskState.CANCELLED


def test_snapshot_scrubs_typed_secrets():
    secret = "SuperSecretP@ssw0rd!"
    remember(secret)
    try:
        task = TaskExecution(task_id=7, description="sign in")
        task.transition(TaskState.PLANNING)
        task.add_action("a1", f"type {secret}")
        task.complete(f"entered {secret}")
        snap = task.to_dict()
        assert secret not in str(snap)
        assert snap["state"] == "COMPLETED"
        assert snap["legacy_status"] == "done"
    finally:
        forget_all()
