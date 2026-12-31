"""Unit tests for SH-OPT-5 auto-resolve base_sha, MCP pin guard, and migration."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.dispatch.run_dispatch_pass import RunDispatchPassUseCase
from agent_workflow.application.exceptions import RuntimeAdmissionError
from agent_workflow.application.task.backlog_dtos import UNSET
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.infrastructure.git.github_base_sha_resolver import (
    TrustedGitHubBaseShaResolver,
)
from agent_workflow.interfaces.mcp import tools as mcp_tools

VALID_SHA = "a" * 40
MANUAL_SHA = "b" * 40


class _FakeLeadership:
    def try_acquire(self) -> bool:
        return True

    def is_held(self) -> bool:
        return True

    def release(self) -> bool:
        return True


class _FakeDispatch:
    def __init__(self, *, needs_base: bool, claim_result: DispatchClaim | None = None):
        self._needs_base = needs_base
        self._claim_result = claim_result
        self.calls: list[tuple[str, object]] = []

    def needs_base_sha(self, task_ids: set[str] | None = None) -> bool:
        self.calls.append(("needs_base_sha", task_ids))
        return self._needs_base

    def claim(
        self,
        task_ids: set[str] | None,
        timeout: int,
        *,
        track_pre_launch: bool = False,
        resolved_base_sha: str | None = None,
    ) -> DispatchClaim | None:
        self.calls.append(("claim", resolved_base_sha))
        return self._claim_result

    def finish(self, dispatch_id: str, sha: str) -> None:
        self.calls.append(("finish", sha))

    def block(
        self,
        dispatch_id: str,
        detail: str | None = None,
        *,
        pre_publish: bool = False,
    ) -> None:
        self.calls.append(("block", detail))

    def escalate_local_test_failure(
        self, dispatch_id: str, task_id: str, detail: str
    ) -> None:
        self.calls.append(("escalate", detail))


class _FakeResolver:
    def __init__(self, sha: str | Exception):
        self._sha = sha
        self.calls: list[tuple[str, str]] = []

    def resolve_base_sha(self, repository: str, branch: str = "main") -> str:
        self.calls.append((repository, branch))
        if isinstance(self._sha, Exception):
            raise self._sha
        return self._sha


class _FakeAssignmentReader:
    def get_coder_assignment(self, task_id: str):
        raise AssertionError("not expected to run in claim-only test")


class _FakeAgentExecution:
    def execute(self, claim, context, guard):
        raise AssertionError("not expected to run in claim-only test")


def test_dispatch_pass_resolves_base_sha_before_claim_when_needed() -> None:
    dispatch = _FakeDispatch(needs_base=True, claim_result=None)
    resolver = _FakeResolver(VALID_SHA)
    use_case = RunDispatchPassUseCase(
        leadership=_FakeLeadership(),
        dispatch=dispatch,
        assignment=_FakeAssignmentReader(),
        agent_execution=_FakeAgentExecution(),
        base_sha_resolver=resolver,
    )

    assert use_case.execute(None, timeout=600) is False
    assert resolver.calls == [("builacviet/agent-workflow", "main")]
    assert dispatch.calls == [
        ("needs_base_sha", None),
        ("claim", VALID_SHA),
    ]


def test_dispatch_pass_skips_resolver_when_no_null_base_sha_task() -> None:
    dispatch = _FakeDispatch(needs_base=False, claim_result=None)
    resolver = _FakeResolver(VALID_SHA)
    use_case = RunDispatchPassUseCase(
        leadership=_FakeLeadership(),
        dispatch=dispatch,
        assignment=_FakeAssignmentReader(),
        agent_execution=_FakeAgentExecution(),
        base_sha_resolver=resolver,
    )

    assert use_case.execute(None, timeout=600) is False
    assert resolver.calls == []
    assert dispatch.calls == [
        ("needs_base_sha", None),
        ("claim", None),
    ]


def test_dispatch_pass_fails_closed_when_resolver_errors() -> None:
    dispatch = _FakeDispatch(needs_base=True, claim_result=None)
    resolver = _FakeResolver(RuntimeAdmissionError("github down"))
    use_case = RunDispatchPassUseCase(
        leadership=_FakeLeadership(),
        dispatch=dispatch,
        assignment=_FakeAssignmentReader(),
        agent_execution=_FakeAgentExecution(),
        base_sha_resolver=resolver,
    )

    with pytest.raises(RuntimeAdmissionError, match="github down"):
        use_case.execute(None, timeout=600)
    assert dispatch.calls == [("needs_base_sha", None)]


def test_trusted_github_base_sha_resolver_returns_valid_sha(tmp_path: Path) -> None:
    pem = tmp_path / "app.pem"
    pem.write_text("fake-key", encoding="utf-8")
    config = SimpleNamespace(
        app_id=123,
        installation_id=456,
        app_slug="worker-bot",
        bot_id=789,
        pem=str(pem),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "ghs_test_token"})
        if request.url.path == "/repos/builacviet/agent-workflow/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": VALID_SHA}})
        return httpx.Response(404, json={"message": "not found"})

    resolver = TrustedGitHubBaseShaResolver(
        config,
        transport=httpx.MockTransport(handler),
        signer=lambda payload, key, algorithm: "header.payload.signature",
    )
    assert resolver.resolve_base_sha("builacviet/agent-workflow") == VALID_SHA


def test_trusted_github_base_sha_resolver_fails_closed_on_invalid_sha(
    tmp_path: Path,
) -> None:
    pem = tmp_path / "app.pem"
    pem.write_text("fake-key", encoding="utf-8")
    config = SimpleNamespace(
        app_id=123,
        installation_id=456,
        app_slug="worker-bot",
        bot_id=789,
        pem=str(pem),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "ghs_test_token"})
        return httpx.Response(200, json={"object": {"sha": "not-a-sha"}})

    resolver = TrustedGitHubBaseShaResolver(
        config,
        transport=httpx.MockTransport(handler),
        signer=lambda payload, key, algorithm: "header.payload.signature",
    )
    with pytest.raises(RuntimeAdmissionError, match="invalid base_sha"):
        resolver.resolve_base_sha("builacviet/agent-workflow")


class _FakeMcp:
    def __init__(self) -> None:
        self.tools: dict[str, object] = {}
        self.settings = SimpleNamespace(auth=None)

    def tool(self, *args, **kwargs):
        def decorator(fn):
            self.tools[fn.__name__] = fn
            return fn

        return decorator


def _make_summary(base_sha: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        task_id="T-1",
        title="Title",
        status=WorkflowStatus.DRAFT,
        repository="builacviet/agent-workflow",
        branch="codex/t1",
        base_sha=base_sha,
        requested_effort="medium",
        risk_level="medium",
        priority=100,
        parent_task_id=None,
        depends_on=(),
        dependencies_met=True,
        allowed_write_paths=(),
        suggested_missing_paths=(),
        protected_paths_warning=(),
        phase_assignments={},
        created_at=1.0,
        updated_at=1.0,
    )


def test_mcp_pin_base_sha_guard_and_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded_create = []
    recorded_update = []

    class _CreateUC:
        def execute(self, req):
            recorded_create.append(req)
            return _make_summary(req.base_sha)

    class _UpdateUC:
        def execute(self, req):
            recorded_update.append(req)
            return _make_summary(None if req.base_sha is UNSET else req.base_sha)

    @contextmanager
    def _writes_provider():
        yield (_CreateUC(), _UpdateUC())

    monkeypatch.setattr(mcp_tools, "authorize_context", lambda ctx: None)
    mcp = _FakeMcp()
    mcp_tools.register_tools(
        mcp,
        None,
        None,
        None,
        None,
        None,
        None,
        task_backlog_writes_provider=_writes_provider,
    )
    create_tool = mcp.tools["create_task"]
    update_tool = mcp.tools["update_task"]

    # Reject non-empty base_sha without pin_base_sha=True
    with pytest.raises(ValueError, match="pin_base_sha=True"):
        create_tool(
            task_id="T-1",
            title="Title",
            description="Desc",
            acceptance_criteria=["AC"],
            definition_of_done="DoD",
            repository="builacviet/agent-workflow",
            requested_effort="medium",
            risk_level="medium",
            require_verified_effort=False,
            context_paths=["src/a.py"],
            ctx=object(),
            base_sha=MANUAL_SHA,
        )

    # Allow non-empty base_sha with pin_base_sha=True
    res = create_tool(
        task_id="T-1",
        title="Title",
        description="Desc",
        acceptance_criteria=["AC"],
        definition_of_done="DoD",
        repository="builacviet/agent-workflow",
        requested_effort="medium",
        risk_level="medium",
        require_verified_effort=False,
        context_paths=["src/a.py"],
        ctx=object(),
        base_sha=MANUAL_SHA,
        pin_base_sha=True,
    )
    assert res["base_sha"] == MANUAL_SHA

    # update_task rejects non-empty base_sha without pin_base_sha=True
    with pytest.raises(ValueError, match="pin_base_sha=True"):
        update_tool(task_id="T-1", ctx=object(), base_sha=MANUAL_SHA)

    # update_task clears base_sha with "" without pin_base_sha=True
    update_tool(task_id="T-1", ctx=object(), base_sha="")
    assert recorded_update[-1].base_sha is None

    # update_task omits base_sha -> UNSET
    update_tool(task_id="T-1", ctx=object(), title="New")
    assert recorded_update[-1].base_sha is UNSET


def test_pg02n_migration_upgrade_and_downgrade_constraints() -> None:
    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[4] / "alembic")
    )
    graph = ScriptDirectory.from_config(config)
    rev = graph.get_revision("pg02n_ready_null_base_sha")
    assert rev is not None
    assert rev.down_revision == "pg02m_ready_status"
    assert "status IN ('QUEUED','READY')" in rev.module._CURRENT_CHECK
    assert "status = 'QUEUED'" in rev.module._LEGACY_CHECK
    assert DispatchIdentity is not None
