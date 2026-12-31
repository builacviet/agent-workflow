"""Offline PG one-shot admission and lifecycle; all external effects are fake."""

import json
import runpy
import sqlite3
import sys
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from agent_workflow.app_config import AppConfig
from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.ports import RuntimeAdapters
from agent_workflow.application.runtime.services.agent_execution import (
    AgentExecutionService,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    GetCoderAssignmentUseCase,
)
from agent_workflow.application.task.use_cases.register_task_handoff import (
    RegisterTaskHandoffUseCase,
)
from agent_workflow.composition import ci_deps, dispatch_deps, worker_deps
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.runtime.dynamic_config import RuntimeModelConfig
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.infrastructure.database.models import CITask, Task
from agent_workflow.infrastructure.database.session_factory import PostgresFactory
from agent_workflow.infrastructure.runtime import docker_runtime, sandbox
from agent_workflow.infrastructure.runtime.codex_plugin import CodexCLIPlugin
from agent_workflow.infrastructure.runtime.registry import RuntimeRegistry
from agent_workflow.infrastructure.runtime.worker_payload import (
    worker_assignment_payload,
)
from agent_workflow.infrastructure.runtime.workspace import source_digest
from agent_workflow.interfaces.cli import controller_cli
from agent_workflow.interfaces.cli import dispatch_controller as dispatch_cli
from agent_workflow.interfaces.review_assignment_response import (
    coder_assignment_response,
)
from agent_workflow.workers.trusted_git import composition as trusted_composition
from agent_workflow.workers.trusted_git import main as trusted_worker
from agent_workflow.workers.trusted_git.infrastructure import (
    repository as worker_repository,
)
from tests.integration.postgres.test_pg_worker_wiring import (
    _bind_dependencies,
    compose_postgres_controller,
)
from tests.unit.application.test_agent_runtime import assignment_for
from tests.unit.infrastructure.test_worker_config import (
    controller_settings,
    worker_settings,
    yaml_document,
)

DSN = "postgresql+psycopg://user:pass@127.0.0.1/workflow_test"
PG_CONTROLLER = "agent_workflow.interfaces.cli.controller"
INPUT = "b" * 40
HEAD = "c" * 40


def _inject_dependencies(monkeypatch, dependencies):
    original = dispatch_deps.create_dispatch_use_case

    def create(config, factory, *, registry, app_config):
        use_case = original(config, factory, registry=registry, app_config=app_config)
        return _bind_dependencies(use_case, config, factory, dependencies, app_config)

    monkeypatch.setattr(dispatch_deps, "create_dispatch_use_case", create)


def forbidden(*args, **kwargs):
    pytest.fail("unexpected external effect or SQLite fallback")


@pytest.fixture
def offline_factory(monkeypatch):
    monkeypatch.setattr(PostgresFactory, "assert_schema_ready", lambda _: None)
    monkeypatch.setattr(
        dispatch_deps,
        "load_effective_agents_and_roles",
        lambda _factory, cfg: (cfg.agents, cfg.roles),
    )
    engine = create_engine("postgresql+psycopg://", creator=forbidden)
    monkeypatch.setattr(engine, "dispose", Mock(wraps=engine.dispose))
    factory = PostgresFactory(engine)

    def catalog(actual_factory):
        assert actual_factory is factory
        return (
            RuntimeModelConfig(
                "codex",
                "gpt-6-luna",
                "openai",
                "openai",
                ("low", "medium", "high", "xhigh"),
            ),
        )

    monkeypatch.setattr(dispatch_deps, "load_runtime_models", catalog)
    return factory


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("WFC_SANDBOX_STATE_DIR", str(tmp_path / "fences"))
    secret = tmp_path / ".secret"
    secret.mkdir()
    for name in ("worker", "controller"):
        (secret / f"{name}.pem").write_text("synthetic unused key")
    root = tmp_path / "worktree"
    root.mkdir()
    (root / ".git").write_text("synthetic linked worktree marker")
    return {
        "repository": REPOSITORY,
        "tasks": {"T": {"worktree": str(root), "write_paths": ["src"]}},
        "pem": str(secret / "worker.pem"),
        "app_id": 1,
        "installation_id": 2,
        "app_slug": "fixture-app",
        "bot_id": 123,
        "controller_github_app": {
            "app_id": 3,
            "installation_id": 4,
            "pem": str(secret / "controller.pem"),
        },
        "scratch": str(tmp_path / "scratch"),
        "codex_auth_volume": "agent-workflow-codex-auth-fixture",
        "trusted_git_image_id": "sha256:" + "1" * 64,
        "agent_runtime_image_id": "sha256:" + "2" * 64,
        "model": "gpt-6-luna",
    }


def run_dispatch(config, app_config):
    return dispatch_cli.run_dispatch_pass(
        controller_settings(config, app_config),
        compose=dispatch_deps.compose_dispatch_execution,
    ).worker_completed


def test_pg_once_cli_routes_without_sqlite(config, tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.yaml"
    path.write_text(yaml_document(config))
    monkeypatch.delenv("WFC_SANDBOX_STATE_DIR", raising=False)
    monkeypatch.setenv(
        "WFC_CONTROLLER_KEY_FILE", config["controller_github_app"]["pem"]
    )
    monkeypatch.setenv("WFC_CODER_KEY_FILE", config["pem"])
    monkeypatch.setenv("PG_RUNTIME_DSN", DSN)
    monkeypatch.setattr(sys, "argv", ["controller", str(path), "--once"])
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    execute = Mock(return_value=False)

    @contextmanager
    def compose(settings):
        assert set(settings.worker.tasks) == set(config["tasks"])
        assert settings.app_config.pg_runtime_dsn == DSN
        yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(dispatch_deps, "compose_dispatch_execution", compose)
    runpy.run_module(PG_CONTROLLER, run_name="__main__")
    execute.assert_called_once_with({"T"}, 1800)
    assert capsys.readouterr().out == "PostgreSQL dispatch: no work claimed.\n"


@pytest.mark.parametrize(
    "flags",
    [
        [],
        ["--ci-once", "--ci-watch"],
        ["--once", "--ci-watch"],
        ["--ci-w"],
        ["--acknowledge", "private-dispatch-id", "--reconciled"],
        ["--once", "--acknowledge", "private-dispatch-id"],
        ["--ci-once", "--reconciled"],
    ],
)
def test_pg_only_cli_rejects_unsupported_flags_before_config(
    monkeypatch, capsys, flags
):
    monkeypatch.setattr(sys, "argv", ["controller", "config.json", *flags])
    monkeypatch.setattr(controller_cli, "read_controller_config", forbidden)
    monkeypatch.setattr(dispatch_deps, "compose_dispatch_execution", forbidden)
    monkeypatch.setattr(ci_deps, "compose_ci_execution", forbidden)

    with pytest.raises(SystemExit) as error:
        runpy.run_module(PG_CONTROLLER, run_name="__main__")

    assert error.value.code == 2
    output = capsys.readouterr()
    assert not output.out
    assert "exactly one supported mode" in output.err
    assert "private-dispatch-id" not in output.err


@pytest.mark.parametrize("mode", ["--once", "--ci-once", "--ci-watch"])
@pytest.mark.parametrize("dsn", [None, "", "sqlite:///private-dsn.sqlite", DSN])
def test_pg_only_cli_rejects_invalid_dsn_or_stale_config_before_resources(
    config, tmp_path, monkeypatch, capsys, mode, dsn
):
    if dsn is None:
        monkeypatch.delenv("PG_RUNTIME_DSN", raising=False)
    else:
        monkeypatch.setenv("PG_RUNTIME_DSN", dsn)
    sqlite_path = tmp_path / "private-legacy.sqlite"
    if dsn == DSN:
        config["database"] = str(sqlite_path)
    path = tmp_path / "controller.json"
    path.write_text(json.dumps(config))
    monkeypatch.setattr(sys, "argv", ["controller", str(path), mode])
    monkeypatch.setattr(dispatch_deps, "compose_dispatch_execution", forbidden)
    monkeypatch.setattr(ci_deps, "compose_ci_execution", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)

    with pytest.raises(SystemExit) as error:
        runpy.run_module(PG_CONTROLLER, run_name="__main__")

    assert error.value.code == (1 if mode == "--once" else 2)
    output = capsys.readouterr()
    assert not output.out
    assert "configuration" in output.err or "PG_RUNTIME_DSN" in output.err
    assert "private-" not in output.err
    assert not sqlite_path.exists()


@pytest.mark.parametrize("dsn", [None, ""])
def test_pg_once_cli_without_dsn_never_calls_legacy(
    config, tmp_path, monkeypatch, capsys, dsn
):
    path = tmp_path / "config.json"
    sqlite_path = tmp_path / "misleading.sqlite"
    if dsn is None:
        monkeypatch.delenv("PG_RUNTIME_DSN", raising=False)
    else:
        config["database"] = str(sqlite_path)
        monkeypatch.setenv("PG_RUNTIME_DSN", dsn)
    path.write_text(json.dumps(config))
    monkeypatch.setattr(sys, "argv", ["controller", str(path), "--once"])
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    monkeypatch.setattr(dispatch_deps.PostgresFactory, "open", forbidden)
    with pytest.raises(SystemExit) as error:
        runpy.run_module(PG_CONTROLLER, run_name="__main__")
    assert error.value.code == 1
    assert "PG_RUNTIME_DSN" in capsys.readouterr().err
    assert not sqlite_path.exists()


@pytest.mark.parametrize("dsn", [None, "", "postgresql://bad"])
def test_missing_or_invalid_dsn_before_resources(config, monkeypatch, tmp_path, dsn):
    monkeypatch.delenv("PG_RUNTIME_DSN", raising=False)
    monkeypatch.setattr(dispatch_deps.PostgresFactory, "open", forbidden)
    monkeypatch.setattr(dispatch_deps, "create_runtime_adapters", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    monkeypatch.setattr(worker_deps, "SandboxManager", forbidden)
    sqlite_path = tmp_path / "misleading.sqlite"
    app = AppConfig()
    # Bypass model validation to ensure the entrypoint itself rejects it.
    app = app.model_copy(update={"pg_runtime_dsn": dsn})
    with pytest.raises(ValueError, match="PG_RUNTIME_DSN"):
        run_dispatch(config | {"database": str(sqlite_path)}, app)
    assert not sqlite_path.exists()


@pytest.mark.parametrize(
    "unsafe",
    [
        "tasks",
        "app_id",
        "missing_slug",
        "invalid_slug",
        "missing_bot_id",
        "invalid_bot_id",
        "pem",
        "same_key",
        "same_app",
        "same_installation",
        "timeout",
        "write_paths",
        "worktree",
        "image",
        "runtime",
        "model",
        "provider",
        "effort",
    ],
)
def test_unsafe_config_before_resources(config, monkeypatch, unsafe):
    monkeypatch.setattr(dispatch_deps.PostgresFactory, "open", forbidden)
    monkeypatch.setattr(dispatch_deps, "create_runtime_adapters", forbidden)
    if unsafe == "tasks":
        config["tasks"] = ["T"]
    elif unsafe == "app_id":
        config["app_id"] = True
    elif unsafe == "missing_slug":
        del config["app_slug"]
    elif unsafe == "invalid_slug":
        config["app_slug"] = "bad slug"
    elif unsafe == "missing_bot_id":
        del config["bot_id"]
    elif unsafe == "invalid_bot_id":
        config["bot_id"] = True
    elif unsafe == "pem":
        config["pem"] = "relative.pem"
    elif unsafe == "same_key":
        config["controller_github_app"]["pem"] = config["pem"]
    elif unsafe == "same_app":
        config["controller_github_app"]["app_id"] = config["app_id"]
    elif unsafe == "same_installation":
        config["controller_github_app"]["installation_id"] = config["installation_id"]
    elif unsafe == "timeout":
        config["timeout_seconds"] = 1
    elif unsafe == "write_paths":
        config["tasks"]["T"]["write_paths"] = [".secret"]
    elif unsafe == "worktree":
        config["tasks"]["T"]["worktree"] = "relative"
    elif unsafe == "image":
        config["agent_runtime_image_id"] = "unsafe image"
    elif unsafe == "runtime":
        config["runtime"] = "unregistered"
    elif unsafe == "model":
        config["model"] = "unapproved"
    elif unsafe == "provider":
        config["provider"] = "unapproved"
    elif unsafe == "effort":
        config["effort"] = "unapproved"
    with pytest.raises(InvalidApplicationRequestError):
        run_dispatch(
            config,
            AppConfig(
                pg_runtime_dsn=DSN,
                sandbox_state_dir=Path(config["scratch"]).with_name("fences"),
            ),
        )


def test_invalid_explicit_sandbox_path_fails_before_resources(config, monkeypatch):
    monkeypatch.setattr(dispatch_deps.PostgresFactory, "open", forbidden)
    monkeypatch.setattr(worker_deps, "SandboxManager", forbidden)
    app = AppConfig(pg_runtime_dsn=DSN, sandbox_state_dir=Path("relative"))
    with pytest.raises(ValueError, match="safe, durable local directory"):
        run_dispatch(config, app)


def test_pg_validation_never_inspects_sqlite_database(config):
    config["database"] = object()
    dispatch_deps.validate_dispatch_worker_config(
        worker_settings(config),
        RuntimeRegistry((CodexCLIPlugin("sha256:" + "2" * 64),)),
    )


def test_entrypoint_rejects_uncomposed_handoff_provider_before_leadership(
    config, monkeypatch, offline_factory
):
    acquire = Mock()
    claim = Mock()
    monkeypatch.setattr(dispatch_deps.PostgresLeadershipLock, "try_acquire", acquire)
    monkeypatch.setattr(dispatch_deps.PostgresDispatchLedger, "claim", claim)
    monkeypatch.setattr(PostgresFactory, "open", lambda _: offline_factory)

    def invalid_handoff(provider, factory):
        object.__setattr__(provider, "factory", object())

    monkeypatch.setattr(
        dispatch_deps.PostgresHandoffProvider, "__init__", invalid_handoff
    )

    with pytest.raises(TypeError, match="composed PostgreSQL handoff provider"):
        run_dispatch(
            config,
            AppConfig(
                pg_runtime_dsn=DSN,
                sandbox_state_dir=Path(config["scratch"]).with_name("fences"),
            ),
        )

    acquire.assert_not_called()
    claim.assert_not_called()
    assert offline_factory._closed


@pytest.mark.parametrize(
    "outcome",
    [
        "success",
        "empty",
        "contended",
        "wrong_head",
        "wrong_task",
        "wrong_assignment_task",
        "leadership_lost_after_assignment",
        "worker_error",
        "cleanup_error",
    ],
)
def test_single_factory_lazy_worker_and_terminal_order(
    config, monkeypatch, outcome, offline_factory
):
    factory = offline_factory
    deps = compose_postgres_controller(
        factory, identity=DispatchIdentity(1, 2, "fixture-app", 123)
    )
    events = []
    held = True
    claim = DispatchClaim(
        dispatch_id="a" * 32,
        task_id="T",
        input_sha=INPUT,
        round_number=0,
        deadline=9999999999.0,
        identity=DispatchIdentity(1, 2, "fixture-app", 123),
    )
    context = {
        "task_id": "T",
        "status": "READY",
        "base_sha": INPUT,
        "current_head_sha": None,
        "completed_review_rounds": 0,
    }
    if outcome == "wrong_head":
        context["base_sha"] = HEAD
    if outcome == "wrong_task":
        claim = replace(claim, task_id="OTHER")
        context["task_id"] = "OTHER"
    if outcome == "wrong_assignment_task":
        context["task_id"] = "OTHER"
    monkeypatch.setattr(deps.leadership, "try_acquire", lambda: outcome != "contended")
    monkeypatch.setattr(deps.leadership, "is_held", lambda: held)

    def release():
        nonlocal held
        events.append("release")
        held = False

    monkeypatch.setattr(deps.leadership, "release", release)
    claim_mock = Mock(return_value=None if outcome == "empty" else claim)
    monkeypatch.setattr(deps.dispatch, "claim", claim_mock)
    monkeypatch.setattr(deps.dispatch, "needs_base_sha", lambda *a, **k: False)
    monkeypatch.setattr(deps.dispatch, "finish", lambda *args: events.append("finish"))
    monkeypatch.setattr(deps.dispatch, "block", lambda *args: events.append("block"))

    def get_assignment(_service, task_id):
        nonlocal held
        assert held and task_id == claim.task_id
        if outcome == "leadership_lost_after_assignment":
            held = False
        return assignment_for(context)

    monkeypatch.setattr(
        dispatch_deps.GetCoderAssignmentUseCase, "get_coder_assignment", get_assignment
    )
    opened = Mock(return_value=factory)
    monkeypatch.setattr(PostgresFactory, "open", opened)
    _inject_dependencies(monkeypatch, deps)
    monkeypatch.setattr(docker_runtime, "_require_engine", forbidden)
    preflight = Mock(wraps=dispatch_deps.validate_dispatch_worker_config)
    monkeypatch.setattr(dispatch_deps, "validate_dispatch_worker_config", preflight)

    app = AppConfig(
        pg_runtime_dsn=DSN,
        sandbox_state_dir=Path(config["scratch"]).with_name("fences"),
    )
    monkeypatch.setattr(AppConfig, "from_env", forbidden)
    monkeypatch.setenv("WFC_SANDBOX_STATE_DIR", "relative-ambient")

    def compose(
        cfg,
        dispatch,
        leadership,
        leadership_guard,
        *,
        app_config,
        allowed_agents_provider=None,
    ):
        assert app_config is app
        assert dispatch is deps.dispatch and leadership is deps.leadership
        assert cfg == worker_settings(config)
        leadership_guard()
        events.append("compose_worker")

        def clear(dispatch_id):
            leadership_guard()
            assert dispatch_id == claim.dispatch_id and events[-1] == "finish"
            events.append("clear")
            if outcome == "cleanup_error":
                raise RuntimeError("pin retained")

        engine = Mock(release_engine=clear, require_leadership=leadership_guard)
        engine.bind_engine.return_value = nullcontext()
        return RuntimeAdapters(engine, Mock())

    def execute_phases(service, adapters, actual_claim, payload, request, plan, pin):
        assert actual_claim is claim and payload["task_id"] == context["task_id"]
        assert payload["base_sha"] == context["base_sha"]
        assert service._registry is preflight.call_args.args[1]
        assert service._handoff_provider is deps.handoff_provider
        assert service._dispatch is deps.dispatch
        assert service._ci is deps.ci_tracking and service._require_ci_tracking is True
        adapters.engine.require_leadership()
        events.append("worker")
        if outcome == "worker_error":
            raise RuntimeError("fake Worker uncertain")
        return HEAD

    monkeypatch.setattr(AgentExecutionService, "_execute_phases", execute_phases)
    worker = Mock(side_effect=compose)
    monkeypatch.setattr(dispatch_deps, "create_runtime_adapters", worker)
    monkeypatch.setattr(PostgresFactory, "__init__", forbidden)
    if outcome == "leadership_lost_after_assignment":
        with pytest.raises(PermissionError, match="reconcile in-flight work"):
            run_dispatch(config, app)
    elif outcome in {
        "wrong_head",
        "wrong_task",
        "wrong_assignment_task",
        "worker_error",
        "cleanup_error",
    }:
        with pytest.raises((BusinessRuleError, RuntimeError)):
            run_dispatch(config, app)
    else:
        assert run_dispatch(config, app) == (outcome == "success")
    opened.assert_called_once_with(app)
    assert factory._closed
    factory._engine.dispose.assert_called_once()
    assert events[-1] == "release"
    if outcome == "success":
        assert events == ["compose_worker", "worker", "finish", "clear", "release"]
    if outcome in {
        "empty",
        "contended",
        "wrong_head",
        "wrong_task",
        "wrong_assignment_task",
        "leadership_lost_after_assignment",
    }:
        worker.assert_not_called()
    if outcome in {"wrong_head", "wrong_task", "wrong_assignment_task"}:
        assert events == ["block", "release"]
    if outcome == "leadership_lost_after_assignment":
        assert events == ["release"]
    if outcome == "worker_error":
        assert events == ["compose_worker", "worker", "block", "release"]
    if outcome == "cleanup_error":
        assert events == ["compose_worker", "worker", "finish", "clear", "release"]
    if outcome != "contended":
        claim_mock.assert_called_once_with({"T"}, 1800, track_pre_launch=True)


@pytest.mark.parametrize(
    "dev_identity", [(1, 2, "fixture-app", 123), (11, 12, "second-app", 456)]
)
@pytest.mark.parametrize(
    ("fault", "error", "expected_stages"),
    [
        (None, None, ["prepare", "code", "test", "publish"]),
        ("mutated_test", "test phase mutated source", ["prepare", "code", "test"]),
        (
            "outside_allowlist",
            "outside the allowlist",
            ["prepare", "code", "test", "publish"],
        ),
        (
            "invalid_result_head",
            "40-character commit SHA",
            ["prepare", "code", "test", "publish"],
        ),
        (
            "publish_cleanup",
            "cleanup unconfirmed",
            ["prepare", "code", "test", "publish"],
        ),
    ],
)
def test_pg_once_runs_native_dev_stages(
    config,
    tmp_path,
    monkeypatch,
    fault,
    error,
    expected_stages,
    offline_factory,
    dev_identity,
):
    app_id, installation_id, app_slug, bot_id = dev_identity
    config.update(
        app_id=app_id, installation_id=installation_id, app_slug=app_slug, bot_id=bot_id
    )
    task_id = "T" if app_id == 1 else "U"
    config["tasks"][task_id] = config["tasks"].pop("T")
    # Only local Git runs. PostgreSQL I/O, Docker transport, Codex and GitHub
    # are synthetic while the Controller, Worker and phase coordinator run intact.
    for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(name, "2026-01-01T00:00:00+00:00")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "unused-git-config"))
    git = worker_repository.git
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    branch = "codex/fixture"
    git(upstream, "init", "-b", branch)
    (upstream / "src").mkdir()
    (upstream / "src" / "value.txt").write_bytes(b"before\n")
    (upstream / "tests").mkdir()
    (upstream / "tests/test_fixture.py").write_text("def test_fixture(): pass\n")
    (upstream / "docs" / "roles").mkdir(parents=True)
    (upstream / "docs" / "roles" / "worker-dev.md").write_text(
        "fixture role\n", encoding="utf-8"
    )
    (upstream / "docs" / "conventions").mkdir(parents=True)
    (upstream / "docs" / "conventions" / "engineering-standards.md").write_text(
        "fixture phase\n", encoding="utf-8"
    )
    (upstream / "docs" / "tasks").mkdir(parents=True)
    (upstream / "docs" / "tasks" / "TASK-001.md").write_text(
        "fixture phase\n", encoding="utf-8"
    )
    git(upstream, "add", "src", "tests", "docs")
    git(
        upstream,
        "-c",
        "user.name=fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "fixture base",
    )
    base_sha = git(upstream, "rev-parse", "HEAD").decode().strip()
    handoff_path = "src/handoff.md"
    config["tasks"][task_id]["handoff_path"] = handoff_path
    dispatch_id = "a" * 32
    engine_pin = tmp_path / "fences" / f"{dispatch_id}.engine"
    stage = (
        Path(config["tasks"][task_id]["worktree"])
        / ".runtime"
        / "dispatch"
        / dispatch_id
    )
    claim = DispatchClaim(
        dispatch_id=dispatch_id,
        task_id=task_id,
        input_sha=base_sha,
        round_number=0,
        deadline=docker_runtime.time.time() + 120,
        identity=DispatchIdentity(*dev_identity),
    )
    context_paths = (handoff_path, "src/value.txt", "tests/test_fixture.py")
    snapshot = GetReviewContextOutput(
        task=ReviewTask(
            task_id=task_id,
            repository=REPOSITORY,
            branch=branch,
            base_sha=base_sha,
            current_head_sha=None,
            requested_effort="medium",
            require_verified_effort=0,
            max_review_rounds=2,
            completed_review_rounds=0,
            status=WorkflowStatus.READY,
            created_at=1.0,
            updated_at=1.0,
            context_paths=context_paths,
            spec_json=json.dumps({"context_paths": context_paths}),
        ),
        review_round=1,
        rounds_remaining=2,
        previous_reviewed_sha=None,
        previous_verdict=None,
        previous_reviews=(),
        events=(),
    )
    reader = Mock()
    reader.execute.return_value = snapshot
    projection = GetCoderAssignmentUseCase(reader).get_coder_assignment(task_id)
    assignment = coder_assignment_response(projection["details"])
    assert worker_assignment_payload(projection["details"]) == assignment

    factory = offline_factory
    deps = compose_postgres_controller(
        factory, identity=DispatchIdentity(*dev_identity)
    )
    monkeypatch.setattr(PostgresFactory, "open", Mock(return_value=factory))
    _inject_dependencies(monkeypatch, deps)
    claim_task = Mock(return_value=claim)
    events = Mock()
    held = True

    def release():
        nonlocal held
        assert engine_pin.exists() == bool(error)
        held = False
        events.release()

    def finish(finished_id, sha):
        assert engine_pin.is_file() and held
        session.commit.assert_called_once_with()
        transaction.commit.assert_called_once_with()
        events.finish(finished_id, sha)

    monkeypatch.setattr(deps.leadership, "try_acquire", lambda: held)
    monkeypatch.setattr(deps.leadership, "is_held", lambda: held)
    monkeypatch.setattr(deps.leadership, "release", release)
    monkeypatch.setattr(deps.dispatch, "claim", claim_task)
    monkeypatch.setattr(deps.dispatch, "needs_base_sha", lambda *a, **k: False)
    monkeypatch.setattr(deps.dispatch, "retire_pre_launch", events.retire)
    monkeypatch.setattr(deps.dispatch, "record_runtime_evidence", events.evidence)
    monkeypatch.setattr(deps.dispatch, "finish", finish)
    monkeypatch.setattr(deps.dispatch, "block", events.block)
    get_assignment = Mock(return_value=projection)
    monkeypatch.setattr(
        dispatch_deps.GetCoderAssignmentUseCase, "get_coder_assignment", get_assignment
    )
    monkeypatch.setattr(
        RegisterTaskHandoffUseCase,
        "execute",
        lambda _, request: events.handoff(request),
    )

    connection = Mock(spec=Connection)
    connection.in_transaction.return_value = False
    transaction_scope = connection.begin.return_value = MagicMock()
    transaction = transaction_scope.__enter__.return_value
    session = Mock(spec=Session)
    session.get_bind.return_value = connection
    session.join_transaction_mode = "rollback_only"
    session.in_transaction.return_value = False
    session.add.side_effect = events.track

    def get_row(model, row_task_id, *, with_for_update):
        assert row_task_id == task_id and with_for_update
        if model is Task:
            return SimpleNamespace(
                repository=REPOSITORY,
                current_head_sha=events.handoff.call_args.args[0].new_head_sha,
                status="READY_IN_REVIEW",
            )
        assert model is CITask
        return None

    session.get.side_effect = get_row
    handoff_scope_open = False
    session_uses = []

    @contextmanager
    def session_scope():
        nonlocal handoff_scope_open
        if not session_uses:
            assert stage_calls == ["prepare", "code", "test", "publish"]
            session_uses.append("handoff")
            with Session() as handoff_session:
                handoff_scope_open = True
                try:
                    yield handoff_session
                finally:
                    handoff_scope_open = False
        else:
            assert not handoff_scope_open
            session_uses.append("ci")
            yield session

    monkeypatch.setattr(factory, "get_scoped_session", session_scope)
    for module in (docker_runtime, sandbox):
        monkeypatch.setattr(module, "_selected_host", lambda: "unix:///fixture.sock")
        monkeypatch.setattr(module, "_require_engine", lambda: "fixture-daemon")
    monkeypatch.setattr(trusted_worker, "ROOT", stage)
    monkeypatch.setattr(trusted_composition, "GitHubApp", forbidden)
    verifier = Mock()
    monkeypatch.setattr(trusted_composition, "AppVerifier", Mock(return_value=verifier))
    monkeypatch.setattr(
        trusted_composition, "GitHubBranchEnsurer", Mock(return_value=Mock())
    )
    github = Mock(spec=["api", "identity", "bot_login", "bot_id"])
    github.bot_login = app_slug + "[bot]"
    github.bot_id = bot_id
    github.identity.return_value = ("fixture", "fixture@example.invalid")
    pr_url = f"https://github.com/{REPOSITORY}/pull/7"

    def github_api(method, endpoint, payload=None):
        prefix = f"/repos/{REPOSITORY}/pulls"
        if method == "GET":
            if (
                endpoint.startswith(f"/repos/{REPOSITORY}/branches/")
                and payload is None
            ):
                return {"commit": {"sha": base_sha}}
            assert endpoint.startswith(prefix + "?") and payload is None
            return []
        assert method == "POST" and endpoint == prefix
        assert (
            payload["title"],
            payload["base"],
            payload["head"],
            payload["draft"],
        ) == (task_id, "main", branch, True)
        assert pushed_sha in payload["body"]
        events.draft()
        return {
            "draft": True,
            "number": 7,
            "user": {"login": github.bot_login, "id": bot_id},
            "html_url": pr_url,
        }

    github.api.side_effect = github_api
    pushed_sha = None

    def offline_git_auth(app, repo, operation, *args):
        nonlocal pushed_sha
        assert app is github and repo == stage / "repo" and held
        if operation == "fetch":
            assert args == ("--no-tags", "origin", f"refs/heads/{branch}")
            return git(repo, "fetch", "--no-tags", str(upstream), args[-1])
        assert operation == "push" and args == ("origin", f"HEAD:refs/heads/{branch}")
        assert git(repo, "show", "HEAD:src/value.txt") == b"after\n"
        pushed_sha = git(repo, "rev-parse", "HEAD").decode().strip()
        events.push()
        return b""

    monkeypatch.setattr(worker_repository, "git_auth", offline_git_auth)
    monkeypatch.setattr(trusted_worker, "worker_scope", lambda _: nullcontext(github))
    stage_calls = []
    tested_digest = None
    volume = config["codex_auth_volume"]

    def fake_docker_command(args):
        assert held and engine_pin.is_file()
        if args[:3] == ["docker", "container", "inspect"]:
            mode = stage_calls[-1]
            return config[
                "trusted_git_image_id"
                if mode in {"prepare", "publish"}
                else "agent_runtime_image_id"
            ].encode()
        if args[:3] == ["docker", "volume", "inspect"]:
            assert args == ["docker", "volume", "inspect", volume]
            return json.dumps(
                [
                    {
                        "Name": volume,
                        "Driver": "local",
                        "Options": None,
                        "Labels": {"org.agent-workflow.credential": "codex"},
                    }
                ]
            ).encode()
        else:
            assert args[:-1] == ["docker", "container", "ls", "-aq", "--filter"]
            assert args[-1].startswith(f"name=^/my-wfc-{dispatch_id}-")
            if fault == "publish_cleanup" and stage_calls[-1] == "publish":
                raise BusinessRuleError("cleanup unconfirmed")
        return b""

    def run_stage(args, prompt, remaining):
        nonlocal tested_digest
        mode = args[-1]
        stage_calls.append(mode)
        assert held and remaining > 0
        assert (
            args[-2]
            == config[
                "trusted_git_image_id"
                if mode in {"prepare", "publish"}
                else "agent_runtime_image_id"
            ]
        )
        mounts = [args[i + 1] for i, arg in enumerate(args) if arg == "--mount"]
        source = stage / "source"
        if mode == "prepare":
            assert mounts == [
                f"type=bind,src={stage},dst=/workspace",
                f"type=bind,src={config['pem']},dst=/run/.secret/coder-app.pem,readonly",
                f"type=bind,src={stage.parent.parent / 'git-cache'},dst=/run/wfc-git-cache",
            ]
        elif mode == "publish":
            assert mounts == [
                f"type=bind,src={stage},dst=/workspace",
                f"type=bind,src={config['pem']},dst=/run/.secret/coder-app.pem,readonly",
            ]
        if mode in {"prepare", "publish"}:
            envelope = json.loads(prompt)
            assert envelope["context"] == assignment
            assert envelope["app_slug"] == app_slug
            assert envelope["bot_id"] == bot_id
            assert "pem" not in envelope
            assert envelope["input_sha"] == base_sha
            assert envelope["write_paths"] == ["src"]
            assert envelope["handoff_path"] == handoff_path
            if mode == "publish":
                assert source_digest(source) == tested_digest
            with monkeypatch.context() as worker_cli:
                worker_cli.setattr(sys, "argv", ["trusted_git", mode])
                worker_cli.setattr(sys, "stdin", StringIO(prompt))
                trusted_worker.main()
            if mode == "publish":
                if fault == "invalid_result_head":
                    receipt = stage / "result.json"
                    receipt.write_text(
                        json.dumps(
                            json.loads(receipt.read_text()) | {"head_sha": "invalid"}
                        )
                    )
        elif mode == "code":
            assert mounts == [
                f"type=bind,src={source},dst=/workspace",
                f"type=volume,src={volume},dst=/home/coder/.codex",
            ]
            assert f"WFC_PLUGIN_MODEL={config['model']}" in args
            from agent_workflow.contracts.agent_runtime import (
                ExecuteAgentResponse,
                decode_request,
                encode_response,
            )

            wire = decode_request(prompt)
            if not error:
                assert "[Role Instructions]\nfixture role" in wire.prompt
                assert "[Phase Instructions]\nfixture phase" in wire.prompt
            assert json.loads(wire.prompt.splitlines()[-1]) == assignment
            assert wire.input_sha == base_sha
            assert wire.spec.model == config["model"]
            assert not any(
                path.name in {".git", ".secret", ".codex"} for path in source.rglob("*")
            )
            github.api.assert_not_called()
            (source / "src" / "value.txt").write_bytes(b"after\n")
            if fault == "outside_allowlist":
                (source / "outside.txt").write_bytes(b"unexpected\n")
            return encode_response(
                ExecuteAgentResponse(
                    wire.version,
                    wire.dispatch_id,
                    wire.input_sha,
                    wire.spec,
                    "0.161.0",
                    0,
                )
            ).encode()
        else:
            assert mode == "test" and "--network=none" in args
            assert mounts == [f"type=bind,src={source},dst=/workspace"]
            assert (source / "src" / "value.txt").read_bytes() == b"after\n"
            tested_digest = source_digest(source)
            if fault == "mutated_test":
                (source / "src" / "value.txt").write_bytes(b"mutated\n")
        return b""

    monkeypatch.setattr(sandbox, "_local_image", lambda image, **_: image)
    monkeypatch.setattr(sandbox, "docker_command", fake_docker_command)
    monkeypatch.setattr(sandbox, "run_container", run_stage)
    app_config = AppConfig(pg_runtime_dsn=DSN, sandbox_state_dir=tmp_path / "fences")
    if error:
        expected_error = (
            RuntimeAdmissionError
            if fault == "outside_allowlist"
            else RuntimeContractError
            if fault in {"mutated_test", "invalid_result_head"}
            else BusinessRuleError
        )
        with pytest.raises(expected_error, match=error):
            run_dispatch(config, app_config)
        assert [call[0] for call in events.mock_calls] == [
            "retire",
            *(
                ["push", "draft"]
                if fault in {"invalid_result_head", "publish_cleanup"}
                else []
            ),
            "block",
            "release",
        ]
        if fault == "mutated_test":
            events.block.assert_called_once_with(
                dispatch_id, ANY, pre_publish=True, error_code=ANY
            )
        else:
            events.block.assert_called_once_with(dispatch_id, ANY, error_code=ANY)
        connection.begin.assert_not_called()
        session.commit.assert_not_called()
        transaction.commit.assert_not_called()
    else:
        config_file = tmp_path / "controller.yaml"
        config_file.write_text(yaml_document(config))
        monkeypatch.delenv("WFC_SANDBOX_STATE_DIR", raising=False)
        monkeypatch.delenv("WFC_CI_GATE_REQUIRED", raising=False)
        monkeypatch.setenv(
            "WFC_CONTROLLER_KEY_FILE", config["controller_github_app"]["pem"]
        )
        monkeypatch.setenv("WFC_CODER_KEY_FILE", config["pem"])
        monkeypatch.setenv("PG_RUNTIME_DSN", DSN)
        monkeypatch.setattr(sys, "argv", ["controller", str(config_file), "--once"])
        runpy.run_module(PG_CONTROLLER, run_name="__main__")
        assert [call[0] for call in events.mock_calls] == [
            "retire",
            "push",
            "draft",
            "evidence",
            "handoff",
            "track",
            "finish",
            "release",
        ]
        assert pushed_sha and pushed_sha != base_sha
        assert [call.args for call in verifier.call_args_list] == [
            (REPOSITORY, branch, base_sha, base_sha),
            (REPOSITORY, branch, base_sha, base_sha),
            (REPOSITORY, branch, base_sha, pushed_sha),
        ]
        assert events.evidence.call_args.args[:4] == (
            dispatch_id,
            task_id,
            base_sha,
            "codex",
        )
        assert events.evidence.call_args.args[-4:] == (
            config["agent_runtime_image_id"],
            "UNVERIFIED",
            tested_digest,
            pushed_sha,
        )
        request = events.handoff.call_args.args[0]
        assert (
            request.task_id,
            request.repository,
            request.branch,
            request.base_sha,
            request.new_head_sha,
            request.handoff_file_path,
        ) == (
            task_id,
            REPOSITORY,
            branch,
            base_sha,
            pushed_sha,
            handoff_path,
        )
        binding = events.track.call_args.args[0]
        assert (
            binding.task_id,
            binding.pr_number,
            binding.head_sha,
            binding.verdict,
        ) == (task_id, 7, pushed_sha, "BLOCKED")
        events.finish.assert_called_once_with(dispatch_id, pushed_sha)
        connection.begin.assert_called_once_with()
        session.commit.assert_called_once_with()
        transaction.commit.assert_called_once_with()
        transaction.rollback.assert_not_called()
        session.close.assert_called_once_with()

    assert stage_calls == expected_stages
    assert factory._closed
    claim_task.assert_called_once_with({task_id}, 1800, track_pre_launch=True)
    get_assignment.assert_called_once_with(task_id)


def test_controller_preflight_does_not_construct_publication_client_or_authenticate(
    config, monkeypatch
):
    from agent_workflow.infrastructure.github.app_token import ControllerAppToken
    from agent_workflow.infrastructure.github.client import GitHubClient
    from agent_workflow.infrastructure.runtime import worker_config
    from agent_workflow.workers.trusted_git.infrastructure import app_auth

    monkeypatch.setattr(app_auth, "GitHubApp", forbidden)
    monkeypatch.setattr(app_auth, "request_json", forbidden)
    monkeypatch.setattr(app_auth, "sign_rs256", forbidden)
    monkeypatch.setattr(ControllerAppToken, "__call__", forbidden)
    monkeypatch.setattr(GitHubClient, "request_json", forbidden)
    read_bytes = Path.read_bytes

    def read_nonsecret(path):
        assert path.suffix != ".pem", "preflight must not read credential contents"
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_nonsecret)
    validate = Mock(wraps=worker_config.validate_worker_app_credentials)
    monkeypatch.setattr(worker_config, "validate_worker_app_credentials", validate)
    worker_config.validate_dispatch_worker_config(
        worker_settings(config),
        RuntimeRegistry((CodexCLIPlugin("sha256:" + "2" * 64),)),
    )
    validate.assert_called_once_with(1, 2, Path(config["pem"]), "fixture-app", 123)


@pytest.mark.parametrize(
    "field,value",
    [
        ("app_id", True),
        ("app_id", 0),
        ("app_id", "1"),
        ("installation_id", False),
        ("installation_id", -1),
        ("bot_id", True),
        ("bot_id", 0),
        ("app_slug", None),
        ("app_slug", ""),
        ("app_slug", " "),
        ("app_slug", "Bad-Slug"),
        ("app_slug", "a" * 101),
    ],
)
def test_controller_preserves_worker_identity_error_mapping_before_resources(
    config, monkeypatch, field, value
):
    monkeypatch.setattr(dispatch_deps.PostgresFactory, "open", forbidden)
    config[field] = value
    with pytest.raises(InvalidApplicationRequestError) as error:
        run_dispatch(
            config,
            AppConfig(
                pg_runtime_dsn=DSN,
                sandbox_state_dir=Path(config["scratch"]).with_name("fences"),
            ),
        )
    assert str(error.value) == "invalid PostgreSQL dispatch Worker configuration"
    assert error.value.__suppress_context__


@pytest.mark.parametrize("owner", ["worker", "controller"])
@pytest.mark.parametrize(
    "location",
    [
        "scratch",
        "worktree",
        "missing",
        "same-resolved-key",
        "forbidden-root",
        "upper-suffix",
    ],
)
def test_controller_preserves_credential_path_separation_and_error_mapping(
    config, tmp_path, owner, location
):
    if location == "same-resolved-key":
        path = tmp_path / ".secret" / "alias.pem"
        path.symlink_to(
            config["controller_github_app"]["pem"]
            if owner == "worker"
            else config["pem"]
        )
    else:
        root = (
            Path(config["scratch"])
            if location == "scratch"
            else Path(config["tasks"]["T"]["worktree"])
            if location == "worktree"
            else tmp_path / "Agent_Workflow-private"
            if location == "forbidden-root"
            else tmp_path
        )
        path = (
            root
            / ".secret"
            / ("other.PEM" if location == "upper-suffix" else "other.pem")
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        if location != "missing":
            path.write_text("synthetic unused key")
    if owner == "worker":
        config["pem"] = str(path)
    else:
        config["controller_github_app"]["pem"] = str(path)
    # Controller paths intentionally retain their own rules: uppercase PEM and
    # independent folders accepted by ControllerAppToken must not become Worker rules.
    controller_only_allowed = owner == "controller" and location in {
        "upper-suffix",
        "forbidden-root",
    }
    if controller_only_allowed:
        dispatch_deps.validate_dispatch_worker_config(
            worker_settings(config),
            RuntimeRegistry((CodexCLIPlugin("sha256:" + "2" * 64),)),
        )
    else:
        with pytest.raises(InvalidApplicationRequestError) as error:
            dispatch_deps.validate_dispatch_worker_config(
                worker_settings(config),
                RuntimeRegistry((CodexCLIPlugin("sha256:" + "2" * 64),)),
            )
        assert str(error.value) == "invalid PostgreSQL dispatch Worker configuration"
        assert error.value.__suppress_context__
