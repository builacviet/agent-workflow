"""Unit tests for dynamic DB dispatch SQL selection, worktree derivation, and agent catalog resolution."""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import replace
from unittest.mock import Mock

import pytest
from sqlalchemy.dialects import postgresql

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.dtos import RuntimeSpec
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.infrastructure.config.controller_settings import AgentSettings
from agent_workflow.infrastructure.config.resolved_controller import WorkerSettings
from agent_workflow.infrastructure.database.repositories.dispatch_ledger import (
    PostgresDispatchLedger,
)
from agent_workflow.infrastructure.runtime.registry import (
    resolve_task_runtime_spec,
    spec_allowed_by_agents,
)
from agent_workflow.infrastructure.runtime.worker_config import (
    resolve_dynamic_task_settings,
)

SHA = "a" * 40
IMAGE_A = "sha256:" + "1" * 64
IMAGE_B = "sha256:" + "2" * 64


def _make_assignment(metadata: dict) -> CoderAssignmentOutput:
    task = ReviewTask(
        task_id="SH-02B-2",
        repository=REPOSITORY,
        branch="codex/sh-02b-2",
        base_sha=SHA,
        current_head_sha=None,
        requested_effort="medium",
        require_verified_effort=0,
        max_review_rounds=2,
        completed_review_rounds=0,
        status=WorkflowStatus.READY,
        created_at=0.0,
        updated_at=0.0,
        context_paths=(),
        spec_json=json.dumps(metadata),
    )
    return CoderAssignmentOutput(
        GetReviewContextOutput(task, 1, 2, None, None, (), ()), ()
    )


def _agent(
    agent_id: str = "codex-default",
    *,
    enabled: bool = True,
    provider: str = "openai",
    model: str = "gpt-5.4",
    effort: str | None = "medium",
    allowed_providers: tuple[str, ...] | None = None,
    allowed_models: tuple[str, ...] | None = None,
) -> AgentSettings:
    return AgentSettings(
        id=agent_id,
        runtime="codex",
        provider=provider,
        model=model,
        effort=effort,
        enabled=enabled,
        allowed_providers=allowed_providers,
        allowed_models=allowed_models,
        image=IMAGE_B,
        credential="codex-auth",
    )


def _worker_settings(worktrees_root: str | None = None) -> WorkerSettings:
    return WorkerSettings(
        repository=REPOSITORY,
        runtime="codex",
        provider="openai",
        model="gpt-5.4",
        effort="medium",
        trusted_git_image_id=IMAGE_A,
        agent_runtime_image_id=IMAGE_B,
        worktrees_root=worktrees_root,
    )


def test_claim_sql_dynamic_mode_filters_dependencies_statuses_and_orders(monkeypatch):
    from contextlib import nullcontext

    from agent_workflow.infrastructure.database.repositories import dispatch_ledger

    monkeypatch.setattr(
        dispatch_ledger, "SqlAlchemyUnitOfWork", lambda _session: nullcontext()
    )
    statements: list[str] = []

    class FakeResult:
        def first(self):
            return None

        def scalars(self):
            return []

    class FakeSession:
        def execute(self, stmt, _params=None):
            if hasattr(stmt, "compile"):
                compiled = str(
                    stmt.compile(
                        dialect=postgresql.dialect(),
                        compile_kwargs={"literal_binds": True},
                    )
                )
                statements.append(compiled)
            return FakeResult()

        def begin(self):
            return Mock(is_active=True)

        def connection(self):
            return Mock()

    class FakeFactory:
        @contextmanager
        def get_scoped_session(self):
            yield FakeSession()

    ledger = PostgresDispatchLedger(
        FakeFactory(),  # type: ignore[arg-type]
        role="dev",
        phase="code",
        identity=DispatchIdentity(1, 2, "fixture-app", 123),
    )

    assert ledger.claim(None, 300) is None
    select_stmt = next(s for s in statements if "FROM tasks" in s)
    assert "tasks.status IN ('READY', 'CHANGES_REQUESTED')" in select_stmt
    assert "DRAFT" not in select_stmt
    assert "NOT (EXISTS (" in select_stmt
    assert "task_dependencies" in select_stmt
    assert "!= 'MERGED'" in select_stmt
    assert (
        "ORDER BY tasks.priority ASC, tasks.created_at ASC, tasks.task_id ASC FOR UPDATE"
        in select_stmt
    )
    assert "tasks.task_id IN" not in select_stmt

    statements.clear()
    assert ledger.claim({"T-1"}, 300) is None
    allowlist_stmt = next(s for s in statements if "FROM tasks" in s)
    assert "tasks.task_id IN ('T-1')" in allowlist_stmt


def test_resolve_dynamic_task_settings_derives_worktree_and_validates_write_paths(
    tmp_path,
):
    wt_root = (tmp_path / "worktrees").resolve()
    task_wt = wt_root / "SH-02B-2"
    task_wt.mkdir(parents=True)
    (task_wt / ".git").write_text("gitdir: /repo/.git/worktrees/SH-02B-2\n")

    config = _worker_settings(worktrees_root=str(wt_root))
    resolved = resolve_dynamic_task_settings(
        config,
        "SH-02B-2",
        {"allowed_write_paths": ["src/agent_workflow/application/dispatch"]},
    )
    assert resolved.worktree == f"{wt_root}/SH-02B-2"
    assert resolved.write_paths == ("src/agent_workflow/application/dispatch",)
    assert resolved.handoff_path == ".handoff/SH-02B-2.md"


@pytest.mark.parametrize(
    "bad_task_id",
    ["../escape", "a/b", "a\\b", ".git", "CON", "task..bad", "", " task"],
)
def test_resolve_dynamic_task_settings_rejects_unsafe_task_id(tmp_path, bad_task_id):
    wt_root = (tmp_path / "worktrees").resolve()
    wt_root.mkdir()
    config = _worker_settings(worktrees_root=str(wt_root))
    with pytest.raises(RuntimeContractError, match="unsafe dynamic task_id"):
        resolve_dynamic_task_settings(
            config, bad_task_id, {"allowed_write_paths": ["src/a.py"]}
        )


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {"allowed_write_paths": []},
        {"allowed_write_paths": "src/a.py"},
        {"allowed_write_paths": ["src/a.py", "src/a.py"]},
        {"allowed_write_paths": ["../escape.py"]},
        {"allowed_write_paths": [".git/config"]},
    ],
)
def test_resolve_dynamic_task_settings_fails_closed_on_invalid_write_paths(
    tmp_path, metadata
):
    wt_root = (tmp_path / "worktrees").resolve()
    task_wt = wt_root / "SH-02B-2"
    task_wt.mkdir(parents=True)
    (task_wt / ".git").write_text("gitdir: /repo/.git/worktrees/SH-02B-2\n")

    config = _worker_settings(worktrees_root=str(wt_root))
    with pytest.raises(RuntimeContractError):
        resolve_dynamic_task_settings(config, "SH-02B-2", metadata)


def test_resolve_task_runtime_spec_fallback_and_catalog_overrides():
    config = _worker_settings()
    agents = (
        _agent(
            "codex-flex",
            provider="openai",
            model="gpt-5.4",
            effort="medium",
            allowed_providers=("openai", "azure-openai"),
            allowed_models=("gpt-5.4", "gpt-5.3-codex"),
        ),
        _agent("codex-disabled", enabled=False),
    )

    # Absent phase_assignments -> fallback to default WorkerSettings
    fallback = resolve_task_runtime_spec(config, agents, _make_assignment({}))
    assert fallback == RuntimeSpec("codex", "openai", "gpt-5.4", "medium")
    assert fallback.agent_id is None
    assert spec_allowed_by_agents(config, fallback, ()) is True

    # Valid override within allowlists
    overridden = resolve_task_runtime_spec(
        config,
        agents,
        _make_assignment(
            {
                "phase_assignments": {
                    "dev.code": {
                        "agent": "codex-flex",
                        "provider": "azure-openai",
                        "model": "gpt-5.3-codex",
                        "effort": "high",
                    }
                }
            }
        ),
    )
    assert overridden == RuntimeSpec(
        "codex", "azure-openai", "gpt-5.3-codex", "high", agent_id="codex-flex"
    )
    assert spec_allowed_by_agents(config, overridden, agents) is True

    # Fail-closed cases
    for bad_assignment in (
        {"agent": "unknown-agent"},
        {"agent": "codex-disabled"},
        {"agent": "codex-flex", "provider": "anthropic"},
        {"agent": "codex-flex", "model": "unapproved-model"},
    ):
        with pytest.raises(RuntimeAdmissionError):
            resolve_task_runtime_spec(
                config,
                agents,
                _make_assignment({"phase_assignments": {"dev.code": bad_assignment}}),
            )


def test_runtime_registry_loads_new_catalog_models_and_respects_disabled_efforts():
    from agent_workflow.app_config import AppConfig
    from agent_workflow.composition.dispatch_deps import (
        _build_runtime_registry,
        _resolve_runtime_allowed_models,
    )
    from agent_workflow.domain.runtime.dynamic_config import (
        validate_runtime_model_config,
    )

    config, app_config = _worker_settings(), AppConfig.from_env({})
    model = validate_runtime_model_config(
        runtime="codex",
        model="gpt-future-model",
        provider="openai",
        quota_bucket="openai",
        supported_efforts=("high",),
    )
    assert _resolve_runtime_allowed_models(config, app_config, "codex", (model,)) == (
        model.model,
    )
    registry = _build_runtime_registry(config, app_config, (model,))
    spec = RuntimeSpec("codex", "openai", model.model, "high")
    kwargs = dict(role="dev", phase="code", required_capabilities=frozenset())
    registry.validate_selection(spec, **kwargs)
    from agent_workflow.application.runtime.dtos import RuntimeRequest

    plan = registry.plan(RuntimeRequest(spec, "dev", "code", "a" * 32, "a" * 40))
    assert ("WFC_PLUGIN_MODEL", model.model) in plan.env
    with pytest.raises(RuntimeAdmissionError):
        registry.validate_selection(replace(spec, effort="low"), **kwargs)
    with pytest.raises(RuntimeAdmissionError):
        registry.validate_selection(replace(spec, model=config.model), **kwargs)
    for blocked in (
        replace(model, enabled=False),
        replace(model, provider="google"),
        replace(model, runtime="agy"),
    ):
        with pytest.raises(RuntimeAdmissionError):
            _build_runtime_registry(config, app_config, (blocked,)).validate_selection(
                spec, **kwargs
            )


def test_runtime_registry_refresh_observes_catalog_changes_without_restart():
    from agent_workflow.app_config import AppConfig
    from agent_workflow.composition.dispatch_deps import _build_runtime_registry
    from agent_workflow.domain.runtime.dynamic_config import (
        validate_runtime_model_config,
    )

    config, app_config = _worker_settings(), AppConfig.from_env({})
    entry = validate_runtime_model_config(
        runtime="codex",
        model="gpt-hot-loaded",
        provider="openai",
        quota_bucket="openai",
        supported_efforts=("high",),
    )
    catalog = [entry]

    def provider():
        return _build_runtime_registry(config, app_config, tuple(catalog))

    registry = _build_runtime_registry(config, app_config, registry_provider=provider)
    spec = RuntimeSpec("codex", "openai", entry.model, "high")
    kwargs = dict(role="dev", phase="code", required_capabilities=frozenset())
    registry.validate_selection(spec, **kwargs)
    catalog[0] = replace(entry, enabled=False)
    with pytest.raises(RuntimeAdmissionError):
        registry.validate_selection(spec, **kwargs)
    catalog[0] = replace(entry, supported_efforts=("low",))
    with pytest.raises(RuntimeAdmissionError):
        registry.validate_selection(spec, **kwargs)
    registry.validate_selection(replace(spec, effort="low"), **kwargs)


def test_dispatch_shares_preflight_registry_and_lazily_loads_catalog(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from agent_workflow.app_config import AppConfig
    from agent_workflow.composition import dispatch_deps
    from agent_workflow.domain.runtime.dynamic_config import RuntimeModelConfig
    from tests.unit.infrastructure.test_worker_config import controller_settings

    config = _worker_settings().model_copy(update={"model": "gpt-6-luna"})
    app_config = AppConfig.from_env({})
    settings = controller_settings(config, app_config)
    factory = object()
    entry = RuntimeModelConfig(
        "codex", "gpt-lazy-catalog", "openai", "openai", ("high",)
    )
    loader = Mock(return_value=(entry,))
    seen = {}
    kwargs = dict(role="dev", phase="code", required_capabilities=frozenset())

    def preflight(actual_config, registry):
        assert actual_config is config
        loader.assert_not_called()
        registry.validate_selection(
            RuntimeSpec("codex", "openai", config.model, "high"), **kwargs
        )
        seen["registry"] = registry

    def create_use_case(actual_config, actual_factory, *, registry, app_config):
        assert actual_config is config and actual_factory is factory
        assert registry is seen["registry"]
        return SimpleNamespace(registry=registry)

    monkeypatch.setattr(dispatch_deps, "validate_sandbox_state_dir", lambda _: None)
    monkeypatch.setattr(dispatch_deps, "validate_dispatch_worker_config", preflight)
    monkeypatch.setattr(
        dispatch_deps.PostgresFactory, "open", lambda _: nullcontext(factory)
    )
    monkeypatch.setattr(dispatch_deps, "load_runtime_models", loader)
    monkeypatch.setattr(dispatch_deps, "create_dispatch_use_case", create_use_case)
    monkeypatch.setattr(
        dispatch_deps,
        "create_orphan_recovery_use_case",
        lambda *a, **kw: SimpleNamespace(execute=lambda: None),
    )
    with dispatch_deps.compose_dispatch_execution(settings, environ={}) as use_case:
        loader.assert_not_called()
        assert use_case.registry is seen["registry"]
        use_case.registry.validate_selection(
            RuntimeSpec("codex", "openai", entry.model, "high"), **kwargs
        )
        loader.assert_called_once_with(factory)
        with pytest.raises(RuntimeAdmissionError):
            use_case.registry.validate_selection(
                RuntimeSpec("codex", "openai", config.model, "high"), **kwargs
            )
