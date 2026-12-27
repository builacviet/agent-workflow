from unittest.mock import Mock, call

import pytest

from agent_workflow.application.dispatch.ports import ExpiredActiveDispatch
from agent_workflow.application.dispatch.recover_orphan_dispatches import (
    RecoverOrphanDispatchesUseCase,
)


@pytest.fixture
def ports():
    result = Mock()
    result.leadership.try_acquire.return_value = True
    result.leadership.is_held.return_value = True
    result.dispatch.list_expired_active.return_value = (
        ExpiredActiveDispatch("a" * 32, "TASK-1", 10.0),
        ExpiredActiveDispatch("b" * 32, "TASK-2", 20.0),
    )
    result.worker_presence.is_running.side_effect = [False, True]
    result.dispatch.recover_expired.return_value = "PRE_PUBLISH_BLOCKED"
    return result


def make_use_case(ports):
    return RecoverOrphanDispatchesUseCase(
        ports.leadership,
        ports.dispatch,
        ports.worker_presence,
        ports.owner_notifier,
        grace_seconds=60,
        clock=lambda: 100,
    )


def test_recovers_expired_orphan_and_notifies_owner_once(ports):
    assert make_use_case(ports).execute() == 1

    ports.dispatch.list_expired_active.assert_called_once_with(
        now=100, grace_seconds=60.0
    )
    ports.worker_presence.is_running.assert_has_calls([call("a" * 32), call("b" * 32)])
    ports.dispatch.recover_expired.assert_called_once_with(
        "a" * 32, now=100, grace_seconds=60.0
    )
    notice = ports.owner_notifier.notify.call_args.args[0]
    assert (notice.event_type, notice.task_id, notice.dispatch_id) == (
        "BLOCKED",
        "TASK-1",
        "a" * 32,
    )
    ports.leadership.release.assert_called_once()


def test_live_worker_is_preserved(ports):
    ports.dispatch.list_expired_active.return_value = (
        ExpiredActiveDispatch("a" * 32, "TASK-1", 10),
    )
    ports.worker_presence.is_running.side_effect = None
    ports.worker_presence.is_running.return_value = True

    assert make_use_case(ports).execute() == 0
    ports.dispatch.recover_expired.assert_not_called()
    ports.owner_notifier.notify.assert_not_called()


def test_repeated_recovery_does_not_repeat_notification(ports):
    ports.dispatch.recover_expired.return_value = None

    assert make_use_case(ports).execute() == 0
    ports.owner_notifier.notify.assert_not_called()


def test_recovery_requires_and_checks_leadership(ports):
    ports.leadership.try_acquire.return_value = False

    assert make_use_case(ports).execute() == 0
    ports.dispatch.list_expired_active.assert_not_called()
    ports.leadership.release.assert_not_called()

    ports.leadership.try_acquire.return_value = True
    ports.leadership.is_held.side_effect = [True, False]
    with pytest.raises(PermissionError, match="leadership lost"):
        make_use_case(ports).execute()
    ports.leadership.release.assert_called_once()


@pytest.mark.parametrize("grace", [-1, 3601, float("nan"), True])
def test_invalid_grace_period_is_rejected(ports, grace):
    with pytest.raises(ValueError, match="grace_seconds"):
        RecoverOrphanDispatchesUseCase(
            ports.leadership,
            ports.dispatch,
            ports.worker_presence,
            ports.owner_notifier,
            grace_seconds=grace,
        )
