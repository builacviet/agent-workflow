"""Layer: Composition
Responsibility: Assemble scoped PostgreSQL, dynamic config, Telegram, and log-stream dependencies for the Web Admin API.
Dependencies: Application use cases, PostgreSQL readers/repositories/UoW, Telegram notifier, httpx, and AppConfig.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import time

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from agent_workflow.app_config import AppConfig
from agent_workflow.application.notifications import (
    NotificationResult,
    OwnerNotification,
)
from agent_workflow.application.runtime.dynamic_config_dtos import (
    DynamicConfigSnapshot,
    UpsertAgentConfigInput,
    UpsertRoleRoutingInput,
)
from agent_workflow.application.runtime.use_cases.dynamic_config import (
    DeleteAgentConfigUseCase,
    DeleteRuntimeModelUseCase,
    GetDynamicConfigUseCase,
    UpsertAgentConfigUseCase,
    UpsertRoleRoutingUseCase,
    UpsertRuntimeModelUseCase,
)
from agent_workflow.application.task.backlog_dtos import (
    CreateTaskInput,
    ListTasksInput,
    ReopenBlockedTaskInput,
    ResumeTaskInput,
    TaskSummary,
    UpdateTaskInput,
)
from agent_workflow.application.task.use_cases.create_task import CreateTaskUseCase
from agent_workflow.application.task.use_cases.list_tasks import ListTasksUseCase
from agent_workflow.application.task.use_cases.reopen_blocked_task import (
    ReopenBlockedTaskUseCase,
)
from agent_workflow.application.task.use_cases.resume_task import ResumeTaskUseCase
from agent_workflow.application.task.use_cases.update_task import UpdateTaskUseCase
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RoleRoutingConfig,
    RoutingMatrixConfig,
)
from agent_workflow.infrastructure.config.yaml_loader import (
    ConfigurationError,
    load_yaml,
)
from agent_workflow.infrastructure.database.models import (
    AgentDispatch,
    CIObservation,
    CITask,
    Task,
    TaskDependency,
    TaskEvent,
)
from agent_workflow.infrastructure.database.readers.dynamic_config_reader import (
    PostgresDynamicConfigReader,
)
from agent_workflow.infrastructure.database.readers.task_backlog_reader import (
    PostgresTaskBacklogReader,
)
from agent_workflow.infrastructure.database.repositories.dynamic_config_repository import (
    PostgresDynamicConfigRepository,
)
from agent_workflow.infrastructure.database.repositories.task_backlog_repository import (
    PostgresTaskBacklogRepository,
)
from agent_workflow.infrastructure.database.session_factory import PostgresFactory
from agent_workflow.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from agent_workflow.infrastructure.notifications.telegram import (
    TelegramOwnerNotifier,
    _validate_chat_id,
)
from agent_workflow.observability.redaction import sanitize_log_text

_TASK_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_VALID_TELEGRAM_EVENTS = ("APPROVED", "ESCALATED", "BLOCKED")
_DEFAULT_TELEGRAM_SETTINGS_PATH = "/tmp/admin-telegram-settings.json"
_DEFAULT_CONTROLLER_LOG_PATH = "/var/log/agent-workflow/logs/controller.jsonl"


@dataclass(frozen=True)
class DispatchBannerDetail:
    dispatch_id: str
    role: str
    phase: str
    status: str
    round_number: int | None
    input_sha: str | None
    result_sha: str | None
    deadline: float
    detail: str
    error_code: str | None = None


@dataclass(frozen=True)
class CISummary:
    pr_number: int
    head_sha: str
    verdict: str
    repair_heads: int
    pr_checked_at: float | None
    latest_observation_reason: str | None
    latest_observation_at: str | None


@dataclass(frozen=True)
class TaskDetail:
    task_id: str
    title: str
    description: str
    acceptance_criteria: tuple[str, ...]
    definition_of_done: str
    repository: str
    branch: str | None
    base_sha: str | None
    current_head_sha: str | None
    requested_effort: str
    risk_level: str
    require_verified_effort: bool
    max_review_rounds: int
    completed_review_rounds: int
    status: str
    priority: int
    parent_task_id: str | None
    depends_on: tuple[str, ...]
    context_paths: tuple[str, ...]
    allowed_write_paths: tuple[str, ...]
    phase_assignments: dict[str, dict[str, str]]
    created_at: float
    updated_at: float
    synthetic: bool
    latest_dispatch: DispatchBannerDetail | None
    ci_summary: CISummary | None


@dataclass(frozen=True)
class TaskEventItem:
    event_id: int
    task_id: str
    previous_status: str | None
    next_status: str
    action: str
    sha: str | None
    timestamp: float


@dataclass(frozen=True)
class TelegramSettings:
    enabled: bool
    chat_id: str
    events: tuple[str, ...]
    bot_token_status: str


@dataclass(frozen=True)
class LogEntry:
    ts: str
    level: str
    phase: str
    event: str
    message: str


def _read_task_detail(session: Session, task_id: str) -> TaskDetail | None:
    row = session.get(Task, task_id)
    if row is None:
        return None
    metadata = json.loads(row.metadata_text)
    dep_rows = (
        session.execute(
            select(TaskDependency.depends_on_task_id)
            .where(TaskDependency.task_id == task_id)
            .order_by(TaskDependency.depends_on_task_id.asc())
        )
        .scalars()
        .all()
    )
    dispatch_row = (
        session.execute(
            select(AgentDispatch)
            .where(AgentDispatch.task_id == task_id)
            .order_by(AgentDispatch.deadline.desc(), AgentDispatch.dispatch_id.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    latest_dispatch: DispatchBannerDetail | None = None
    if dispatch_row is not None:
        latest_dispatch = DispatchBannerDetail(
            dispatch_id=dispatch_row.dispatch_id,
            role=dispatch_row.role,
            phase=dispatch_row.phase,
            status=dispatch_row.status,
            round_number=dispatch_row.round_number,
            input_sha=dispatch_row.input_sha,
            result_sha=dispatch_row.result_sha,
            deadline=float(dispatch_row.deadline),
            detail=sanitize_log_text(dispatch_row.detail or "", max_length=1000),
            error_code=dispatch_row.error_code,
        )

    ci_row = session.get(CITask, task_id)
    ci_summary: CISummary | None = None
    if ci_row is not None:
        obs_row = (
            session.execute(
                select(CIObservation)
                .where(CIObservation.task_id == task_id)
                .order_by(CIObservation.id.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )
        ci_summary = CISummary(
            pr_number=ci_row.pr_number,
            head_sha=ci_row.head_sha,
            verdict=ci_row.verdict,
            repair_heads=ci_row.repair_heads,
            pr_checked_at=ci_row.pr_checked_at,
            latest_observation_reason=(
                sanitize_log_text(obs_row.reason, max_length=500)
                if obs_row is not None
                else None
            ),
            latest_observation_at=obs_row.observed_at if obs_row is not None else None,
        )

    raw_phases = metadata.get("phase_assignments", {})
    phase_assignments: dict[str, dict[str, str]] = {}
    if isinstance(raw_phases, dict):
        for phase, spec in raw_phases.items():
            if isinstance(phase, str) and isinstance(spec, dict):
                phase_assignments[phase] = {
                    str(k): str(v) for k, v in spec.items() if v is not None
                }

    return TaskDetail(
        task_id=row.task_id,
        title=str(metadata.get("title", "")),
        description=str(metadata.get("description", "")),
        acceptance_criteria=tuple(
            str(x) for x in metadata.get("acceptance_criteria", [])
        ),
        definition_of_done=str(metadata.get("definition_of_done", "")),
        repository=row.repository,
        branch=row.branch,
        base_sha=row.base_sha,
        current_head_sha=row.current_head_sha,
        requested_effort=row.requested_effort,
        risk_level=str(metadata.get("risk_level", "")),
        require_verified_effort=bool(row.require_verified_effort),
        max_review_rounds=row.max_review_rounds,
        completed_review_rounds=row.completed_review_rounds,
        status=row.status,
        priority=row.priority,
        parent_task_id=row.parent_task_id,
        depends_on=tuple(dep_rows),
        context_paths=tuple(str(x) for x in metadata.get("context_paths", [])),
        allowed_write_paths=tuple(
            str(x) for x in metadata.get("allowed_write_paths", [])
        ),
        phase_assignments=phase_assignments,
        created_at=float(row.created_at),
        updated_at=float(row.updated_at),
        synthetic=bool(metadata.get("synthetic", False)),
        latest_dispatch=latest_dispatch,
        ci_summary=ci_summary,
    )


def _read_task_events(
    session: Session,
    *,
    since_event_id: int = 0,
    limit: int = 50,
) -> tuple[TaskEventItem, ...]:
    rows = (
        session.execute(
            select(TaskEvent)
            .where(TaskEvent.event_id > since_event_id)
            .order_by(TaskEvent.event_id.asc())
            .limit(limit)
        )
        .scalars()
        .all()
    )
    return tuple(
        TaskEventItem(
            event_id=row.event_id,
            task_id=row.task_id,
            previous_status=row.previous_status,
            next_status=row.next_status,
            action=row.action,
            sha=row.sha,
            timestamp=float(row.timestamp),
        )
        for row in rows
    )


def _validate_telegram_events(events: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    normalized: list[str] = []
    for item in events:
        if not isinstance(item, str) or item not in _VALID_TELEGRAM_EVENTS:
            raise BusinessRuleError(
                f"unsupported telegram event: {item!r}; expected one of {_VALID_TELEGRAM_EVENTS}"
            )
        if item not in normalized:
            normalized.append(item)
    return tuple(normalized)


def _token_status(environ: Mapping[str, str]) -> str:
    raw = environ.get("TELEGRAM_BOT_TOKEN")
    return "configured" if isinstance(raw, str) and raw.strip() else "missing"


class TelegramSettingsStore:
    """Persist non-secret Telegram settings (enabled, chat_id, events) without storing tokens."""

    def __init__(
        self,
        settings_path: Path,
        *,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._path = settings_path
        self._environ = environ

    def _env(self) -> Mapping[str, str]:
        return os.environ if self._environ is None else self._environ

    def get_settings(self) -> TelegramSettings:
        env = self._env()
        token_status = _token_status(env)
        if self._path.is_file():
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = {}
            if isinstance(raw, dict):
                enabled = bool(raw.get("enabled", False))
                chat_id = str(raw.get("chat_id", ""))
                raw_events = raw.get("events", list(_VALID_TELEGRAM_EVENTS))
                events = (
                    _validate_telegram_events(raw_events)
                    if isinstance(raw_events, list)
                    else _VALID_TELEGRAM_EVENTS
                )
                return TelegramSettings(
                    enabled=enabled,
                    chat_id=chat_id,
                    events=events,
                    bot_token_status=token_status,
                )

        default_chat_id = str(env.get("TELEGRAM_CHAT_ID", "")).strip()
        return TelegramSettings(
            enabled=bool(default_chat_id and token_status == "configured"),
            chat_id=default_chat_id,
            events=_VALID_TELEGRAM_EVENTS,
            bot_token_status=token_status,
        )

    def update_settings(
        self,
        *,
        enabled: bool,
        chat_id: str,
        events: tuple[str, ...] | list[str],
    ) -> TelegramSettings:
        if type(enabled) is not bool:
            raise BusinessRuleError("enabled must be a boolean")
        cleaned_chat_id = chat_id.strip() if isinstance(chat_id, str) else ""
        if enabled or cleaned_chat_id:
            try:
                _validate_chat_id(cleaned_chat_id)
            except ValueError as exc:
                raise BusinessRuleError(str(exc)) from None
        validated_events = _validate_telegram_events(events)

        payload = {
            "enabled": enabled,
            "chat_id": cleaned_chat_id,
            "events": list(validated_events),
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(
            json.dumps(payload, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return TelegramSettings(
            enabled=enabled,
            chat_id=cleaned_chat_id,
            events=validated_events,
            bot_token_status=_token_status(self._env()),
        )

    def send_test(self) -> NotificationResult:
        env = self._env()
        raw_token = env.get("TELEGRAM_BOT_TOKEN")
        token = raw_token.strip() if isinstance(raw_token, str) else ""
        if not token:
            raise BusinessRuleError("TELEGRAM_BOT_TOKEN is not configured")
        settings = self.get_settings()
        chat_id = settings.chat_id or str(env.get("TELEGRAM_CHAT_ID", "")).strip()
        if not chat_id:
            raise BusinessRuleError("Telegram chat_id is not configured")
        try:
            notifier = TelegramOwnerNotifier(bot_token=token, chat_id=chat_id)
        except ValueError as exc:
            raise BusinessRuleError(str(exc)) from None
        return notifier.notify(
            OwnerNotification(
                event_type="APPROVED",
                task_id="ADMIN-TEST",
                repository="builacviet/agent-workflow",
                summary="Test notification from Agent Workflow Admin API",
            )
        )


def _parse_log_json_line(raw_line: str) -> LogEntry | None:
    try:
        data = json.loads(raw_line)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    ts = str(data.get("ts") or data.get("timestamp") or "-")
    level = str(data.get("level") or "INFO").upper()
    phase = str(data.get("phase") or "-")
    event = str(data.get("event") or "-")
    message = str(data.get("message") or "")
    return LogEntry(
        ts=sanitize_log_text(ts, max_length=64) or "-",
        level=sanitize_log_text(level, max_length=16) or "INFO",
        phase=sanitize_log_text(phase, max_length=32) or "-",
        event=sanitize_log_text(event, max_length=64) or "-",
        message=sanitize_log_text(message, max_length=500),
    )


class TaskLogReader:
    """Read task-scoped structured logs from Loki with controller.jsonl fallback."""

    def __init__(
        self,
        *,
        loki_url: str | None = None,
        controller_log_path: Path | None = None,
        timeout: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._loki_url = loki_url.rstrip("/") if loki_url else None
        self._controller_log_path = controller_log_path
        self._timeout = timeout
        self._transport = transport

    def read_task_logs(self, task_id: str, *, limit: int = 100) -> list[LogEntry]:
        if not _TASK_ID_RE.fullmatch(task_id):
            raise BusinessRuleError("invalid task_id format")
        if self._loki_url:
            loki_entries = self._query_loki(task_id, limit=limit)
            if loki_entries:
                return loki_entries
        return self._read_jsonl_fallback(task_id, limit=limit)

    def _query_loki(self, task_id: str, *, limit: int) -> list[LogEntry] | None:
        query = f'{{job=~"agent-workflow.*"}} | json | task_id="{task_id}"'
        url = f"{self._loki_url}/loki/api/v1/query_range"
        now_ns = int(time() * 1_000_000_000)
        start_ns = max(0, now_ns - 7 * 24 * 60 * 60 * 1_000_000_000)
        try:
            with httpx.Client(
                timeout=self._timeout,
                follow_redirects=False,
                trust_env=False,
                transport=self._transport,
            ) as client:
                response = client.get(
                    url,
                    params={
                        "query": query,
                        "limit": str(limit),
                        "direction": "BACKWARD",
                        "start": str(start_ns),
                        "end": str(now_ns),
                    },
                )
            if response.status_code != 200:
                return None
            payload = response.json()
        except (httpx.HTTPError, ValueError):
            return None

        results = payload.get("data", {}).get("result", [])
        if not isinstance(results, list):
            return None
        dated: list[tuple[int, LogEntry]] = []
        for stream in results:
            values = stream.get("values", []) if isinstance(stream, dict) else []
            for item in values:
                if (
                    isinstance(item, list)
                    and len(item) >= 2
                    and isinstance(item[1], str)
                ):
                    parsed = _parse_log_json_line(item[1])
                    if parsed is not None:
                        try:
                            ts_ns = int(item[0])
                        except (TypeError, ValueError):
                            ts_ns = 0
                        dated.append((ts_ns, parsed))
        dated.sort(key=lambda pair: pair[0])
        return [entry for _, entry in dated[-limit:]]

    def _read_jsonl_fallback(self, task_id: str, *, limit: int) -> list[LogEntry]:
        path = self._controller_log_path
        if path is None or not path.is_file():
            return []
        entries: list[LogEntry] = []
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        raw = json.loads(stripped)
                    except ValueError:
                        continue
                    if not isinstance(raw, dict) or raw.get("task_id") != task_id:
                        continue
                    parsed = _parse_log_json_line(stripped)
                    if parsed is not None:
                        entries.append(parsed)
        except OSError:
            return []
        return entries[-limit:]


class PostgresWebApiBackend:
    """PostgreSQL-backed operations consumed by the Web Admin API."""

    def __init__(
        self,
        factory: PostgresFactory,
        *,
        telegram_store: TelegramSettingsStore,
        log_reader: TaskLogReader,
    ) -> None:
        self._factory = factory
        self._telegram_store = telegram_store
        self._log_reader = log_reader

    def close(self) -> None:
        self._factory.close()

    def list_tasks(
        self,
        *,
        status: str | None = None,
        repository: str | None = None,
    ) -> tuple[TaskSummary, ...]:
        with self._factory.get_scoped_session() as session:
            tasks = ListTasksUseCase(PostgresTaskBacklogReader(session)).execute(
                ListTasksInput(status=status, include_terminal=True)
            )
        if repository:
            return tuple(item for item in tasks if item.repository == repository)
        return tasks

    def get_task_detail(self, task_id: str) -> TaskDetail | None:
        with self._factory.get_scoped_session() as session:
            return _read_task_detail(session, task_id)

    def create_task(self, request: CreateTaskInput) -> TaskSummary:
        with self._factory.get_scoped_session() as session:
            use_case = CreateTaskUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresTaskBacklogRepository(session),
                clock=time,
                agent_config_reader=PostgresDynamicConfigReader(session),
            )
            return use_case.execute(request)

    def update_task(self, request: UpdateTaskInput) -> TaskSummary:
        with self._factory.get_scoped_session() as session:
            use_case = UpdateTaskUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresTaskBacklogRepository(session),
                clock=time,
                agent_config_reader=PostgresDynamicConfigReader(session),
            )
            return use_case.execute(request)

    def reopen_task(self, request: ReopenBlockedTaskInput) -> TaskSummary:
        with self._factory.get_scoped_session() as session:
            use_case = ReopenBlockedTaskUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresTaskBacklogRepository(session),
                clock=time,
            )
            return use_case.execute(request)

    def resume_task(self, task_id: str, request: ResumeTaskInput) -> TaskSummary:
        with self._factory.get_scoped_session() as session:
            use_case = ResumeTaskUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresTaskBacklogRepository(session),
                clock=time,
            )
            return use_case.execute(
                ResumeTaskInput(
                    task_id=task_id,
                    resume_mode=request.resume_mode,
                    reason=request.reason,
                    add_allowed_write_paths=request.add_allowed_write_paths,
                    phase_assignments=request.phase_assignments,
                    owner_confirmed_protected_paths=request.owner_confirmed_protected_paths,
                    owner_confirmed_extra_review=request.owner_confirmed_extra_review,
                )
            )

    def get_dynamic_config(self) -> DynamicConfigSnapshot:
        with self._factory.get_scoped_session() as session:
            return GetDynamicConfigUseCase(
                PostgresDynamicConfigReader(session)
            ).execute()

    def upsert_agent(self, request: UpsertAgentConfigInput) -> AgentConfig:
        with self._factory.get_scoped_session() as session:
            use_case = UpsertAgentConfigUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresDynamicConfigRepository(session),
                clock=time,
            )
            return use_case.execute(request)

    def delete_agent(self, agent_id: str) -> bool:
        with self._factory.get_scoped_session() as session:
            use_case = DeleteAgentConfigUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresDynamicConfigRepository(session),
            )
            return use_case.execute(agent_id)

    def upsert_role_routing(self, request: UpsertRoleRoutingInput) -> RoleRoutingConfig:
        with self._factory.get_scoped_session() as session:
            use_case = UpsertRoleRoutingUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresDynamicConfigRepository(session),
                clock=time,
            )
            return use_case.execute(request)

    @contextmanager
    def upsert_runtime_model_use_case(self) -> Iterator[UpsertRuntimeModelUseCase]:
        with self._factory.get_scoped_session() as session:
            yield UpsertRuntimeModelUseCase(
                SqlAlchemyUnitOfWork(session),
                PostgresDynamicConfigRepository(session),
                clock=time,
            )

    @contextmanager
    def delete_runtime_model_use_case(self) -> Iterator[DeleteRuntimeModelUseCase]:
        with self._factory.get_scoped_session() as session:
            yield DeleteRuntimeModelUseCase(
                SqlAlchemyUnitOfWork(session), PostgresDynamicConfigRepository(session)
            )

    def upsert_routing_matrix(self, config: RoutingMatrixConfig) -> RoutingMatrixConfig:
        with self._factory.get_scoped_session() as session:
            uow = SqlAlchemyUnitOfWork(session)
            repository = PostgresDynamicConfigRepository(session)
            with uow:
                stored = repository.upsert_routing_matrix(config, time())
                uow.commit()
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
        with self._factory.get_scoped_session() as session:
            uow = SqlAlchemyUnitOfWork(session)
            repository = PostgresDynamicConfigRepository(session)
            with uow:
                deleted = repository.delete_routing_matrix(
                    role=role,
                    phase=phase,
                    worker_profile=worker_profile,
                    task_tier=task_tier,
                    preferred_model=preferred_model,
                )
                uow.commit()
            return deleted

    def get_telegram_settings(self) -> TelegramSettings:
        return self._telegram_store.get_settings()

    def update_telegram_settings(
        self,
        *,
        enabled: bool,
        chat_id: str,
        events: tuple[str, ...] | list[str],
    ) -> TelegramSettings:
        return self._telegram_store.update_settings(
            enabled=enabled,
            chat_id=chat_id,
            events=events,
        )

    def send_telegram_test(self) -> NotificationResult:
        return self._telegram_store.send_test()

    def list_task_events(
        self, *, since_event_id: int = 0, limit: int = 50
    ) -> tuple[TaskEventItem, ...]:
        with self._factory.get_scoped_session() as session:
            return _read_task_events(
                session, since_event_id=since_event_id, limit=limit
            )

    def read_task_logs(self, task_id: str, *, limit: int = 100) -> list[LogEntry]:
        return self._log_reader.read_task_logs(task_id, limit=limit)


def load_agent_catalog_from_env(
    environ: Mapping[str, str] | None = None,
) -> tuple[dict[str, object], ...] | None:
    """Load the read-only YAML agent catalog when configured via env var.

    Returns None only when neither AGENT_WORKFLOW_CONFIG nor CONTROLLER_CONFIG_PATH
    is set. Fails closed with ConfigurationError if an explicitly configured path
    does not exist or cannot be parsed.
    """
    source = environ if environ is not None else os.environ
    raw_path = (
        source.get("AGENT_WORKFLOW_CONFIG")
        or source.get("CONTROLLER_CONFIG_PATH")
        or ""
    ).strip()
    if not raw_path:
        return None
    config_path = Path(raw_path)
    if not config_path.is_file():
        raise ConfigurationError(f"configured YAML catalog file not found: {raw_path}")
    parsed = load_yaml(config_path.read_text(encoding="utf-8"))
    raw_agents = parsed.get("agents")
    if not isinstance(raw_agents, (list, tuple)):
        return ()
    catalog: list[dict[str, object]] = []
    for entry in raw_agents:
        if not isinstance(entry, Mapping) or not entry.get("id"):
            continue
        allowed_models = entry.get("allowed_models")
        allowed_providers = entry.get("allowed_providers")
        catalog.append(
            {
                "id": str(entry["id"]),
                "runtime": str(entry.get("runtime") or ""),
                "provider": str(entry.get("provider") or ""),
                "allowed_models": (
                    list(allowed_models)
                    if isinstance(allowed_models, (list, tuple))
                    else []
                ),
                "allowed_providers": (
                    list(allowed_providers)
                    if isinstance(allowed_providers, (list, tuple))
                    else []
                ),
            }
        )
    return tuple(catalog)


@contextmanager
def web_api_backend_scope(
    app_config: AppConfig,
    *,
    environ: Mapping[str, str] | None = None,
) -> Iterator[PostgresWebApiBackend]:
    """Build and cleanly close the PostgreSQL-backed Web Admin API backend."""
    env = os.environ if environ is None else environ
    settings_path = Path(
        env.get("ADMIN_TELEGRAM_SETTINGS_PATH") or _DEFAULT_TELEGRAM_SETTINGS_PATH
    )
    loki_url = env.get("LOKI_URL") or None
    scratch_dir = env.get("WFC_SCRATCH_DIR")
    default_log_path = (
        Path(scratch_dir) / "logs" / "controller.jsonl"
        if scratch_dir
        else Path(_DEFAULT_CONTROLLER_LOG_PATH)
    )
    controller_log_path = Path(env.get("CONTROLLER_LOG_PATH") or str(default_log_path))
    factory = PostgresFactory.open(app_config)
    backend = PostgresWebApiBackend(
        factory,
        telegram_store=TelegramSettingsStore(settings_path, environ=env),
        log_reader=TaskLogReader(
            loki_url=loki_url,
            controller_log_path=controller_log_path,
        ),
    )
    try:
        yield backend
    finally:
        backend.close()
