"""Unit tests for transitioning tasks.status to BLOCKED when CI repairs are exhausted."""

from __future__ import annotations

from contextlib import contextmanager

from agent_workflow.application.ci.use_cases.request_ci_repair import (
    MAX_CI_REPAIR_ROUNDS,
    RequestCiRepairUseCase,
)


class _FakeUow:
    def __init__(self) -> None:
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        pass


class _FakeRepo:
    def __init__(self, *, transitioned: bool = True) -> None:
        self.transitioned = transitioned
        self.calls: list[dict[str, object]] = []

    def request_repair(self, **kwargs) -> bool:
        return False

    def block_repair_exhausted(self, **kwargs) -> bool:
        self.calls.append(kwargs)
        return self.transitioned


def test_block_exhausted_commits_when_repair_limit_reached() -> None:
    uow = _FakeUow()
    repo = _FakeRepo(transitioned=True)

    @contextmanager
    def scope():
        yield uow, repo

    uc = RequestCiRepairUseCase(scope, clock=lambda: 1234.5)
    result = uc.block_exhausted(
        task_id="SH-REL-2",
        pr_number=352,
        head_sha="a" * 40,
        repair_heads=MAX_CI_REPAIR_ROUNDS,
    )
    assert result is True
    assert uow.committed is True
    assert len(repo.calls) == 1
    assert repo.calls[0]["task_id"] == "SH-REL-2"
    assert repo.calls[0]["now"] == 1234.5


def test_block_exhausted_noop_when_under_repair_limit() -> None:
    uow = _FakeUow()
    repo = _FakeRepo(transitioned=True)

    @contextmanager
    def scope():
        yield uow, repo

    uc = RequestCiRepairUseCase(scope, clock=lambda: 1234.5)
    result = uc.block_exhausted(
        task_id="SH-REL-2",
        pr_number=352,
        head_sha="a" * 40,
        repair_heads=MAX_CI_REPAIR_ROUNDS - 1,
    )
    assert result is False
    assert uow.committed is False
    assert repo.calls == []
