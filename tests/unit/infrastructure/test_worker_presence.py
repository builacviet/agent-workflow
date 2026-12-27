"""Unit tests for DockerWorkerPresence and PR reconciliation interval wiring."""

from __future__ import annotations

import subprocess

import pytest

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.composition.ci_deps import _resolve_pr_reconciliation_interval
from agent_workflow.infrastructure.runtime.worker_presence import DockerWorkerPresence


def test_worker_presence_returns_true_when_label_matches() -> None:
    calls: list[tuple[str, ...]] = []

    def runner(cmd, **kwargs):
        calls.append(tuple(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="abc123\n", stderr="")

    presence = DockerWorkerPresence(runner=runner)
    assert presence.is_running("disp-1") is True
    assert len(calls) == 1
    assert "label=org.agent-workflow.sandbox.dispatch=disp-1" in calls[0]


def test_worker_presence_returns_true_when_name_matches() -> None:
    outputs = ["", "def456\n"]

    def runner(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=outputs.pop(0), stderr="")

    presence = DockerWorkerPresence(runner=runner)
    assert presence.is_running("disp-2") is True


def test_worker_presence_returns_false_when_no_container_running() -> None:
    def runner(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    presence = DockerWorkerPresence(runner=runner)
    assert presence.is_running("disp-3") is False


def test_worker_presence_fails_safe_true_on_error_or_nonzero_exit() -> None:
    def boom_runner(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5.0)

    def error_runner(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="docker down")

    assert DockerWorkerPresence(runner=boom_runner).is_running("disp-4") is True
    assert DockerWorkerPresence(runner=error_runner).is_running("disp-5") is True


def test_worker_presence_returns_false_for_blank_id() -> None:
    def runner(cmd, **kwargs):
        raise AssertionError("runner should not be called for blank dispatch_id")

    assert DockerWorkerPresence(runner=runner).is_running("   ") is False


def test_resolve_pr_reconciliation_interval_validation() -> None:
    assert _resolve_pr_reconciliation_interval({}) is None
    assert (
        _resolve_pr_reconciliation_interval(
            {"WFC_PR_RECONCILIATION_INTERVAL_SECONDS": "200"}
        )
        == 200.0
    )
    with pytest.raises(InvalidApplicationRequestError):
        _resolve_pr_reconciliation_interval(
            {"WFC_PR_RECONCILIATION_INTERVAL_SECONDS": "60"}
        )
    with pytest.raises(InvalidApplicationRequestError):
        _resolve_pr_reconciliation_interval(
            {"WFC_PR_RECONCILIATION_INTERVAL_SECONDS": "not-a-number"}
        )
