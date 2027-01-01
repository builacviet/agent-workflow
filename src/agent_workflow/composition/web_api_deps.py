"""Layer: Composition
Responsibility: Assemble scoped PostgreSQL, dynamic config, Telegram, and log-stream dependencies for the Web Admin API.
Dependencies: Application use cases, PostgreSQL readers/repositories/UoW, Telegram notifier, log reader, and AppConfig.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import time

from agent_workflow.app_config import AppConfig
from agent_workflow.application.notifications import (
    NotificationResult,
    OwnerNotification,
)
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextUseCase,
)
from agent_workflow.application.review.use_cases.get_review_result import (
    GetReviewResultUseCase,
)
from agent_workflow.application.runtime.dynamic_config_dtos import (
    DynamicConfigSnapshot,
    UpsertAgentConfigInput,
)
from agent_workflow.application.runtime.use_cases.dynamic_config import (
    DeleteAgentConfigUseCase,
    DeleteRuntimeModelUseCase,
    GetDynamicConfigUseCase,
    UpsertAgentConfigUseCase,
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
    RoutingMatrixConfig,
)
from agent_workflow.infrastructure.config.yaml_loader import (
    ConfigurationError,
    load_yaml,
)
from agent_workflow.infrastructure.database.readers.dynamic_config_reader import (
    PostgresDynamicConfigReader,
)
from agent_workflow.infrastructure.database.readers.task_backlog_reader import (
    PostgresTaskBacklogReader,
)
from agent_workflow.infrastructure.database.readers.task_snapshot_reader import (
    CISummary as CISummary,
)
from agent_workflow.infrastructure.database.readers.task_snapshot_reader import (
    DispatchBannerDetail as DispatchBannerDetail,
)
from agent_workflow.infrastructure.database.readers.task_snapshot_reader import (
    TaskDetail,
    TaskEventItem,
    TaskSnapshotReader,
    TaskSnapshotReviewReader,
)
from agent_workflow.infrastructure.database.repositories.dynamic_config_repository import (
    PostgresDynamicConfigRepository,
)
from agent_workflow.infrastructure.database.repositories.task_backlog_repository import (
    PostgresTaskBacklogRepository,
)
from agent_workflow.infrastructure.database.session_factory import PostgresFactory
from agent_workflow.infrastructure.database.unit_of_work import SqlAlchemyUnitOfWork
from agent_workflow.infrastructure.logging.task_log_reader import (
    LogEntry,
    TaskLogReader,
)
from agent_workflow.infrastructure.notifications.telegram import (
    TelegramOwnerNotifier,
    _validate_chat_id,
)

_VALID_TELEGRAM_EVENTS = ("APPROVED", "ESCALATED", "BLOCKED")
_DEFAULT_TELEGRAM_SETTINGS_PATH = "/tmp/admin-telegram-settings.json"
_DEFAULT_CONTROLLER_LOG_PATH = "/var/log/agent-workflow/logs/controller.jsonl"


@dataclass(frozen=True)
class TelegramSettings:
    enabled: bool
    chat_id: str
    events: tuple[str, ...]
    bot_token_status: str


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
            return TaskSnapshotReader(
                session,
                GetReviewResultUseCase(
                    GetReviewContextUseCase(TaskSnapshotReviewReader(session))
                ),
            ).read(task_id)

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
            return TaskSnapshotReader(session).read_events(
                since_event_id=since_event_id, limit=limit
            )

    def read_task_logs(
        self, task_id: str, *, limit: int = 100, since_ns: int | None = None
    ) -> list[LogEntry]:
        with self._factory.get_scoped_session() as session:
            detail = TaskSnapshotReader(session).read_lifecycle(task_id)
        if detail is None:
            raise BusinessRuleError("unknown task")
        return self._log_reader.read_task_logs(
            task_id,
            limit=limit,
            since_ns=since_ns,
            created_at=detail.created_at,
            updated_at=detail.updated_at,
            status=detail.status,
        )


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
