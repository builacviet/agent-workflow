from __future__ import annotations

import asyncio
import base64
import json
import threading
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from starlette.testclient import TestClient

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.notifications import NotificationResult
from agent_workflow.application.runtime.dynamic_config_dtos import (
    DynamicConfigSnapshot,
    UpsertAgentConfigInput,
    UpsertRuntimeModelInput,
)
from agent_workflow.application.task.backlog_dtos import (
    UNSET,
    CreateTaskInput,
    ReopenBlockedTaskInput,
    ResumeTaskInput,
    TaskSummary,
    UpdateTaskInput,
)
from agent_workflow.composition.web_api_deps import (
    CISummary,
    DispatchBannerDetail,
    LogEntry,
    TaskDetail,
    TaskEventItem,
    TaskLogReader,
    TelegramSettingsStore,
)
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RoutingMatrixConfig,
    RuntimeModelConfig,
    validate_runtime_model_config,
)
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.interfaces.web_api.app import create_web_api_app
from agent_workflow.interfaces.web_api.sse import format_log_line, stream_task_logs
from agent_workflow.observability.redaction import sanitize_log_text


def _basic_auth_header(user: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


class _FakeWebApiBackend:
    def __init__(self, tmp_path: Path, env: dict[str, str]) -> None:
        self.tasks: dict[str, TaskSummary] = {
            "TASK-1": TaskSummary(
                task_id="TASK-1",
                title="First task",
                status=WorkflowStatus.DRAFT,
                repository="builacviet/agent-workflow",
                branch="codex/task-1",
                base_sha="a" * 40,
                requested_effort="medium",
                risk_level="low",
                priority=100,
                parent_task_id=None,
                depends_on=(),
                dependencies_met=True,
                allowed_write_paths=("src/agent_workflow/interfaces/web_api",),
                created_at=1000.0,
                updated_at=1000.0,
            ),
            "TASK-2": TaskSummary(
                task_id="TASK-2",
                title="Other repo task",
                status=WorkflowStatus.READY,
                repository="other/repo",
                branch="codex/task-2",
                base_sha="b" * 40,
                requested_effort="high",
                risk_level="medium",
                priority=50,
                parent_task_id=None,
                depends_on=(),
                dependencies_met=True,
                allowed_write_paths=(),
                created_at=1001.0,
                updated_at=1001.0,
            ),
        }
        self.agents: dict[str, AgentConfig] = {
            "codex": AgentConfig(
                agent_id="codex",
                runtime="codex",
                provider="openai",
                default_model="gpt-5.4",
                default_effort="medium",
                allowed_models=("gpt-5.4",),
                enabled=True,
                updated_at=1000.0,
            )
        }
        self.routing_matrix: dict[
            tuple[str, str, str, str, str], RoutingMatrixConfig
        ] = {
            (
                "dev",
                "code",
                "backend-py",
                "standard",
                "gemini-4-hydrogen",
            ): RoutingMatrixConfig(
                role="dev",
                phase="code",
                worker_profile="backend-py",
                task_tier="standard",
                preferred_model="gemini-4-hydrogen",
                preferred_effort="medium",
                priority=10,
                quota_bucket="gemini",
                updated_at=1000.0,
            )
        }
        self.telegram_store = TelegramSettingsStore(
            tmp_path / "telegram-settings.json",
            environ=env,
        )
        self.runtime_models: dict[tuple[str, str], RuntimeModelConfig] = {}
        self.test_send_calls = 0
        self.events: list[TaskEventItem] = [
            TaskEventItem(
                event_id=10,
                task_id="TASK-1",
                previous_status="READY",
                next_status="APPROVED",
                action="REVIEW_APPROVED",
                sha="a" * 40,
                timestamp=1234.0,
            ),
            TaskEventItem(
                event_id=11,
                task_id="TASK-2",
                previous_status="READY",
                next_status="READY",
                action="DISPATCH_BLOCKED",
                sha="b" * 40,
                timestamp=1235.0,
            ),
        ]
        self.logs: list[LogEntry] = [
            LogEntry(
                ts="2026-12-23T04:00:00Z",
                level="INFO",
                phase="code",
                event="dispatch_started",
                message="token=ghp_supersecret123456 started",
            )
        ]

    def list_tasks(
        self,
        *,
        status: str | None = None,
        repository: str | None = None,
    ) -> tuple[TaskSummary, ...]:
        if status is not None:
            try:
                parsed_status = WorkflowStatus(status)
            except ValueError:
                raise InvalidApplicationRequestError(
                    f"unsupported workflow status: {status}"
                ) from None
        else:
            parsed_status = None
        items = list(self.tasks.values())
        if parsed_status is not None:
            items = [item for item in items if item.status == parsed_status]
        if repository:
            items = [item for item in items if item.repository == repository]
        return tuple(items)

    def get_task_detail(self, task_id: str) -> TaskDetail | None:
        summary = self.tasks.get(task_id)
        if summary is None:
            return None
        return TaskDetail(
            task_id=summary.task_id,
            title=summary.title,
            description="Task description",
            acceptance_criteria=("AC-01",),
            definition_of_done="Done",
            repository=summary.repository,
            branch=summary.branch,
            base_sha=summary.base_sha,
            current_head_sha=None,
            requested_effort=summary.requested_effort,
            risk_level=summary.risk_level,
            require_verified_effort=True,
            max_review_rounds=2,
            completed_review_rounds=0,
            status=summary.status.value,
            priority=summary.priority,
            parent_task_id=summary.parent_task_id,
            depends_on=summary.depends_on,
            context_paths=("src/agent_workflow/app_config.py",),
            allowed_write_paths=summary.allowed_write_paths,
            phase_assignments={},
            created_at=summary.created_at,
            updated_at=summary.updated_at,
            synthetic=False,
            latest_dispatch=DispatchBannerDetail(
                dispatch_id="disp-1",
                role="dev",
                phase="code",
                status="BLOCKED",
                round_number=1,
                input_sha="a" * 40,
                result_sha=None,
                deadline=2000.0,
                detail=sanitize_log_text(
                    "failed with postgresql+psycopg://user:secretpass@db:5432/wfc"
                ),
            ),
            ci_summary=CISummary(
                pr_number=42,
                head_sha="a" * 40,
                verdict="PASSED",
                repair_heads=0,
                pr_checked_at=1500.0,
                latest_observation_reason="All checks passed",
                latest_observation_at="2026-12-23T04:00:00Z",
            ),
        )

    def create_task(self, request: CreateTaskInput) -> TaskSummary:
        if request.task_id in self.tasks:
            raise BusinessRuleError("task already exists")
        summary = TaskSummary(
            task_id=request.task_id,
            title=request.title,
            status=(
                WorkflowStatus.READY if request.authorize else WorkflowStatus.DRAFT
            ),
            repository=request.repository,
            branch=request.branch,
            base_sha=request.base_sha,
            requested_effort=request.requested_effort,
            risk_level=request.risk_level,
            priority=request.priority,
            parent_task_id=request.parent_task_id,
            depends_on=request.depends_on,
            dependencies_met=True,
            allowed_write_paths=request.allowed_write_paths or (),
            created_at=1002.0,
            updated_at=1002.0,
        )
        self.tasks[request.task_id] = summary
        return summary

    def update_task(self, request: UpdateTaskInput) -> TaskSummary:
        existing = self.tasks.get(request.task_id)
        if existing is None:
            raise BusinessRuleError("unknown task")
        if existing.status != WorkflowStatus.DRAFT:
            raise BusinessRuleError("only DRAFT tasks can be updated")
        updated = TaskSummary(
            task_id=existing.task_id,
            title=existing.title if request.title is UNSET else str(request.title),
            status=(
                WorkflowStatus.READY if request.authorize else WorkflowStatus.DRAFT
            ),
            repository=existing.repository,
            branch=(
                existing.branch
                if request.branch is UNSET
                else (None if request.branch is None else str(request.branch))
            ),
            base_sha=(
                existing.base_sha
                if request.base_sha is UNSET
                else (None if request.base_sha is None else str(request.base_sha))
            ),
            requested_effort=existing.requested_effort,
            risk_level=existing.risk_level,
            priority=existing.priority,
            parent_task_id=existing.parent_task_id,
            depends_on=existing.depends_on,
            dependencies_met=existing.dependencies_met,
            allowed_write_paths=existing.allowed_write_paths,
            created_at=existing.created_at,
            updated_at=1003.0,
        )
        self.tasks[existing.task_id] = updated
        return updated

    def reopen_task(self, request: ReopenBlockedTaskInput) -> TaskSummary:
        existing = self.tasks.get(request.task_id)
        if existing is None:
            raise BusinessRuleError("unknown task")
        if existing.status != WorkflowStatus.READY:
            raise BusinessRuleError("task has no BLOCKED dispatch to reopen")
        reopened = TaskSummary(
            task_id=existing.task_id,
            title=existing.title,
            status=WorkflowStatus.DRAFT,
            repository=existing.repository,
            branch=existing.branch,
            base_sha=existing.base_sha,
            requested_effort=existing.requested_effort,
            risk_level=existing.risk_level,
            priority=existing.priority,
            parent_task_id=existing.parent_task_id,
            depends_on=existing.depends_on,
            dependencies_met=existing.dependencies_met,
            allowed_write_paths=existing.allowed_write_paths,
            created_at=existing.created_at,
            updated_at=1004.0,
        )
        self.tasks[existing.task_id] = reopened
        return reopened

    def resume_task(self, task_id: str, request: ResumeTaskInput) -> TaskSummary:
        existing = self.tasks.get(task_id)
        if existing is None:
            raise BusinessRuleError("unknown task")
        status = {
            "resume_code": WorkflowStatus.DRAFT,
            "retry_publish": WorkflowStatus.READY,
            "extra_review_round": WorkflowStatus.CHANGES_REQUESTED,
        }[request.resume_mode]
        resumed = TaskSummary(
            task_id=existing.task_id,
            title=existing.title,
            status=status,
            repository=existing.repository,
            branch=existing.branch,
            base_sha=existing.base_sha,
            requested_effort=existing.requested_effort,
            risk_level=existing.risk_level,
            priority=existing.priority,
            parent_task_id=existing.parent_task_id,
            depends_on=existing.depends_on,
            dependencies_met=existing.dependencies_met,
            allowed_write_paths=existing.allowed_write_paths,
            created_at=existing.created_at,
            updated_at=1005.0,
        )
        self.tasks[task_id] = resumed
        return resumed

    def get_dynamic_config(self) -> DynamicConfigSnapshot:
        return DynamicConfigSnapshot(
            agents=tuple(self.agents.values()),
            routing_matrix=tuple(self.routing_matrix.values()),
            runtime_models=tuple(self.runtime_models.values()),
        )

    def upsert_runtime_model_use_case(self):
        return nullcontext(SimpleNamespace(execute=self.upsert_runtime_model))

    def delete_runtime_model_use_case(self):
        return nullcontext(SimpleNamespace(execute=self.delete_runtime_model))

    def upsert_runtime_model(
        self, request: UpsertRuntimeModelInput
    ) -> RuntimeModelConfig:
        stored = validate_runtime_model_config(
            runtime=request.runtime,
            model=request.model,
            provider=request.provider,
            quota_bucket=request.quota_bucket,
            supported_efforts=request.supported_efforts,
            enabled=request.enabled,
            updated_at=2000.0,
        )
        self.runtime_models[(stored.runtime, stored.model)] = stored
        return stored

    def delete_runtime_model(self, *, runtime: str, model: str) -> bool:
        return self.runtime_models.pop((runtime, model), None) is not None

    def upsert_agent(self, request: UpsertAgentConfigInput) -> AgentConfig:
        agent = AgentConfig(
            agent_id=request.agent_id,
            runtime=request.runtime,
            provider=request.provider,
            default_model=request.default_model,
            default_effort=request.default_effort,
            allowed_models=request.allowed_models,
            enabled=request.enabled,
            updated_at=2000.0,
        )
        self.agents[request.agent_id] = agent
        return agent

    def delete_agent(self, agent_id: str) -> bool:
        return self.agents.pop(agent_id, None) is not None

    def upsert_routing_matrix(self, config: RoutingMatrixConfig) -> RoutingMatrixConfig:
        stored = RoutingMatrixConfig(
            role=config.role,
            phase=config.phase,
            worker_profile=config.worker_profile,
            task_tier=config.task_tier,
            preferred_model=config.preferred_model,
            preferred_effort=config.preferred_effort,
            priority=config.priority,
            quota_bucket=config.quota_bucket,
            updated_at=2000.0,
        )
        key = (
            stored.role,
            stored.phase,
            stored.worker_profile,
            stored.task_tier,
            stored.preferred_model,
        )
        self.routing_matrix[key] = stored
        return stored

    def delete_routing_matrix(
        self,
        *,
        role: str,
        phase: str,
        worker_profile: str,
        task_tier: str,
        preferred_model: str,
    ) -> bool:
        key = (role, phase, worker_profile, task_tier, preferred_model)
        return self.routing_matrix.pop(key, None) is not None

    def get_telegram_settings(self) -> Any:
        return self.telegram_store.get_settings()

    def update_telegram_settings(
        self,
        *,
        enabled: bool,
        chat_id: str,
        events: tuple[str, ...] | list[str],
    ) -> Any:
        return self.telegram_store.update_settings(
            enabled=enabled,
            chat_id=chat_id,
            events=events,
        )

    def send_telegram_test(self) -> NotificationResult:
        self.test_send_calls += 1
        settings = self.telegram_store.get_settings()
        if settings.bot_token_status != "configured":
            raise BusinessRuleError("TELEGRAM_BOT_TOKEN is not configured")
        if not settings.chat_id:
            raise BusinessRuleError("Telegram chat_id is not configured")
        return NotificationResult(sent=True)

    def list_task_events(
        self, *, since_event_id: int = 0, limit: int = 50
    ) -> tuple[TaskEventItem, ...]:
        return tuple(item for item in self.events if item.event_id > since_event_id)[
            :limit
        ]

    def read_task_logs(self, task_id: str, *, limit: int = 100) -> list[LogEntry]:
        if task_id == "bad/task":
            raise BusinessRuleError("invalid task_id format")
        return self.logs[-limit:]


def _make_client(
    tmp_path: Path,
    *,
    env: dict[str, str] | None = None,
    max_sse_iterations: int = 1,
    agent_catalog: tuple[dict[str, Any], ...] | None = None,
) -> tuple[TestClient, _FakeWebApiBackend]:
    active_env = (
        {
            "ADMIN_UI_USER": "admin",
            "ADMIN_UI_PASSWORD": "super-secret-password",
        }
        if env is None
        else env
    )
    backend = _FakeWebApiBackend(tmp_path, active_env)
    app = create_web_api_app(
        backend,
        environ=active_env,
        agent_catalog=agent_catalog,
        poll_interval=0.0,
        max_sse_iterations=max_sse_iterations,
    )
    return TestClient(app), backend


def test_basic_auth_fail_closed_and_healthz_exempt(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path, env={})

    # /healthz works even when auth env vars are missing
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    # /metrics works without auth even when auth env vars are missing
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert metrics.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    assert metrics.headers["cache-control"] == "no-store"
    assert "# HELP agent_workflow_service_up" in metrics.text
    assert "# TYPE agent_workflow_service_up gauge" in metrics.text
    assert 'agent_workflow_service_up{service="admin-api"} 1\n' in metrics.text

    # Protected endpoints fail closed when env is missing
    res = client.get("/api/tasks", headers=_basic_auth_header("admin", "pass"))
    assert res.status_code == 401
    assert "WWW-Authenticate" not in res.headers


def test_metrics_does_not_leak_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ADMIN_UI_PASSWORD", "env-secret-admin-pass")
    client, _ = _make_client(tmp_path)

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "super-secret-password" not in metrics.text
    assert "env-secret-admin-pass" not in metrics.text
    assert "ADMIN_UI_PASSWORD" not in metrics.text


def test_basic_auth_rejects_invalid_and_accepts_valid(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)

    missing = client.get("/api/tasks")
    assert missing.status_code == 401
    assert "WWW-Authenticate" not in missing.headers
    invalid = client.get("/api/tasks", headers={"Authorization": "Bearer abc"})
    assert invalid.status_code == 401
    assert "WWW-Authenticate" not in invalid.headers
    assert (
        client.get("/api/tasks", headers={"Authorization": "Basic !!!"}).status_code
        == 401
    )
    assert (
        client.get(
            "/api/tasks", headers=_basic_auth_header("admin", "wrong")
        ).status_code
        == 401
    )

    ok = client.get(
        "/api/tasks", headers=_basic_auth_header("admin", "super-secret-password")
    )
    assert ok.status_code == 200
    assert len(ok.json()["tasks"]) == 2


def test_task_crud_and_lifecycle_endpoints(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    headers = _basic_auth_header("admin", "super-secret-password")

    # Filter by repository and status
    filtered = client.get(
        "/api/tasks?repository=builacviet/agent-workflow&status=DRAFT",
        headers=headers,
    )
    assert filtered.status_code == 200
    assert [t["task_id"] for t in filtered.json()["tasks"]] == ["TASK-1"]

    # Invalid status -> 400
    bad_status = client.get("/api/tasks?status=BOGUS", headers=headers)
    assert bad_status.status_code == 400

    # Get task detail with sanitized dispatch banner and CI summary
    detail = client.get("/api/tasks/TASK-1", headers=headers)
    assert detail.status_code == 200
    task_data = detail.json()["task"]
    assert task_data["latest_dispatch"]["status"] == "BLOCKED"
    assert "secretpass" not in task_data["latest_dispatch"]["detail"]
    assert "[REDACTED]" in task_data["latest_dispatch"]["detail"]
    assert task_data["ci_summary"]["pr_number"] == 42

    # Missing task -> 404
    assert client.get("/api/tasks/UNKNOWN", headers=headers).status_code == 404

    # Create task -> 201
    created = client.post(
        "/api/tasks",
        headers=headers,
        json={
            "task_id": "TASK-3",
            "title": "New task",
            "description": "Desc",
            "acceptance_criteria": ["AC-01"],
            "definition_of_done": "DoD",
            "repository": "builacviet/agent-workflow",
            "requested_effort": "medium",
            "risk_level": "low",
            "context_paths": ["src/agent_workflow/app_config.py"],
        },
    )
    assert created.status_code == 201
    assert created.json()["task"]["status"] == "DRAFT"

    # Update DRAFT task -> 200
    updated = client.patch(
        "/api/tasks/TASK-3",
        headers=headers,
        json={"title": "Updated title"},
    )
    assert updated.status_code == 200
    assert updated.json()["task"]["title"] == "Updated title"

    # Authorize DRAFT task -> 200
    authorized = client.post("/api/tasks/TASK-3/authorize", headers=headers, json={})
    assert authorized.status_code == 200
    assert authorized.json()["task"]["status"] == "READY"

    # Updating non-DRAFT task -> 409
    non_draft = client.patch(
        "/api/tasks/TASK-3",
        headers=headers,
        json={"title": "Nope"},
    )
    assert non_draft.status_code == 409

    # Reopen blocked task -> 200
    reopened = client.post(
        "/api/tasks/TASK-2/reopen",
        headers=headers,
        json={"reason": "Resetting after transient outage"},
    )
    assert reopened.status_code == 200
    assert reopened.json()["task"]["status"] == "DRAFT"

    resumed = client.post(
        "/api/tasks/TASK-2/resume",
        headers=headers,
        json={"resume_mode": "resume_code", "reason": "continue from current branch"},
    )
    assert resumed.status_code == 200
    assert resumed.json()["task"]["status"] == "DRAFT"


def test_dynamic_config_endpoints(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path)
    headers = _basic_auth_header("admin", "super-secret-password")

    agents = client.get("/api/agents", headers=headers)
    assert agents.status_code == 200
    assert agents.json()["agents"][0]["agent_id"] == "codex"

    put_agent = client.put(
        "/api/agents",
        headers=headers,
        json={
            "agent_id": "gemini-dev",
            "runtime": "gemini",
            "provider": "google",
            "default_model": "gemini-2.5-pro",
            "allowed_models": ["gemini-2.5-pro"],
            "default_effort": "medium",
            "enabled": True,
        },
    )
    assert put_agent.status_code == 200
    assert put_agent.json()["agent"]["agent_id"] == "gemini-dev"

    assert client.get("/api/role-routing", headers=headers).status_code == 404
    assert (
        client.put(
            "/api/role-routing",
            headers=headers,
            json={"role": "dev", "phase": "code", "default_agent": "gemini-dev"},
        ).status_code
        == 404
    )


def test_agent_catalog_endpoint_and_unknown_dynamic_config_rejection(
    tmp_path: Path,
) -> None:
    catalog = (
        {
            "id": "codex",
            "runtime": "codex",
            "allowed_models": ["gpt-5.4"],
            "allowed_providers": ["openai"],
        },
    )
    client, backend = _make_client(tmp_path, agent_catalog=catalog)
    headers = _basic_auth_header("admin", "super-secret-password")

    listed = client.get("/api/agent-catalog", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["agents"] == list(catalog)

    response = client.put(
        "/api/agents",
        headers=headers,
        json={
            "agent_id": "ghost",
            "runtime": "codex",
            "provider": "openai",
            "default_model": "gpt-5.4",
            "allowed_models": ["gpt-5.4"],
            "default_effort": "medium",
            "enabled": True,
        },
    )
    assert response.status_code == 400
    assert "valid agents: codex" in response.json()["detail"]
    assert "ghost" not in backend.agents

    routing_response = client.put(
        "/api/role-routing",
        headers=headers,
        json={
            "role": "dev",
            "phase": "dev.code",
            "default_agent": "ghost",
        },
    )
    assert routing_response.status_code == 404


def test_load_agent_catalog_from_env_handles_unset_missing_and_valid_yaml(
    tmp_path: Path,
) -> None:
    from agent_workflow.composition.web_api_deps import load_agent_catalog_from_env
    from agent_workflow.infrastructure.config.yaml_loader import ConfigurationError

    assert load_agent_catalog_from_env({}) is None

    with pytest.raises(ConfigurationError, match="not found"):
        load_agent_catalog_from_env(
            {"AGENT_WORKFLOW_CONFIG": str(tmp_path / "missing.yaml")}
        )

    yaml_path = tmp_path / "controller.yaml"
    yaml_path.write_text(
        "version: 1\n"
        "system: {}\n"
        "database: {}\n"
        "agents:\n"
        "  - id: codex-dev\n"
        "    runtime: codex\n"
        "    provider: openai\n"
        "    allowed_models: [gpt-5.4]\n"
        "    allowed_providers: [openai]\n",
        encoding="utf-8",
    )
    for env_key in ("AGENT_WORKFLOW_CONFIG", "CONTROLLER_CONFIG_PATH"):
        loaded = load_agent_catalog_from_env({env_key: str(yaml_path)})
        assert loaded == (
            {
                "id": "codex-dev",
                "runtime": "codex",
                "provider": "openai",
                "allowed_models": ["gpt-5.4"],
                "allowed_providers": ["openai"],
            },
        )


def test_telegram_non_secret_masking_and_test_endpoint(tmp_path: Path) -> None:
    raw_token = "123456:ABCDEF_SECRET_BOT_TOKEN"
    env = {
        "ADMIN_UI_USER": "admin",
        "ADMIN_UI_PASSWORD": "super-secret-password",
        "TELEGRAM_BOT_TOKEN": raw_token,
    }
    client, backend = _make_client(tmp_path, env=env)
    headers = _basic_auth_header("admin", "super-secret-password")

    # GET returns configured status without raw token
    res = client.get("/api/settings/telegram", headers=headers)
    assert res.status_code == 200
    assert res.json()["telegram"]["bot_token_status"] == "configured"
    assert raw_token not in res.text

    # PUT rejects any raw token field
    bad_put = client.put(
        "/api/settings/telegram",
        headers=headers,
        json={
            "enabled": True,
            "chat_id": "-1001234567890",
            "events": ["APPROVED", "BLOCKED"],
            "bot_token": raw_token,
        },
    )
    assert bad_put.status_code == 400

    # Valid PUT saves non-secret settings
    good_put = client.put(
        "/api/settings/telegram",
        headers=headers,
        json={
            "enabled": True,
            "chat_id": "-1001234567890",
            "events": ["APPROVED", "BLOCKED"],
        },
    )
    assert good_put.status_code == 200
    assert good_put.json()["telegram"] == {
        "enabled": True,
        "chat_id": "-1001234567890",
        "events": ["APPROVED", "BLOCKED"],
        "bot_token_status": "configured",
    }
    saved_file = (tmp_path / "telegram-settings.json").read_text(encoding="utf-8")
    assert raw_token not in saved_file

    # Test endpoint succeeds
    test_res = client.post("/api/settings/telegram/test", headers=headers)
    assert test_res.status_code == 200
    assert test_res.json()["sent"] is True
    assert backend.test_send_calls == 1

    # Missing token reports 'missing' and test fails closed
    client_no_token, _ = _make_client(
        tmp_path / "no_tok",
        env={
            "ADMIN_UI_USER": "admin",
            "ADMIN_UI_PASSWORD": "super-secret-password",
        },
    )
    (tmp_path / "no_tok").mkdir(exist_ok=True)
    missing = client_no_token.get("/api/settings/telegram", headers=headers)
    assert missing.status_code == 200
    assert missing.json()["telegram"]["bot_token_status"] == "missing"
    fail_test = client_no_token.post("/api/settings/telegram/test", headers=headers)
    assert fail_test.status_code == 422


def test_sse_events_and_logs_stream_formatting(tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path, max_sse_iterations=1)
    headers = _basic_auth_header("admin", "super-secret-password")

    events_res = client.get("/api/events/stream?since_event_id=0", headers=headers)
    assert events_res.status_code == 200
    assert "text/event-stream" in events_res.headers["content-type"]
    body = events_res.text
    assert "event: task_status" in body
    assert '"level":"success"' in body
    assert '"level":"error"' in body

    logs_res = client.get("/api/tasks/TASK-1/logs/stream", headers=headers)
    assert logs_res.status_code == 200
    assert "text/event-stream" in logs_res.headers["content-type"]
    assert "event: log" in logs_res.text
    assert "2026-12-23T04:00:00Z [INFO] [code] dispatch_started" in logs_res.text
    assert "ghp_supersecret123456" not in logs_res.text
    assert "[REDACTED]" in logs_res.text


def test_sse_fresh_connection_skips_history_and_reconnect_resumes(
    tmp_path: Path,
) -> None:
    client, _ = _make_client(tmp_path, max_sse_iterations=1)
    headers = _basic_auth_header("admin", "super-secret-password")

    fresh = client.get("/api/events/stream", headers=headers)
    assert fresh.status_code == 200
    assert "event: task_status" not in fresh.text

    resumed = client.get(
        "/api/events/stream",
        headers={**headers, "Last-Event-ID": "10"},
    )
    assert resumed.status_code == 200
    assert '"event_id":11' in resumed.text
    assert '"event_id":10' not in resumed.text


def test_task_log_reader_loki_and_jsonl_fallback(tmp_path: Path) -> None:
    log_file = tmp_path / "controller.jsonl"
    log_file.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "ts": "2026-12-23T04:00:00Z",
                        "level": "INFO",
                        "task_id": "TASK-1",
                        "phase": "code",
                        "event": "started",
                        "message": "ok",
                    }
                ),
                json.dumps(
                    {
                        "ts": "2026-12-23T04:00:01Z",
                        "level": "ERROR",
                        "task_id": "TASK-2",
                        "phase": "review",
                        "event": "failed",
                        "message": "ignore other task",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Loki fails with 503 -> falls back to controller.jsonl
    def _failing_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    reader = TaskLogReader(
        loki_url="http://loki:3100",
        controller_log_path=log_file,
        transport=httpx.MockTransport(_failing_handler),
    )
    entries = reader.read_task_logs("TASK-1")
    assert len(entries) == 1
    assert (
        format_log_line(entries[0]) == "2026-12-23T04:00:00Z [INFO] [code] started ok"
    )

    # Loki succeeds -> returns Loki entries
    def _ok_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "result": [
                        {
                            "values": [
                                [
                                    "1700000000000000000",
                                    json.dumps(
                                        {
                                            "ts": "2026-12-23T05:00:00Z",
                                            "level": "WARNING",
                                            "phase": "ci",
                                            "event": "retry",
                                            "message": "retrying",
                                        }
                                    ),
                                ]
                            ]
                        }
                    ]
                }
            },
        )

    loki_reader = TaskLogReader(
        loki_url="http://loki:3100",
        controller_log_path=log_file,
        transport=httpx.MockTransport(_ok_handler),
    )
    loki_entries = loki_reader.read_task_logs("TASK-1")
    assert len(loki_entries) == 1
    assert (
        format_log_line(loki_entries[0])
        == "2026-12-23T05:00:00Z [WARNING] [ci] retry retrying"
    )

    # Loki returns 200 with empty result -> sends start/end lookback and falls back to JSONL
    captured_params: dict[str, str] = {}

    def _empty_loki_handler(request: httpx.Request) -> httpx.Response:
        captured_params.update(dict(request.url.params))
        return httpx.Response(200, json={"status": "success", "data": {"result": []}})

    empty_reader = TaskLogReader(
        loki_url="http://loki:3100",
        controller_log_path=log_file,
        transport=httpx.MockTransport(_empty_loki_handler),
    )
    fallback_entries = empty_reader.read_task_logs("TASK-1")
    assert "start" in captured_params
    assert "end" in captured_params
    assert int(captured_params["end"]) > int(captured_params["start"])
    assert len(fallback_entries) == 1
    assert (
        format_log_line(fallback_entries[0])
        == "2026-12-23T04:00:00Z [INFO] [code] started ok"
    )


def test_web_api_authorize_and_allow_protected_paths_without_scope_digest(
    tmp_path: Path,
) -> None:
    client, _ = _make_client(tmp_path)
    headers = _basic_auth_header("admin", "super-secret-password")

    created = client.post(
        "/api/tasks",
        headers=headers,
        json={
            "task_id": "WEB-1",
            "title": "Web task",
            "description": "Desc",
            "acceptance_criteria": ["AC-1"],
            "definition_of_done": "DoD",
            "repository": "builacviet/agent-workflow",
            "requested_effort": "medium",
            "risk_level": "low",
            "context_paths": ["src/agent_workflow/domain/states.py"],
            "allowed_write_paths": ["docs/architecture.md"],
            "allow_protected_paths": True,
        },
    )
    assert created.status_code == 201
    assert created.json()["task"]["status"] == "DRAFT"

    authorized = client.post(
        "/api/tasks/WEB-1/authorize",
        headers=headers,
        json={"branch": "codex/web-1"},
    )
    assert authorized.status_code == 200
    assert authorized.json()["task"]["status"] == "READY"


def test_task_detail_error_info_resolution(tmp_path: Path) -> None:
    client, backend = _make_client(tmp_path)
    headers = _basic_auth_header("admin", "super-secret-password")

    # Normal DRAFT task -> error_info is None
    draft_res = client.get("/api/tasks/TASK-1", headers=headers)
    assert draft_res.status_code == 200
    assert draft_res.json()["task"]["error_info"] is None

    # Helper to replace get_task_detail cleanly per scenario
    def _set_detail(
        *,
        task_id: str,
        status: str,
        detail_text: str = "",
        error_code: str | None = None,
        completed_review_rounds: int = 0,
        max_review_rounds: int = 2,
    ) -> None:
        base_summary = backend.tasks["TASK-1"]
        backend.tasks[task_id] = TaskSummary(
            task_id=task_id,
            title=base_summary.title,
            status=WorkflowStatus(status),
            repository=base_summary.repository,
            branch=base_summary.branch,
            base_sha=base_summary.base_sha,
            requested_effort=base_summary.requested_effort,
            risk_level=base_summary.risk_level,
            priority=base_summary.priority,
            parent_task_id=None,
            depends_on=(),
            dependencies_met=True,
            allowed_write_paths=base_summary.allowed_write_paths,
            created_at=1000.0,
            updated_at=1000.0,
        )
        orig_get = backend.get_task_detail

        def _custom_get(tid: str) -> Any:
            if tid != task_id:
                return orig_get(tid)
            return TaskDetail(
                task_id=task_id,
                title="Blocked task",
                description="desc",
                acceptance_criteria=("AC-1",),
                definition_of_done="DoD",
                repository="builacviet/agent-workflow",
                branch="codex/blocked",
                base_sha="a" * 40,
                current_head_sha="b" * 40,
                requested_effort="medium",
                risk_level="low",
                require_verified_effort=True,
                max_review_rounds=max_review_rounds,
                completed_review_rounds=completed_review_rounds,
                status=status,
                priority=100,
                parent_task_id=None,
                depends_on=(),
                context_paths=(),
                allowed_write_paths=(),
                phase_assignments={},
                created_at=1000.0,
                updated_at=1000.0,
                synthetic=False,
                latest_dispatch=DispatchBannerDetail(
                    dispatch_id="disp-err",
                    role="dev",
                    phase="code",
                    status="BLOCKED",
                    round_number=1,
                    input_sha="a" * 40,
                    result_sha=None,
                    deadline=2000.0,
                    detail=detail_text,
                    error_code=error_code,
                ),
                ci_summary=None,
                task_events=tuple(
                    event for event in backend.events if event.task_id == task_id
                ),
            )

        backend.get_task_detail = _custom_get  # type: ignore[method-assign]

    # 1. Persisted error_code takes precedence over detail text
    _set_detail(
        task_id="ERR-PERSISTED",
        status="BLOCKED",
        detail_text="timeout waiting for something unrelated",
        error_code="PUBLISH_TRANSIENT_FAILED",
    )
    persisted = client.get("/api/tasks/ERR-PERSISTED", headers=headers)
    assert persisted.status_code == 200
    info = persisted.json()["task"]["error_info"]
    assert info["code"] == "PUBLISH_TRANSIENT_FAILED"
    assert info["category"] == "publish"
    assert info["title"]
    assert info["description"]
    assert info["recommended_action"]
    assert info["raw_detail"] == "timeout waiting for something unrelated"

    # 2. Legacy NULL error_code falls back to classify_error_detail(detail)
    _set_detail(
        task_id="ERR-LEGACY",
        status="BLOCKED",
        detail_text="worker timed out after 900s token=ghp_supersecret999",
        error_code=None,
    )
    legacy = client.get("/api/tasks/ERR-LEGACY", headers=headers)
    assert legacy.status_code == 200
    legacy_info = legacy.json()["task"]["error_info"]
    assert legacy_info["code"] == "WORKER_TIMEOUT"
    assert legacy_info["category"] == "runtime"
    assert "ghp_supersecret999" not in legacy_info["raw_detail"]
    assert "[REDACTED]" in legacy_info["raw_detail"]

    # 3. CI_REPAIR_LIMIT_EXCEEDED from task_events
    backend.events.append(
        TaskEventItem(
            event_id=99,
            task_id="ERR-CI",
            previous_status="IN_PROGRESS",
            next_status="BLOCKED",
            action="CI_REPAIR_LIMIT_EXCEEDED",
            sha="c" * 40,
            timestamp=1500.0,
        )
    )
    _set_detail(
        task_id="ERR-CI",
        status="BLOCKED",
        detail_text="unclassified generic failure",
        error_code=None,
    )
    ci_res = client.get("/api/tasks/ERR-CI", headers=headers)
    assert ci_res.status_code == 200
    assert ci_res.json()["task"]["error_info"]["code"] == "CI_REPAIR_LIMIT_EXCEEDED"

    # 4. ESCALATED with exhausted review rounds -> REVIEW_ROUNDS_EXHAUSTED
    _set_detail(
        task_id="ERR-REVIEW",
        status="ESCALATED",
        detail_text="",
        error_code=None,
        completed_review_rounds=2,
        max_review_rounds=2,
    )
    rev_res = client.get("/api/tasks/ERR-REVIEW", headers=headers)
    assert rev_res.status_code == 200
    rev_info = rev_res.json()["task"]["error_info"]
    assert rev_info["code"] == "REVIEW_ROUNDS_EXHAUSTED"
    assert rev_info["category"] == "review"


def test_delete_agent_endpoint_handles_orphan_missing_and_referenced(
    tmp_path: Path,
) -> None:
    client, backend = _make_client(tmp_path)
    headers = _basic_auth_header("admin", "super-secret-password")

    backend.agents["orphan-agent"] = AgentConfig(
        agent_id="orphan-agent",
        runtime="codex",
        provider="openai",
        default_model="gpt-5",
        default_effort="medium",
        allowed_models=("gpt-5",),
        enabled=True,
        updated_at=1000.0,
    )
    ok_res = client.delete("/api/agents/orphan-agent", headers=headers)
    assert ok_res.status_code == 200
    assert ok_res.json() == {"deleted": True, "agent_id": "orphan-agent"}

    missing_res = client.delete("/api/agents/orphan-agent", headers=headers)
    assert missing_res.status_code == 404

    backend.agents["active-agent"] = AgentConfig(
        agent_id="active-agent",
        runtime="codex",
        provider="openai",
        default_model="gpt-5",
        default_effort="medium",
        allowed_models=("gpt-5",),
        enabled=True,
        updated_at=1000.0,
    )
    ref_res = client.delete("/api/agents/active-agent", headers=headers)
    assert ref_res.status_code == 200


def test_postgres_web_api_backend_implements_all_required_methods() -> None:
    from agent_workflow.composition.web_api_deps import PostgresWebApiBackend

    required_methods = (
        "list_tasks",
        "get_task_detail",
        "create_task",
        "update_task",
        "reopen_task",
        "resume_task",
        "get_dynamic_config",
        "upsert_agent",
        "delete_agent",
        "upsert_routing_matrix",
        "delete_routing_matrix",
        "get_telegram_settings",
        "update_telegram_settings",
        "send_telegram_test",
        "list_task_events",
        "read_task_logs",
    )
    for name in required_methods:
        assert callable(getattr(PostgresWebApiBackend, name, None)), (
            f"PostgresWebApiBackend missing method {name}"
        )


def test_postgres_web_api_backend_list_tasks_includes_terminal(monkeypatch) -> None:
    from contextlib import nullcontext

    from agent_workflow.composition import web_api_deps

    captured: list[object] = []

    class FakeUseCase:
        def __init__(self, _reader: object) -> None:
            pass

        def execute(self, request: object) -> tuple[object, ...]:
            captured.append(request)
            return ()

    class FakeFactory:
        def get_scoped_session(self):
            return nullcontext(object())

    monkeypatch.setattr(web_api_deps, "PostgresTaskBacklogReader", lambda _s: object())
    monkeypatch.setattr(web_api_deps, "ListTasksUseCase", FakeUseCase)
    backend = web_api_deps.PostgresWebApiBackend(
        FakeFactory(),  # type: ignore[arg-type]
        telegram_store=object(),  # type: ignore[arg-type]
        log_reader=object(),  # type: ignore[arg-type]
    )
    assert backend.list_tasks(status=None) == ()
    assert len(captured) == 1
    assert getattr(captured[0], "include_terminal", None) is True


def test_routing_matrix_crud_endpoints_happy_path_and_validation(
    tmp_path: Path,
) -> None:
    client, _ = _make_client(tmp_path)
    headers = _basic_auth_header("admin", "super-secret-password")

    # Unauthenticated request fails closed
    assert client.get("/api/routing-matrix").status_code == 401

    # GET returns seeded matrix entries
    res_get = client.get("/api/routing-matrix", headers=headers)
    assert res_get.status_code == 200
    entries = res_get.json()["routing_matrix"]
    assert len(entries) == 1
    assert entries[0]["preferred_model"] == "gemini-4-hydrogen"

    # PUT creates a new entry
    new_payload = {
        "role": "reviewer",
        "phase": "review",
        "worker_profile": "backend-py",
        "task_tier": "strict",
        "preferred_model": "gpt-6-luna",
        "preferred_effort": "high",
        "priority": 5,
        "quota_bucket": "openai",
    }
    res_put = client.put("/api/routing-matrix", headers=headers, json=new_payload)
    assert res_put.status_code == 200
    stored = res_put.json()["routing_matrix"]
    assert stored["priority"] == 5
    assert stored["preferred_effort"] == "high"

    # PUT updates existing entry
    res_update = client.put(
        "/api/routing-matrix",
        headers=headers,
        json={**new_payload, "priority": 15, "preferred_effort": None},
    )
    assert res_update.status_code == 200
    assert res_update.json()["routing_matrix"]["priority"] == 15
    assert res_update.json()["routing_matrix"]["preferred_effort"] is None

    # DELETE removes entry via JSON body
    delete_key = {
        "role": "reviewer",
        "phase": "review",
        "worker_profile": "backend-py",
        "task_tier": "strict",
        "preferred_model": "gpt-6-luna",
    }
    res_del = client.request(
        "DELETE", "/api/routing-matrix", headers=headers, json=delete_key
    )
    assert res_del.status_code == 200
    assert res_del.json()["deleted"] is True

    # DELETE missing entry returns 404
    res_del_missing = client.request(
        "DELETE", "/api/routing-matrix", headers=headers, json=delete_key
    )
    assert res_del_missing.status_code == 404

    # DELETE also supports query parameters
    res_del_query = client.delete(
        "/api/routing-matrix",
        headers=headers,
        params={
            "role": "dev",
            "phase": "code",
            "worker_profile": "backend-py",
            "task_tier": "standard",
            "preferred_model": "gemini-4-hydrogen",
        },
    )
    assert res_del_query.status_code == 200
    assert (
        client.get("/api/routing-matrix", headers=headers).json()["routing_matrix"]
        == []
    )

    # Invalid inputs fail closed with 400
    invalid_payloads = [
        {**new_payload, "task_tier": "ultra"},
        {**new_payload, "priority": -1},
        {**new_payload, "priority": True},
        {**new_payload, "role": "Invalid Role!"},
        {**new_payload, "phase": "bad phase"},
        {**new_payload, "worker_profile": "BAD_PROFILE"},
        {**new_payload, "quota_bucket": "bad bucket"},
        {**new_payload, "preferred_effort": "extreme"},
        {**new_payload, "preferred_effort": ""},
        {**new_payload, "extra_field": "nope"},
    ]
    for bad in invalid_payloads:
        res_bad = client.put("/api/routing-matrix", headers=headers, json=bad)
        assert res_bad.status_code == 400, (
            f"Expected 400 for {bad!r}, got {res_bad.status_code}"
        )

    # Invalid DELETE fails closed with 400
    res_bad_del = client.request(
        "DELETE",
        "/api/routing-matrix",
        headers=headers,
        json={**delete_key, "task_tier": "invalid"},
    )
    assert res_bad_del.status_code == 400


def _runtime_model_payload():
    return {
        "runtime": "codex",
        "model": "gpt-6.3-astra",
        "provider": "openai",
        "quota_bucket": "openai",
        "supported_efforts": ["medium", "high"],
        "enabled": True,
    }


def test_runtime_models_api_crud_and_agent_inheritance(tmp_path):
    client, backend = _make_client(tmp_path)
    headers = _basic_auth_header("admin", "super-secret-password")
    assert client.get("/api/runtime-models", headers=headers).json() == {
        "runtime_models": []
    }
    payload = _runtime_model_payload()
    response = client.put("/api/runtime-models", json=payload, headers=headers)
    assert response.status_code == 200
    assert response.json()["runtime_model"] == payload | {"updated_at": 2000.0}
    payload["enabled"] = False
    payload["supported_efforts"] = []
    assert (
        client.put("/api/runtime-models", json=payload, headers=headers).status_code
        == 200
    )
    assert client.get("/api/runtime-models", headers=headers).json()[
        "runtime_models"
    ] == [payload | {"updated_at": 2000.0}]
    inherited = client.put(
        "/api/agents",
        headers=headers,
        json={
            "agent_id": "codex",
            "runtime": "codex",
            "provider": "openai",
            "default_model": "gpt-6.3-astra",
        },
    )
    assert inherited.status_code == 200
    assert inherited.json()["agent"]["allowed_models"] == []
    assert (
        client.request(
            "DELETE",
            "/api/runtime-models",
            json={"runtime": "codex", "model": payload["model"]},
            headers=headers,
        ).status_code
        == 200
    )
    assert not backend.runtime_models
    assert (
        client.delete(
            "/api/runtime-models",
            params={"runtime": "codex", "model": payload["model"]},
            headers=headers,
        ).status_code
        == 404
    )
    client.put("/api/runtime-models", json=payload, headers=headers)
    assert (
        client.delete(
            "/api/runtime-models",
            params={"runtime": "codex", "model": payload["model"]},
            headers=headers,
        ).status_code
        == 200
    )


@pytest.mark.parametrize(
    "override",
    [
        {"runtime": " codex"},
        {"model": "gpt/6"},
        {"provider": "OpenAI"},
        {"quota_bucket": ""},
        {"supported_efforts": ["unknown"]},
        {"supported_efforts": ["high", "high"]},
        {"enabled": "true"},
        {"supported_efforts": None},
        {"extra": "forbidden"},
    ],
)
def test_runtime_models_api_rejects_invalid_without_mutating(tmp_path, override):
    client, backend = _make_client(tmp_path)
    headers = _basic_auth_header("admin", "super-secret-password")
    response = client.put(
        "/api/runtime-models", json=_runtime_model_payload() | override, headers=headers
    )
    assert response.status_code == 400
    assert not backend.runtime_models


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
def test_runtime_models_api_requires_auth(tmp_path, method):
    client, backend = _make_client(tmp_path)
    assert client.request(method, "/api/runtime-models").status_code == 401
    assert not backend.runtime_models


def test_runtime_models_api_delete_rejects_bad_key(tmp_path):
    client, backend = _make_client(tmp_path)
    headers = _basic_auth_header("admin", "super-secret-password")
    assert (
        client.delete(
            "/api/runtime-models",
            params={"runtime": "codex", "model": "../bad"},
            headers=headers,
        ).status_code
        == 400
    )
    assert not backend.runtime_models


def test_log_sse_uses_thread_and_timestamp_cursor_with_constant_batch_size():
    async def scenario():
        loop_thread = threading.get_ident()
        calls = []

        def initial(task_id, limit):
            assert threading.get_ident() != loop_thread
            return [LogEntry("t1", "INFO", "code", "start", "first", timestamp_ns=10)]

        def incremental(task_id, limit, cursor):
            assert threading.get_ident() != loop_thread
            calls.append(cursor)
            if cursor == 10:
                return [
                    LogEntry("t2", "INFO", "code", "end", "second", timestamp_ns=20)
                ]
            return []

        frames = [
            frame
            async for frame in stream_task_logs(
                initial,
                read_logs_since=incremental,
                task_id="TASK-1",
                max_iterations=3,
                poll_interval=0,
            )
        ]
        assert len([frame for frame in frames if "event: log" in frame]) == 2
        assert "second" in frames[1]
        assert "keepalive" in frames[2]
        assert calls == [10, 20]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "endpoint", ["/api/tasks/TASK-1/phases", "/api/tasks/TASK-1/logs/stream"]
)
def test_web_api_log_reads_run_off_event_loop(tmp_path, endpoint):
    client, backend = _make_client(tmp_path)

    async def scenario():
        loop_thread = threading.get_ident()
        called = []
        original = backend.read_task_logs

        def read(task_id, *, limit=100, since_ns=None):
            assert threading.get_ident() != loop_thread
            called.append(limit)
            return original(task_id, limit=limit)

        backend.read_task_logs = read
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=client.app), base_url="http://test"
        ) as async_client:
            response = await async_client.get(
                endpoint, headers=_basic_auth_header("admin", "super-secret-password")
            )
        assert response.status_code == 200
        assert called

    asyncio.run(scenario())


def test_web_api_task_detail_exposes_shared_snapshot_fields(tmp_path):
    client, backend = _make_client(tmp_path)
    detail = backend.get_task_detail("TASK-1")
    enriched = replace(
        detail,
        recent_dispatches=(detail.latest_dispatch,),
        task_events=(backend.events[0],),
        review={
            "verdict": "ESCALATED",
            "escalation_reason": "owner help",
            "findings": [{"finding_id": "f1"}],
            "prior_resolutions": [],
        },
    )
    backend.get_task_detail = lambda task_id: enriched
    response = client.get(
        "/api/tasks/TASK-1",
        headers=_basic_auth_header("admin", "super-secret-password"),
    )
    assert response.status_code == 200
    task = response.json()["task"]
    assert task["review"]["findings"][0]["finding_id"] == "f1"
    assert task["task_events"][0]["task_id"] == "TASK-1"
    assert task["recent_dispatches"][0] == task["latest_dispatch"]
    assert task["title"] == detail.title
