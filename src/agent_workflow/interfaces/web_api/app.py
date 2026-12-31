"""Layer: Interfaces/WebAPI
Responsibility: Define the Starlette HTTP/SSE application and route handlers for Web Admin API.
Dependencies: Starlette, Pydantic schemas, Basic Auth middleware, SSE streamers, and Application/Domain errors.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from contextlib import AbstractContextManager
from typing import Any, Protocol

from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from agent_workflow.application.exceptions import (
    CorruptedPersistenceDataError,
    InvalidApplicationRequestError,
    PersistenceUnavailableError,
)
from agent_workflow.application.notifications import NotificationResult
from agent_workflow.application.runtime.dynamic_config_dtos import (
    DynamicConfigSnapshot,
    UpsertAgentConfigInput,
    UpsertRoleRoutingInput,
)
from agent_workflow.application.runtime.use_cases.dynamic_config import (
    DeleteRuntimeModelUseCase,
    UpsertRuntimeModelUseCase,
)
from agent_workflow.application.task.backlog_dtos import (
    CreateTaskInput,
    ReopenBlockedTaskInput,
    ResumeTaskInput,
    TaskSummary,
    UpdateTaskInput,
)
from agent_workflow.domain.exceptions import BusinessRuleError, DomainError
from agent_workflow.domain.runtime.dynamic_config import (
    AgentConfig,
    RoleRoutingConfig,
    RoutingMatrixConfig,
)
from agent_workflow.interfaces.web_api.auth import AdminBasicAuthMiddleware
from agent_workflow.interfaces.web_api.phases import aggregate_phase_telemetry
from agent_workflow.interfaces.web_api.schemas import (
    CreateTaskRequest,
    DeleteRoutingMatrixRequest,
    DeleteRuntimeModelRequest,
    ReopenTaskRequest,
    ResumeTaskRequest,
    UpdateTaskRequest,
    UpdateTelegramSettingsRequest,
    UpsertAgentRequest,
    UpsertRoleRoutingRequest,
    UpsertRoutingMatrixRequest,
    UpsertRuntimeModelRequest,
    serialize_agent,
    serialize_role_routing,
    serialize_routing_matrix,
    serialize_runtime_model,
    serialize_task_detail,
    serialize_task_summary,
    serialize_telegram_settings,
)
from agent_workflow.interfaces.web_api.sse import (
    stream_task_events,
    stream_task_logs,
)
from agent_workflow.observability.redaction import sanitize_log_text

_LOGGER = logging.getLogger(__name__)
_MAX_BODY_BYTES = 1024 * 1024  # 1 MiB
_PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
_METRICS_BODY = (
    "# HELP agent_workflow_service_up Whether the service is up (1 = up).\n"
    "# TYPE agent_workflow_service_up gauge\n"
    'agent_workflow_service_up{service="admin-api"} 1\n'
)


class IWebApiBackend(Protocol):
    def list_tasks(
        self,
        *,
        status: str | None = None,
        repository: str | None = None,
    ) -> tuple[TaskSummary, ...]: ...

    def get_task_detail(self, task_id: str) -> Any | None: ...

    def create_task(self, request: CreateTaskInput) -> TaskSummary: ...

    def update_task(self, request: UpdateTaskInput) -> TaskSummary: ...

    def reopen_task(self, request: ReopenBlockedTaskInput) -> TaskSummary: ...

    def resume_task(self, task_id: str, request: ResumeTaskInput) -> TaskSummary: ...

    def get_dynamic_config(self) -> DynamicConfigSnapshot: ...

    def upsert_agent(self, request: UpsertAgentConfigInput) -> AgentConfig: ...

    def delete_agent(self, agent_id: str) -> bool: ...

    def upsert_role_routing(
        self, request: UpsertRoleRoutingInput
    ) -> RoleRoutingConfig: ...

    def upsert_runtime_model_use_case(
        self,
    ) -> AbstractContextManager[UpsertRuntimeModelUseCase]: ...

    def delete_runtime_model_use_case(
        self,
    ) -> AbstractContextManager[DeleteRuntimeModelUseCase]: ...

    def upsert_routing_matrix(
        self, config: RoutingMatrixConfig
    ) -> RoutingMatrixConfig: ...

    def delete_routing_matrix(
        self,
        *,
        role: str,
        phase: str,
        worker_profile: str,
        task_tier: str,
        preferred_model: str,
    ) -> bool: ...

    def get_telegram_settings(self) -> Any: ...

    def update_telegram_settings(
        self,
        *,
        enabled: bool,
        chat_id: str,
        events: tuple[str, ...] | list[str],
    ) -> Any: ...

    def send_telegram_test(self) -> NotificationResult: ...

    def list_task_events(
        self, *, since_event_id: int = 0, limit: int = 50
    ) -> tuple[Any, ...]: ...

    def read_task_logs(self, task_id: str, *, limit: int = 100) -> list[Any]: ...


def _json_error(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(
        {"detail": sanitize_log_text(detail, max_length=500)},
        status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


def _map_domain_error(exc: DomainError) -> JSONResponse:
    message = str(exc)
    lowered = message.lower()
    if "unknown task" in lowered:
        return _json_error(404, message)
    if any(
        marker in lowered
        for marker in (
            "already exists",
            "only draft",
            "cannot reopen",
            "has no blocked",
            "active dispatch",
        )
    ):
        return _json_error(409, message)
    return _json_error(422, message)


async def _parse_json_body(
    request: Request, *, allow_empty: bool = False
) -> dict[str, Any]:
    raw = await request.body()
    if len(raw) > _MAX_BODY_BYTES:
        raise InvalidApplicationRequestError("request body too large")
    if not raw.strip():
        if allow_empty:
            return {}
        raise InvalidApplicationRequestError("JSON request body is required")
    try:
        parsed = json.loads(raw)
    except ValueError:
        raise InvalidApplicationRequestError("invalid JSON payload") from None
    if not isinstance(parsed, dict):
        raise InvalidApplicationRequestError("JSON object payload is required")
    return parsed


def _handle_exception(exc: Exception) -> JSONResponse:
    if isinstance(exc, ValidationError):
        return _json_error(400, f"validation error: {exc.errors()[0]['msg']}")
    if isinstance(exc, InvalidApplicationRequestError):
        return _json_error(400, str(exc))
    if isinstance(exc, (BusinessRuleError, DomainError)):
        return _map_domain_error(exc)
    if isinstance(exc, (CorruptedPersistenceDataError, PersistenceUnavailableError)):
        return _json_error(503, "persistence unavailable")
    _LOGGER.error(
        "web_api_unhandled_error error_type=%s detail=%s",
        type(exc).__name__,
        sanitize_log_text(str(exc), max_length=300),
    )
    return _json_error(500, "internal server error")


def create_web_api_app(
    backend: IWebApiBackend,
    *,
    environ: Mapping[str, str] | None = None,
    agent_catalog: tuple[Mapping[str, Any], ...] | None = None,
    poll_interval: float = 1.0,
    max_sse_iterations: int | None = None,
) -> Starlette:
    """Create the Starlette ASGI application for the Web Admin API."""
    catalog = tuple(agent_catalog or ())
    catalog_ids = {item.get("id") for item in catalog}

    def validate_catalog_agent(agent_id: str) -> None:
        if agent_catalog is not None and agent_id not in catalog_ids:
            valid_ids = ", ".join(sorted(str(item) for item in catalog_ids)) or "(none)"
            raise InvalidApplicationRequestError(
                f"unknown YAML catalog agent_id {agent_id!r}; valid agents: {valid_ids}"
            )

    async def healthz(_request: Request) -> Response:
        return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})

    async def metrics(_request: Request) -> Response:
        return Response(
            content=_METRICS_BODY,
            media_type=_PROMETHEUS_CONTENT_TYPE,
            headers={"Cache-Control": "no-store"},
        )

    async def list_tasks(request: Request) -> Response:
        status = request.query_params.get("status") or None
        repository = request.query_params.get("repository") or None
        try:
            items = backend.list_tasks(status=status, repository=repository)
            return JSONResponse(
                {"tasks": [serialize_task_summary(item) for item in items]}
            )
        except Exception as exc:
            return _handle_exception(exc)

    async def get_task(request: Request) -> Response:
        task_id = request.path_params["task_id"]
        try:
            detail = backend.get_task_detail(task_id)
            if detail is None:
                return _json_error(404, "unknown task")
            task_events: tuple[Any, ...] = ()
            if str(getattr(detail, "status", "") or "").strip().upper() in {
                "BLOCKED",
                "PRE_PUBLISH_BLOCKED",
                "ESCALATED",
            }:
                try:
                    task_events = backend.list_task_events(since_event_id=0, limit=500)
                except (
                    CorruptedPersistenceDataError,
                    PersistenceUnavailableError,
                    OSError,
                    ValueError,
                ):
                    task_events = ()
            return JSONResponse(
                {"task": serialize_task_detail(detail, task_events=task_events)}
            )
        except Exception as exc:
            return _handle_exception(exc)

    async def get_task_phases(request: Request) -> Response:
        task_id = request.path_params["task_id"]
        try:
            detail = backend.get_task_detail(task_id)
            if detail is None:
                return _json_error(404, "unknown task")
            try:
                log_entries = backend.read_task_logs(task_id, limit=500)
            except (
                CorruptedPersistenceDataError,
                PersistenceUnavailableError,
                OSError,
                ValueError,
            ):
                log_entries = []
            return JSONResponse(
                aggregate_phase_telemetry(
                    task_id,
                    log_entries,
                    task_detail=detail,
                )
            )
        except Exception as exc:
            return _handle_exception(exc)

    async def create_task(request: Request) -> Response:
        try:
            payload = await _parse_json_body(request)
            model = CreateTaskRequest.model_validate(payload)
            summary = backend.create_task(model.to_use_case_input())
            return JSONResponse(
                {"task": serialize_task_summary(summary)},
                status_code=201,
            )
        except Exception as exc:
            return _handle_exception(exc)

    async def update_task(request: Request) -> Response:
        task_id = request.path_params["task_id"]
        try:
            payload = await _parse_json_body(request)
            model = UpdateTaskRequest.model_validate(payload)
            summary = backend.update_task(model.to_use_case_input(task_id))
            return JSONResponse({"task": serialize_task_summary(summary)})
        except Exception as exc:
            return _handle_exception(exc)

    async def authorize_task(request: Request) -> Response:
        task_id = request.path_params["task_id"]
        try:
            payload = await _parse_json_body(request, allow_empty=True)
            model = UpdateTaskRequest.model_validate(payload)
            summary = backend.update_task(
                model.to_use_case_input(task_id, force_authorize=True)
            )
            return JSONResponse({"task": serialize_task_summary(summary)})
        except Exception as exc:
            return _handle_exception(exc)

    async def reopen_task(request: Request) -> Response:
        task_id = request.path_params["task_id"]
        try:
            payload = await _parse_json_body(request)
            model = ReopenTaskRequest.model_validate(payload)
            summary = backend.reopen_task(
                ReopenBlockedTaskInput(task_id=task_id, reason=model.reason)
            )
            return JSONResponse({"task": serialize_task_summary(summary)})
        except Exception as exc:
            return _handle_exception(exc)

    async def resume_task(request: Request) -> Response:
        task_id = request.path_params["task_id"]
        try:
            payload = await _parse_json_body(request)
            model = ResumeTaskRequest.model_validate(payload)
            result = backend.resume_task(
                task_id,
                ResumeTaskInput(
                    task_id=task_id,
                    resume_mode=model.resume_mode,
                    reason=model.reason,
                    add_allowed_write_paths=tuple(model.add_allowed_write_paths),
                    phase_assignments=model.phase_assignments,
                    owner_confirmed_protected_paths=model.owner_confirmed_protected_paths,
                    owner_confirmed_extra_review=model.owner_confirmed_extra_review,
                ),
            )
            return JSONResponse({"task": serialize_task_summary(result)})
        except Exception as exc:
            return _handle_exception(exc)

    async def list_agents(_request: Request) -> Response:
        try:
            snapshot = backend.get_dynamic_config()
            return JSONResponse(
                {"agents": [serialize_agent(item) for item in snapshot.agents]}
            )
        except Exception as exc:
            return _handle_exception(exc)

    async def list_agent_catalog(_request: Request) -> Response:
        return JSONResponse({"agents": list(catalog)})

    async def upsert_agent(request: Request) -> Response:
        try:
            payload = await _parse_json_body(request)
            model = UpsertAgentRequest.model_validate(payload)
            validate_catalog_agent(model.agent_id)
            stored = backend.upsert_agent(model.to_use_case_input())
            return JSONResponse({"agent": serialize_agent(stored)})
        except Exception as exc:
            return _handle_exception(exc)

    async def delete_agent(request: Request) -> Response:
        agent_id = request.path_params["agent_id"]
        try:
            deleted = backend.delete_agent(agent_id)
            if not deleted:
                return _json_error(404, f"unknown agent: {agent_id}")
            return JSONResponse({"deleted": True, "agent_id": agent_id})
        except Exception as exc:
            return _handle_exception(exc)

    async def list_role_routing(_request: Request) -> Response:
        try:
            snapshot = backend.get_dynamic_config()
            return JSONResponse(
                {
                    "role_routing": [
                        serialize_role_routing(item) for item in snapshot.role_routing
                    ]
                }
            )
        except Exception as exc:
            return _handle_exception(exc)

    async def upsert_role_routing(request: Request) -> Response:
        try:
            payload = await _parse_json_body(request)
            model = UpsertRoleRoutingRequest.model_validate(payload)
            validate_catalog_agent(model.default_agent)
            stored = backend.upsert_role_routing(model.to_use_case_input())
            return JSONResponse({"role_routing": serialize_role_routing(stored)})
        except Exception as exc:
            return _handle_exception(exc)

    async def list_runtime_models(_request: Request) -> Response:
        try:
            snapshot = backend.get_dynamic_config()
            return JSONResponse(
                {
                    "runtime_models": [
                        serialize_runtime_model(item)
                        for item in snapshot.runtime_models
                    ]
                }
            )
        except Exception as exc:
            return _handle_exception(exc)

    async def upsert_runtime_model(request: Request) -> Response:
        try:
            payload = await _parse_json_body(request)
            model = UpsertRuntimeModelRequest.model_validate(payload)
            with backend.upsert_runtime_model_use_case() as use_case:
                stored = use_case.execute(model.to_use_case_input())
            return JSONResponse({"runtime_model": serialize_runtime_model(stored)})
        except Exception as exc:
            return _handle_exception(exc)

    async def delete_runtime_model(request: Request) -> Response:
        try:
            raw_body = await request.body()
            payload = (
                await _parse_json_body(request)
                if raw_body.strip()
                else dict(request.query_params)
            )
            model = DeleteRuntimeModelRequest.model_validate(payload)
            with backend.delete_runtime_model_use_case() as use_case:
                deleted = use_case.execute(runtime=model.runtime, model=model.model)
            if not deleted:
                return _json_error(404, "unknown runtime model")
            return JSONResponse(
                {"deleted": True, "runtime": model.runtime, "model": model.model}
            )
        except Exception as exc:
            return _handle_exception(exc)

    async def list_routing_matrix(_request: Request) -> Response:
        try:
            snapshot = backend.get_dynamic_config()
            return JSONResponse(
                {
                    "routing_matrix": [
                        serialize_routing_matrix(item)
                        for item in snapshot.routing_matrix
                    ]
                }
            )
        except Exception as exc:
            return _handle_exception(exc)

    async def upsert_routing_matrix(request: Request) -> Response:
        try:
            payload = await _parse_json_body(request)
            model = UpsertRoutingMatrixRequest.model_validate(payload)
            stored = backend.upsert_routing_matrix(model.to_domain())
            return JSONResponse({"routing_matrix": serialize_routing_matrix(stored)})
        except Exception as exc:
            return _handle_exception(exc)

    async def delete_routing_matrix(request: Request) -> Response:
        try:
            raw_body = await request.body()
            if raw_body.strip():
                payload = await _parse_json_body(request)
            else:
                payload = dict(request.query_params)
            model = DeleteRoutingMatrixRequest.model_validate(payload)
            deleted = backend.delete_routing_matrix(
                role=model.role,
                phase=model.phase,
                worker_profile=model.worker_profile,
                task_tier=model.task_tier,
                preferred_model=model.preferred_model,
            )
            if not deleted:
                return _json_error(404, "unknown routing_matrix entry")
            return JSONResponse(
                {
                    "deleted": True,
                    "role": model.role,
                    "phase": model.phase,
                    "worker_profile": model.worker_profile,
                    "task_tier": model.task_tier,
                    "preferred_model": model.preferred_model,
                }
            )
        except Exception as exc:
            return _handle_exception(exc)

    async def get_telegram_settings(_request: Request) -> Response:
        try:
            settings = backend.get_telegram_settings()
            return JSONResponse({"telegram": serialize_telegram_settings(settings)})
        except Exception as exc:
            return _handle_exception(exc)

    async def update_telegram_settings(request: Request) -> Response:
        try:
            payload = await _parse_json_body(request)
            model = UpdateTelegramSettingsRequest.model_validate(payload)
            settings = backend.update_telegram_settings(
                enabled=model.enabled,
                chat_id=model.chat_id,
                events=model.events,
            )
            return JSONResponse({"telegram": serialize_telegram_settings(settings)})
        except Exception as exc:
            return _handle_exception(exc)

    async def test_telegram_settings(_request: Request) -> Response:
        try:
            result = backend.send_telegram_test()
            status_code = 200 if result.sent else 502
            return JSONResponse(
                {
                    "sent": result.sent,
                    "skipped": result.skipped,
                    "error": (
                        sanitize_log_text(result.error, max_length=300)
                        if result.error
                        else None
                    ),
                },
                status_code=status_code,
            )
        except Exception as exc:
            return _handle_exception(exc)

    async def events_stream(request: Request) -> Response:
        last_event_id = request.headers.get("last-event-id")
        if last_event_id is not None:
            try:
                since_event_id = max(0, int(last_event_id))
            except ValueError:
                return _json_error(400, "since_event_id must be a non-negative integer")
        elif "since_event_id" in request.query_params:
            try:
                since_event_id = max(0, int(request.query_params["since_event_id"]))
            except ValueError:
                return _json_error(400, "since_event_id must be a non-negative integer")
        else:
            current_events = backend.list_task_events(since_event_id=0, limit=2**31 - 1)
            since_event_id = max(
                (int(item.event_id) for item in current_events), default=0
            )
        return StreamingResponse(
            stream_task_events(
                lambda since, limit: backend.list_task_events(
                    since_event_id=since, limit=limit
                ),
                since_event_id=since_event_id,
                poll_interval=poll_interval,
                max_iterations=max_sse_iterations,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    async def task_logs_stream(request: Request) -> Response:
        task_id = request.path_params["task_id"]
        try:
            # Validate task_id eagerly before opening stream
            backend.read_task_logs(task_id, limit=1)
        except Exception as exc:
            return _handle_exception(exc)
        return StreamingResponse(
            stream_task_logs(
                lambda tid, limit: backend.read_task_logs(tid, limit=limit),
                task_id=task_id,
                poll_interval=poll_interval,
                max_iterations=max_sse_iterations,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    routes = [
        Route("/healthz", healthz, methods=["GET"]),
        Route("/metrics", metrics, methods=["GET"]),
        Route("/api/tasks", list_tasks, methods=["GET"]),
        Route("/api/tasks", create_task, methods=["POST"]),
        Route("/api/tasks/{task_id}", get_task, methods=["GET"]),
        Route("/api/tasks/{task_id}/phases", get_task_phases, methods=["GET"]),
        Route("/api/tasks/{task_id}", update_task, methods=["PATCH"]),
        Route("/api/tasks/{task_id}/authorize", authorize_task, methods=["POST"]),
        Route("/api/tasks/{task_id}/reopen", reopen_task, methods=["POST"]),
        Route("/api/tasks/{task_id}/resume", resume_task, methods=["POST"]),
        Route("/api/agents", list_agents, methods=["GET"]),
        Route("/api/agent-catalog", list_agent_catalog, methods=["GET"]),
        Route("/api/agents", upsert_agent, methods=["PUT"]),
        Route("/api/agents/{agent_id}", delete_agent, methods=["DELETE"]),
        Route("/api/role-routing", list_role_routing, methods=["GET"]),
        Route("/api/role-routing", upsert_role_routing, methods=["PUT"]),
        Route("/api/runtime-models", list_runtime_models, methods=["GET"]),
        Route("/api/runtime-models", upsert_runtime_model, methods=["PUT"]),
        Route("/api/runtime-models", delete_runtime_model, methods=["DELETE"]),
        Route("/api/routing-matrix", list_routing_matrix, methods=["GET"]),
        Route("/api/routing-matrix", upsert_routing_matrix, methods=["PUT"]),
        Route("/api/routing-matrix", delete_routing_matrix, methods=["DELETE"]),
        Route("/api/settings/telegram", get_telegram_settings, methods=["GET"]),
        Route("/api/settings/telegram", update_telegram_settings, methods=["PUT"]),
        Route("/api/settings/telegram/test", test_telegram_settings, methods=["POST"]),
        Route("/api/events/stream", events_stream, methods=["GET"]),
        Route("/api/tasks/{task_id}/logs/stream", task_logs_stream, methods=["GET"]),
    ]

    app = Starlette(routes=routes)
    app.add_middleware(AdminBasicAuthMiddleware, environ=environ)
    return app
