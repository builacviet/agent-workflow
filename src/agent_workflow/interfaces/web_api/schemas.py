"""Layer: Interfaces/WebAPI
Responsibility: Define Pydantic request schemas and JSON serialization helpers for Web Admin API.
Dependencies: Pydantic and Application DTOs/Domain models.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    model_validator,
)

from agent_workflow.application.runtime.dynamic_config_dtos import (
    UpsertAgentConfigInput,
    UpsertRoleRoutingInput,
    UpsertRuntimeModelInput,
)
from agent_workflow.application.task.backlog_dtos import (
    UNSET,
    CreateTaskInput,
    TaskSummary,
    UpdateTaskInput,
)
from agent_workflow.contracts.error_codes import (
    ERROR_CATALOG,
    ErrorSpec,
    WorkflowErrorCode,
    classify_error_detail,
)
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RoleRoutingConfig,
    RoutingMatrixConfig,
    RuntimeModelConfig,
    validate_routing_matrix_config,
    validate_runtime_model_config,
)
from agent_workflow.observability.redaction import sanitize_log_text

_ERROR_INFO_STATUSES = frozenset({"BLOCKED", "PRE_PUBLISH_BLOCKED", "ESCALATED"})
_EVENT_ERROR_CODES = frozenset(
    {
        WorkflowErrorCode.CI_REPAIR_LIMIT_EXCEEDED.value,
        WorkflowErrorCode.REVIEW_ROUNDS_EXHAUSTED.value,
    }
)


class CreateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=500)
    description: str = Field(min_length=1, max_length=20000)
    acceptance_criteria: list[str]
    definition_of_done: str = Field(max_length=10000)
    repository: str = Field(min_length=1, max_length=200)
    requested_effort: str = Field(min_length=1, max_length=32)
    risk_level: str = Field(min_length=1, max_length=32)
    require_verified_effort: StrictBool = True
    context_paths: list[str]
    allowed_write_paths: list[str] | None = None
    parent_task_id: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    priority: int = 100
    branch: str | None = None
    base_sha: str | None = None
    authorize: StrictBool = False
    allow_protected_paths: StrictBool = False
    phase_assignments: dict[str, dict[str, Any]] | None = None

    def to_use_case_input(self) -> CreateTaskInput:
        return CreateTaskInput(
            task_id=self.task_id,
            title=self.title,
            description=self.description,
            acceptance_criteria=tuple(self.acceptance_criteria),
            definition_of_done=self.definition_of_done,
            repository=self.repository,
            requested_effort=self.requested_effort,
            risk_level=self.risk_level,
            require_verified_effort=self.require_verified_effort,
            context_paths=tuple(self.context_paths),
            allowed_write_paths=(
                None
                if self.allowed_write_paths is None
                else tuple(self.allowed_write_paths)
            ),
            parent_task_id=self.parent_task_id,
            depends_on=tuple(self.depends_on),
            priority=self.priority,
            branch=self.branch,
            base_sha=self.base_sha,
            authorize=self.authorize,
            allow_protected_paths=self.allow_protected_paths,
            phase_assignments=self.phase_assignments,
        )


class UpdateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    description: str | None = None
    acceptance_criteria: list[str] | None = None
    definition_of_done: str | None = None
    requested_effort: str | None = None
    risk_level: str | None = None
    context_paths: list[str] | None = None
    allowed_write_paths: list[str] | None = None
    parent_task_id: str | None = None
    depends_on: list[str] | None = None
    priority: int | None = None
    branch: str | None = None
    base_sha: str | None = None
    authorize: StrictBool = False
    allow_protected_paths: StrictBool = False
    phase_assignments: dict[str, dict[str, Any]] | None = None

    def to_use_case_input(
        self, task_id: str, *, force_authorize: bool = False
    ) -> UpdateTaskInput:
        fields = self.model_fields_set
        return UpdateTaskInput(
            task_id=task_id,
            title=self.title if "title" in fields else UNSET,
            description=self.description if "description" in fields else UNSET,
            acceptance_criteria=(
                tuple(self.acceptance_criteria)
                if "acceptance_criteria" in fields
                and self.acceptance_criteria is not None
                else (None if "acceptance_criteria" in fields else UNSET)
            ),
            definition_of_done=(
                self.definition_of_done if "definition_of_done" in fields else UNSET
            ),
            requested_effort=(
                self.requested_effort if "requested_effort" in fields else UNSET
            ),
            risk_level=self.risk_level if "risk_level" in fields else UNSET,
            context_paths=(
                tuple(self.context_paths)
                if "context_paths" in fields and self.context_paths is not None
                else (None if "context_paths" in fields else UNSET)
            ),
            allowed_write_paths=(
                tuple(self.allowed_write_paths)
                if "allowed_write_paths" in fields
                and self.allowed_write_paths is not None
                else (None if "allowed_write_paths" in fields else UNSET)
            ),
            parent_task_id=(
                self.parent_task_id if "parent_task_id" in fields else UNSET
            ),
            depends_on=(
                tuple(self.depends_on)
                if "depends_on" in fields and self.depends_on is not None
                else (None if "depends_on" in fields else UNSET)
            ),
            priority=self.priority if "priority" in fields else UNSET,
            branch=self.branch if "branch" in fields else UNSET,
            base_sha=self.base_sha if "base_sha" in fields else UNSET,
            authorize=True if force_authorize else self.authorize,
            allow_protected_paths=self.allow_protected_paths,
            phase_assignments=(
                self.phase_assignments if "phase_assignments" in fields else UNSET
            ),
        )


class ReopenTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)


class ResumeTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resume_mode: str = Field(min_length=1, max_length=32)
    reason: str = Field(min_length=1, max_length=500)
    add_allowed_write_paths: list[str] = Field(default_factory=list, max_length=100)
    phase_assignments: dict[str, dict[str, str | None]] | None = None
    owner_confirmed_protected_paths: StrictBool = False
    owner_confirmed_extra_review: StrictBool = False


class UpsertAgentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1, max_length=128)
    runtime: str = Field(min_length=1, max_length=64)
    provider: str = Field(min_length=1, max_length=64)
    default_model: str = Field(min_length=1, max_length=128)
    allowed_models: list[str] = Field(default_factory=list, max_length=64)
    default_effort: str | None = None
    enabled: StrictBool = True

    def to_use_case_input(self) -> UpsertAgentConfigInput:
        return UpsertAgentConfigInput(
            agent_id=self.agent_id,
            runtime=self.runtime,
            provider=self.provider,
            default_model=self.default_model,
            allowed_models=tuple(self.allowed_models),
            default_effort=self.default_effort,
            enabled=self.enabled,
        )


class UpsertRoleRoutingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str = Field(min_length=1, max_length=64)
    phase: str = Field(min_length=1, max_length=64)
    default_agent: str = Field(min_length=1, max_length=128)

    def to_use_case_input(self) -> UpsertRoleRoutingInput:
        return UpsertRoleRoutingInput(
            role=self.role,
            phase=self.phase,
            default_agent=self.default_agent,
        )


class UpsertRoutingMatrixRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str = Field(min_length=1, max_length=100)
    phase: str = Field(min_length=1, max_length=100)
    worker_profile: str = Field(min_length=1, max_length=100)
    task_tier: Literal["fast", "standard", "strict"]
    preferred_model: str = Field(min_length=1, max_length=200)
    preferred_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    priority: StrictInt = Field(ge=0)
    quota_bucket: str = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _validate_domain_invariants(self) -> UpsertRoutingMatrixRequest:
        try:
            validate_routing_matrix_config(
                role=self.role,
                phase=self.phase,
                worker_profile=self.worker_profile,
                task_tier=self.task_tier,
                preferred_model=self.preferred_model,
                preferred_effort=self.preferred_effort,
                priority=self.priority,
                quota_bucket=self.quota_bucket,
            )
        except BusinessRuleError as exc:
            raise ValueError(str(exc)) from None
        return self

    def to_domain(self) -> RoutingMatrixConfig:
        return validate_routing_matrix_config(
            role=self.role,
            phase=self.phase,
            worker_profile=self.worker_profile,
            task_tier=self.task_tier,
            preferred_model=self.preferred_model,
            preferred_effort=self.preferred_effort,
            priority=self.priority,
            quota_bucket=self.quota_bucket,
        )


class DeleteRoutingMatrixRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str = Field(min_length=1, max_length=100)
    phase: str = Field(min_length=1, max_length=100)
    worker_profile: str = Field(min_length=1, max_length=100)
    task_tier: Literal["fast", "standard", "strict"]
    preferred_model: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _validate_domain_invariants(self) -> DeleteRoutingMatrixRequest:
        try:
            validate_routing_matrix_config(
                role=self.role,
                phase=self.phase,
                worker_profile=self.worker_profile,
                task_tier=self.task_tier,
                preferred_model=self.preferred_model,
                preferred_effort=None,
                priority=0,
                quota_bucket="default",
            )
        except BusinessRuleError as exc:
            raise ValueError(str(exc)) from None
        return self


class UpdateTelegramSettingsRequest(BaseModel):
    """Non-secret Telegram configuration; rejects any token fields via extra='forbid'."""

    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool
    chat_id: str = Field(default="", max_length=128)
    events: list[str] = Field(
        default_factory=lambda: ["APPROVED", "ESCALATED", "BLOCKED"]
    )


def serialize_task_summary(summary: TaskSummary) -> dict[str, Any]:
    return {
        "task_id": summary.task_id,
        "title": summary.title,
        "status": summary.status.value,
        "repository": summary.repository,
        "branch": summary.branch,
        "base_sha": summary.base_sha,
        "requested_effort": summary.requested_effort,
        "risk_level": summary.risk_level,
        "priority": summary.priority,
        "parent_task_id": summary.parent_task_id,
        "depends_on": list(summary.depends_on),
        "dependencies_met": summary.dependencies_met,
        "allowed_write_paths": list(summary.allowed_write_paths),
        "suggested_missing_paths": list(summary.suggested_missing_paths),
        "suggested_missing_source_paths": list(
            getattr(summary, "suggested_missing_source_paths", ())
        ),
        "suggested_missing_test_paths": list(
            getattr(summary, "suggested_missing_test_paths", ())
        ),
        "auto_added_test_paths": list(getattr(summary, "auto_added_test_paths", ())),
        "protected_paths_warning": list(summary.protected_paths_warning),
        "created_at": summary.created_at,
        "updated_at": summary.updated_at,
        "phase_assignments": {
            phase: {
                "agent": assignment.agent,
                "model": assignment.model,
                "effort": assignment.effort,
            }
            for phase, assignment in summary.phase_assignments.items()
        },
    }


def _resolve_error_spec(
    detail: Any,
    *,
    task_events: Sequence[Any] = (),
    raw_detail: str = "",
) -> ErrorSpec:
    latest_dispatch = getattr(detail, "latest_dispatch", None)
    raw_error_code = (
        getattr(latest_dispatch, "error_code", None)
        if latest_dispatch is not None
        else None
    )
    if isinstance(raw_error_code, str) and raw_error_code.strip():
        try:
            code = WorkflowErrorCode(raw_error_code.strip())
            return ERROR_CATALOG[code]
        except ValueError:
            pass

    task_id = getattr(detail, "task_id", None)
    for event in reversed(task_events):
        if task_id is not None and getattr(event, "task_id", None) != task_id:
            continue
        action = getattr(event, "action", None)
        if isinstance(action, str) and action in _EVENT_ERROR_CODES:
            return ERROR_CATALOG[WorkflowErrorCode(action)]

    status = str(getattr(detail, "status", "") or "").strip().upper()
    completed_rounds = getattr(detail, "completed_review_rounds", 0) or 0
    max_rounds = getattr(detail, "max_review_rounds", 0) or 0
    if status == "ESCALATED" and max_rounds > 0 and completed_rounds >= max_rounds:
        return ERROR_CATALOG[WorkflowErrorCode.REVIEW_ROUNDS_EXHAUSTED]

    return classify_error_detail(raw_detail)


def build_error_info(
    detail: Any,
    *,
    task_events: Sequence[Any] = (),
) -> dict[str, Any] | None:
    """Build structured error_info for BLOCKED/PRE_PUBLISH_BLOCKED/ESCALATED tasks."""
    status = str(getattr(detail, "status", "") or "").strip().upper()
    if status not in _ERROR_INFO_STATUSES:
        return None
    latest_dispatch = getattr(detail, "latest_dispatch", None)
    raw_detail = (
        str(getattr(latest_dispatch, "detail", "") or "")
        if latest_dispatch is not None
        else ""
    )
    sanitized_detail = (
        sanitize_log_text(raw_detail, max_length=1000) if raw_detail else ""
    )
    spec = _resolve_error_spec(
        detail,
        task_events=task_events,
        raw_detail=sanitized_detail,
    )
    return {
        "code": spec.code.value,
        "category": spec.category,
        "title": spec.title,
        "description": spec.description,
        "recommended_action": spec.recommended_action,
        "raw_detail": sanitized_detail or None,
    }


def serialize_task_detail(
    detail: Any,
    *,
    task_events: Sequence[Any] = (),
) -> dict[str, Any]:
    data = asdict(detail)
    data["acceptance_criteria"] = list(detail.acceptance_criteria)
    data["depends_on"] = list(detail.depends_on)
    data["context_paths"] = list(detail.context_paths)
    data["allowed_write_paths"] = list(detail.allowed_write_paths)
    data["error_info"] = build_error_info(detail, task_events=task_events)
    return data


def serialize_agent(agent: AgentConfig) -> dict[str, Any]:
    return {
        "agent_id": agent.agent_id,
        "runtime": agent.runtime,
        "provider": agent.provider,
        "default_model": agent.default_model,
        "default_effort": agent.default_effort,
        "allowed_models": list(agent.allowed_models),
        "enabled": agent.enabled,
        "updated_at": agent.updated_at,
    }


def serialize_role_routing(routing: RoleRoutingConfig) -> dict[str, Any]:
    return {
        "role": routing.role,
        "phase": routing.phase,
        "default_agent": routing.default_agent,
        "updated_at": routing.updated_at,
    }


def serialize_routing_matrix(entry: RoutingMatrixConfig) -> dict[str, Any]:
    return {
        "role": entry.role,
        "phase": entry.phase,
        "worker_profile": entry.worker_profile,
        "task_tier": entry.task_tier,
        "preferred_model": entry.preferred_model,
        "preferred_effort": entry.preferred_effort,
        "priority": entry.priority,
        "quota_bucket": entry.quota_bucket,
        "updated_at": entry.updated_at,
    }


def serialize_telegram_settings(settings: Any) -> dict[str, Any]:
    return {
        "enabled": bool(settings.enabled),
        "chat_id": str(settings.chat_id),
        "events": list(settings.events),
        "bot_token_status": str(settings.bot_token_status),
    }


class UpsertRuntimeModelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runtime: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=200)
    provider: str = Field(min_length=1, max_length=100)
    quota_bucket: str = Field(min_length=1, max_length=100)
    supported_efforts: list[Literal["low", "medium", "high", "xhigh", "max"]] = Field(
        max_length=5
    )
    enabled: StrictBool = True

    @model_validator(mode="after")
    def _validate_domain_invariants(self) -> UpsertRuntimeModelRequest:
        try:
            validate_runtime_model_config(**self.model_dump())
        except BusinessRuleError as exc:
            raise ValueError(str(exc)) from None
        return self

    def to_use_case_input(self) -> UpsertRuntimeModelInput:
        return UpsertRuntimeModelInput(
            runtime=self.runtime,
            model=self.model,
            provider=self.provider,
            quota_bucket=self.quota_bucket,
            supported_efforts=tuple(self.supported_efforts),
            enabled=self.enabled,
        )


class DeleteRuntimeModelRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    runtime: str = Field(min_length=1, max_length=100)
    model: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _validate_domain_invariants(self) -> DeleteRuntimeModelRequest:
        try:
            validate_runtime_model_config(
                runtime=self.runtime,
                model=self.model,
                provider="default",
                quota_bucket="default",
                supported_efforts=(),
            )
        except BusinessRuleError as exc:
            raise ValueError(str(exc)) from None
        return self


def serialize_runtime_model(entry: RuntimeModelConfig) -> dict[str, Any]:
    return {
        "runtime": entry.runtime,
        "model": entry.model,
        "provider": entry.provider,
        "quota_bucket": entry.quota_bucket,
        "supported_efforts": list(entry.supported_efforts),
        "enabled": entry.enabled,
        "updated_at": entry.updated_at,
    }
