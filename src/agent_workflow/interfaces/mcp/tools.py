"""Layer: Interfaces/MCP
Responsibility: Authorize MCP tool calls, invoke scoped dependencies and map wire responses.
Dependencies: MCP SDK, Application use cases and ports, and MCP security.
"""

import asyncio
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path

from mcp.server.auth.routes import build_resource_metadata_url
from mcp.server.fastmcp import Context
from mcp.types import CallToolResult, TextContent
from pydantic import StrictInt

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextInput,
)
from agent_workflow.application.review.use_cases.get_review_result import (
    GetReviewResultOutput,
)
from agent_workflow.application.review.use_cases.write_contracts import ClaimReviewInput
from agent_workflow.application.task.backlog_dtos import (
    UNSET,
    CreateTaskInput,
    ListTasksInput,
    ReopenBlockedTaskInput,
    ResumeTaskInput,
    TaskDetails,
    TaskSummary,
    UpdateTaskInput,
)
from agent_workflow.application.task.use_cases.get_task import GetTaskUseCase
from agent_workflow.application.task.write_path_suggester import (
    compute_scope_digest,
)
from agent_workflow.application.task.write_path_suggester import (
    suggest as suggest_write_paths,
)
from agent_workflow.application.techlead.constants import DEFAULT_GITHUB_REPOSITORY
from agent_workflow.application.techlead.dtos import NotionCommentCommand, ReviewCommand
from agent_workflow.application.techlead.types import GitHubRepository, ReviewEvent
from agent_workflow.application.techlead.use_cases.comment_notion_task import (
    CommentNotionTaskUseCase,
)
from agent_workflow.application.techlead.use_cases.get_github_pr import (
    GetGitHubPRUseCase,
)
from agent_workflow.application.techlead.use_cases.get_notion_task import (
    GetNotionTaskUseCase,
)
from agent_workflow.application.techlead.use_cases.submit_github_review import (
    SubmitGitHubReviewUseCase,
)
from agent_workflow.application.techlead.use_cases.verify_github_identity import (
    VerifyGitHubIdentityUseCase,
)
from agent_workflow.application.techlead.use_cases.verify_notion_identity import (
    VerifyNotionIdentityUseCase,
)
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.protected_paths import is_protected_path
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.handoff import HandoffRequest
from agent_workflow.interfaces.mcp.review_request import Submission
from agent_workflow.interfaces.mcp.security import (
    TECHLEAD_SCOPE,
    TechLeadScopeRequired,
    authorize_context,
    authorize_techlead,
)
from agent_workflow.interfaces.mcp.task_request import PhaseAssignments
from agent_workflow.interfaces.mcp.telemetry import instrument_tool
from agent_workflow.interfaces.review_assignment_response import (
    coder_assignment_response,
    review_context_response,
)


def _review_request(task_id: str) -> GetReviewContextInput:
    if not task_id.strip():
        raise InvalidApplicationRequestError("unknown authorized task")
    return GetReviewContextInput(task_id)


def _review_result_response(output: GetReviewResultOutput) -> dict:
    result = review_context_response(output.context)
    result.update(
        latest_reviewed_sha=output.context.previous_reviewed_sha,
        actual_effort=output.actual_effort,
        escalation_reason=output.escalation_reason,
        approval_current=None,
        remote_verification="not_performed_by_wfc",
    )
    if output.context.task.status == WorkflowStatus.APPROVED:
        result["approval_warning"] = (
            "Recorded approval covers only the stored SHA; Tech Lead must verify GitHub freshness before merge"
        )
    return result


def _task_list_item_response(summary: TaskSummary) -> dict:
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
        "phase_assignments": {
            key: {
                "agent": value.agent,
                "provider": value.provider,
                "model": value.model,
                "effort": value.effort,
            }
            for key, value in summary.phase_assignments.items()
        },
        "created_at": summary.created_at,
        "updated_at": summary.updated_at,
    }


def _task_summary_response(summary: TaskSummary) -> dict:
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
        "phase_assignments": {
            key: {
                "agent": value.agent,
                "provider": value.provider,
                "model": value.model,
                "effort": value.effort,
            }
            for key, value in summary.phase_assignments.items()
        },
        "created_at": summary.created_at,
        "updated_at": summary.updated_at,
    }


def _validate_phase_assignment_agent_ids(use_case, assignments) -> None:
    """Reject unknown explicit agent IDs before invoking backlog mutations."""
    if not assignments or assignments is UNSET:
        return
    reader = getattr(use_case, "_agent_config_reader", None)
    if reader is None:
        return
    valid_agents = tuple(reader.list_agents())
    valid_ids = {agent.agent_id for agent in valid_agents}
    unknown = sorted(
        {assignment.agent for assignment in assignments.values()} - valid_ids
    )
    if unknown:
        rendered = ", ".join(sorted(valid_ids)) or "(none)"
        raise BusinessRuleError(
            f"unknown agent_id(s) in phase_assignments: {', '.join(unknown)}; "
            f"valid agents: {rendered}"
        )


def _task_details_response(details: TaskDetails) -> dict:
    return {
        "task_id": details.task_id,
        "status": details.status.value,
        "current_head_sha": details.current_head_sha,
        "priority": details.priority,
        "parent_task_id": details.parent_task_id,
        "max_review_rounds": details.max_review_rounds,
        "completed_review_rounds": details.completed_review_rounds,
        "created_at": details.created_at,
        "updated_at": details.updated_at,
        "title": details.title,
        "description": details.description,
        "acceptance_criteria": list(details.acceptance_criteria),
        "definition_of_done": details.definition_of_done,
        "repository": details.repository,
        "branch": details.branch,
        "base_sha": details.base_sha,
        "requested_effort": details.requested_effort,
        "risk_level": details.risk_level,
        "require_verified_effort": details.require_verified_effort,
        "context_paths": list(details.context_paths),
        "allowed_write_paths": list(details.allowed_write_paths),
        "phase_assignments": {
            key: {
                "agent": value.agent,
                "provider": value.provider,
                "model": value.model,
                "effort": value.effort,
            }
            for key, value in details.phase_assignments.items()
        },
        "synthetic": details.synthetic,
        "depends_on": list(details.depends_on),
        "dependencies_met": details.dependencies_met,
    }


def register_tools(
    mcp,
    task_operations_provider,
    review_queue_provider,
    review_reads_provider,
    review_writes_provider,
    techlead_github_provider: Callable[
        [GitHubRepository],
        tuple[
            VerifyGitHubIdentityUseCase, GetGitHubPRUseCase, SubmitGitHubReviewUseCase
        ],
    ],
    techlead_notion_provider: Callable[
        [],
        tuple[
            VerifyNotionIdentityUseCase, GetNotionTaskUseCase, CommentNotionTaskUseCase
        ],
    ],
    task_backlog_writes_provider=None,
    task_backlog_reads_provider=None,
    task_reopen_provider=None,
    task_resume_provider=None,
    enable_legacy_notion_tools: bool = False,
    enable_legacy_manual_tools: bool = False,
    task_snapshot_provider=None,
):
    """Resolve fresh dependencies only for authorized tool calls."""

    def tool(meta=None):
        def register(handler):
            return mcp.tool(meta=meta)(instrument_tool(handler.__name__, handler))

        return register

    if enable_legacy_manual_tools:

        @tool()
        def list_review_queue(
            ctx: Context, requested_effort: str | None = None
        ) -> dict:
            """Authenticated: list reviewable tasks, optionally filtered by requested effort."""
            authorize_context(ctx)
            with review_queue_provider() as queue:
                return {
                    "tasks": [asdict(item) for item in queue.execute(requested_effort)]
                }

        @tool()
        def get_review_context(task_id: str, ctx: Context) -> dict:
            """Authenticated: full task, immutable prior reviews/findings and GitHub references."""
            authorize_context(ctx)
            request = _review_request(task_id)
            with review_reads_provider() as (context, _):
                return review_context_response(context.execute(request))

        @tool()
        def claim_review(task_id: str, expected_head_sha: str, ctx: Context) -> dict:
            """Authenticated mutation: atomically lease the exact current task SHA."""
            actor = authorize_context(ctx)
            with review_writes_provider() as (claim, _):
                return asdict(
                    claim.execute(ClaimReviewInput(task_id, expected_head_sha, actor))
                )

        @tool()
        def submit_review(submission: Submission, ctx: Context) -> dict:
            """Authenticated mutation: submit structured verdict using claim token as idempotency identity."""
            actor = authorize_context(ctx)
            request = submission.to_input(actor)
            with review_writes_provider() as (_, submit):
                result = submit.execute(request)
                if result.duplicate:
                    return {
                        "task_id": result.task_id,
                        "duplicate": True,
                        "reviewed_head_sha": result.reviewed_head_sha,
                        "verdict": result.verdict,
                    }
                return {
                    "task_id": result.task_id,
                    "review_id": result.review_id,
                    "verdict": result.verdict,
                    "review_round": result.review_round,
                    "reviewed_head_sha": result.reviewed_head_sha,
                    "actual_effort": result.actual_effort,
                }

        @tool()
        def get_review_result(task_id: str, ctx: Context) -> dict:
            """Authenticated: persisted results, resolution history and approval validity."""
            authorize_context(ctx)
            request = _review_request(task_id)
            with review_reads_provider() as (_, result):
                return _review_result_response(result.execute(request))

        @tool()
        def register_task_handoff(
            task_id: str,
            repository: str,
            branch: str,
            base_sha: str,
            new_head_sha: str,
            handoff_file_path: str,
            test_summary: str,
            ctx: Context,
        ) -> dict:
            """Authenticated mutation: record reported handoff for a locally authorized task; no remote verification."""
            authorize_context(ctx)
            request = HandoffRequest(
                task_id,
                repository,
                branch,
                base_sha,
                new_head_sha,
                handoff_file_path,
                test_summary,
            )
            with (
                task_operations_provider() as (handoff_provider, _),
                handoff_provider() as handoff,
            ):
                return asdict(handoff.execute(request))

        @tool()
        def get_coder_assignment(task_id: str, ctx: Context) -> dict:
            """Authenticated read only: task and unresolved findings; never dispatch Codex."""
            authorize_context(ctx)
            with task_operations_provider() as (_, assignment):
                return coder_assignment_response(assignment.execute(task_id))

    @tool()
    def suggest_task_paths(paths: list[str], ctx: Context) -> dict:
        """Authenticated read only: suggest referencing write/context paths and return a scope_digest."""
        authorize_context(ctx)
        result = suggest_write_paths(Path.cwd(), paths)
        recommended_write_paths = [
            path
            for path in result["suggested_context_paths"]["tests"]
            if not is_protected_path(path) and not path.startswith("tests/e2e/")
        ]
        return {
            "primary": list(result["targets"]),
            "recommended_write_paths": recommended_write_paths,
            "recommended_context_paths": list(
                result["suggested_context_paths"]["source"]
            ),
            "protected_paths_touched": list(result["protected_paths_touched"]),
            "scope_digest": compute_scope_digest(paths),
        }

    @tool()
    def create_task(
        task_id: str,
        title: str,
        description: str,
        acceptance_criteria: list[str],
        definition_of_done: str,
        repository: str,
        requested_effort: str,
        risk_level: str,
        require_verified_effort: bool,
        context_paths: list[str],
        ctx: Context,
        allowed_write_paths: list[str] | None = None,
        parent_task_id: str | None = None,
        depends_on: list[str] | None = None,
        priority: int = 100,
        branch: str | None = None,
        base_sha: str | None = None,
        pin_base_sha: bool = False,
        authorize: bool = False,
        allow_protected_paths: bool = False,
        scope_digest: str | None = None,
        phase_assignments: PhaseAssignments | None = None,
    ) -> dict:
        """Authenticated mutation: create a DRAFT or immediately authorized task in PostgreSQL.

        Leave ``base_sha`` null to auto-resolve latest ``main`` HEAD at dispatch claim.
        Passing a non-empty ``base_sha`` requires ``pin_base_sha=True`` to prevent accidental pins.
        """
        authorize_context(ctx)
        if task_backlog_writes_provider is None:
            raise RuntimeError("task backlog writes provider is not configured")
        if allowed_write_paths is not None or authorize:
            expected_digest = compute_scope_digest(
                allowed_write_paths if allowed_write_paths is not None else ()
            )
            if not scope_digest or scope_digest.strip() != expected_digest:
                raise ValueError(
                    "valid scope_digest is required when setting allowed_write_paths or authorizing; "
                    "call suggest_task_paths first"
                )
        if base_sha is not None and base_sha.strip() != "" and pin_base_sha is not True:
            raise ValueError(
                "base_sha requires pin_base_sha=True; leave base_sha null to auto-resolve main HEAD at dispatch"
            )
        normalized_base_sha = (
            None if base_sha is None or base_sha.strip() == "" else base_sha
        )
        request = CreateTaskInput(
            task_id=task_id,
            title=title,
            description=description,
            acceptance_criteria=tuple(acceptance_criteria),
            definition_of_done=definition_of_done,
            repository=repository,
            requested_effort=requested_effort,
            risk_level=risk_level,
            require_verified_effort=require_verified_effort,
            context_paths=tuple(context_paths),
            allowed_write_paths=(
                tuple(allowed_write_paths) if allowed_write_paths is not None else None
            ),
            parent_task_id=parent_task_id,
            depends_on=tuple(depends_on) if depends_on is not None else (),
            priority=priority,
            branch=branch,
            base_sha=normalized_base_sha,
            authorize=authorize,
            allow_protected_paths=allow_protected_paths,
            phase_assignments=(
                {key: item.to_domain() for key, item in phase_assignments.items()}
                if phase_assignments is not None
                else None
            ),
        )
        with task_backlog_writes_provider() as (create_uc, _):
            return _task_summary_response(create_uc.execute(request))

    @tool()
    def update_task(
        task_id: str,
        ctx: Context,
        title: str | None = None,
        description: str | None = None,
        acceptance_criteria: list[str] | None = None,
        definition_of_done: str | None = None,
        requested_effort: str | None = None,
        risk_level: str | None = None,
        context_paths: list[str] | None = None,
        allowed_write_paths: list[str] | None = None,
        parent_task_id: str | None = None,
        depends_on: list[str] | None = None,
        priority: int | None = None,
        branch: str | None = None,
        base_sha: str | None = None,
        pin_base_sha: bool = False,
        authorize: bool = False,
        allow_protected_paths: bool = False,
        scope_digest: str | None = None,
        phase_assignments: PhaseAssignments | None = None,
    ) -> dict:
        """Authenticated mutation: update a DRAFT task and optionally authorize it to READY.

        Leave ``base_sha`` omitted/null to keep existing value, pass ``base_sha=""`` to clear to
        auto-resolve mode (no ``pin_base_sha`` needed), or pass a commit SHA with ``pin_base_sha=True``.
        """
        authorize_context(ctx)
        if task_backlog_writes_provider is None:
            raise RuntimeError("task backlog writes provider is not configured")
        if allowed_write_paths is not None:
            expected_digest = compute_scope_digest(allowed_write_paths)
            if not scope_digest or scope_digest.strip() != expected_digest:
                raise ValueError(
                    "valid scope_digest is required when setting allowed_write_paths; "
                    "call suggest_task_paths first"
                )
        elif authorize:
            if not scope_digest or not scope_digest.strip():
                raise ValueError(
                    "valid scope_digest is required when authorizing; "
                    "call suggest_task_paths first"
                )
            if task_backlog_reads_provider is not None:
                with task_backlog_reads_provider() as list_uc:
                    reader = getattr(list_uc, "_reader", None)
                    if reader is None:
                        raise RuntimeError("task backlog reader is not configured")
                    details = GetTaskUseCase(reader).execute(task_id)
                expected_digest = compute_scope_digest(details.allowed_write_paths)
                if scope_digest.strip() != expected_digest:
                    raise ValueError(
                        "scope_digest does not match task allowed_write_paths; "
                        "call suggest_task_paths first"
                    )
        if base_sha is not None and base_sha.strip() != "" and pin_base_sha is not True:
            raise ValueError(
                "base_sha requires pin_base_sha=True; pass base_sha='' to clear to auto-resolve mode"
            )
        resolved_base_sha = (
            UNSET
            if base_sha is None
            else (None if base_sha.strip() == "" else base_sha)
        )
        request = UpdateTaskInput(
            task_id=task_id,
            title=UNSET if title is None else title,
            description=UNSET if description is None else description,
            acceptance_criteria=(
                UNSET if acceptance_criteria is None else tuple(acceptance_criteria)
            ),
            definition_of_done=(
                UNSET if definition_of_done is None else definition_of_done
            ),
            requested_effort=(UNSET if requested_effort is None else requested_effort),
            risk_level=UNSET if risk_level is None else risk_level,
            context_paths=(UNSET if context_paths is None else tuple(context_paths)),
            allowed_write_paths=(
                UNSET if allowed_write_paths is None else tuple(allowed_write_paths)
            ),
            parent_task_id=UNSET if parent_task_id is None else parent_task_id,
            depends_on=UNSET if depends_on is None else tuple(depends_on),
            priority=UNSET if priority is None else priority,
            branch=UNSET if branch is None else branch,
            base_sha=resolved_base_sha,
            authorize=authorize,
            allow_protected_paths=allow_protected_paths,
            phase_assignments=(
                UNSET
                if phase_assignments is None
                else {key: item.to_domain() for key, item in phase_assignments.items()}
            ),
        )
        with task_backlog_writes_provider() as (_, update_uc):
            return _task_summary_response(update_uc.execute(request))

    @tool()
    def get_task(task_id: str, ctx: Context) -> dict:
        """Authenticated read only: return complete task details for any status including DRAFT."""
        authorize_context(ctx)
        if task_backlog_reads_provider is None:
            raise RuntimeError("task backlog reads provider is not configured")
        with task_backlog_reads_provider() as list_uc:
            reader = getattr(list_uc, "_reader", None)
            if reader is None:
                raise RuntimeError("task backlog reader is not configured")
            return _task_details_response(GetTaskUseCase(reader).execute(task_id))

    @tool()
    async def get_task_snapshot(
        task_id: str,
        ctx: Context,
        include_review: bool = True,
        include_diagnostics: bool = True,
        log_tail: StrictInt = 50,
        include_pr: bool = False,
    ) -> dict:
        """Authenticated read only: return one bounded task snapshot."""
        authorize_context(ctx)
        if type(log_tail) is not int or not 0 <= log_tail <= 200:
            raise ValueError("log_tail must be an integer from 0 through 200")
        if task_snapshot_provider is None:
            raise RuntimeError("task snapshot provider is not configured")

        def read_snapshot() -> dict:
            with task_snapshot_provider() as (reader, task_uc, logs):
                detail = reader.read(task_id, include_review=include_review)
                if detail is None:
                    raise BusinessRuleError("unknown task")
                task = task_uc.execute(task_id)
                data = asdict(detail)
                entries, source = logs.read_with_source(
                    task_id,
                    limit=log_tail if include_diagnostics else 0,
                    created_at=detail.created_at,
                    updated_at=detail.updated_at,
                    status=detail.status,
                )
                snapshot = {
                    "task": _task_details_response(task),
                    "latest_dispatch": data["latest_dispatch"],
                    "recent_dispatches": data["recent_dispatches"],
                    "ci_summary": data["ci_summary"],
                    "task_events": data["task_events"],
                    "error_info": data["error_info"] if include_diagnostics else None,
                    "log_tail": [asdict(entry) for entry in entries],
                    "log_source": source,
                }
                if include_review:
                    review = data["review"]
                    snapshot.update(
                        review=review,
                        review_result=review,
                        escalation_reason=review["escalation_reason"]
                        if review
                        else None,
                        findings=review["findings"] if review else [],
                        prior_resolutions=review["prior_resolutions"] if review else [],
                    )
                return snapshot

        snapshot = await asyncio.to_thread(read_snapshot)
        if include_pr:
            ci = snapshot["ci_summary"]
            pr_number = ci["pr_number"] if ci else None
            snapshot["pr_number"] = pr_number
            snapshot["pr"] = None
            if pr_number is not None:
                repository = snapshot["task"]["repository"]
                snapshot["pr"] = asdict(
                    await techlead_github_provider(repository)[1].execute(pr_number)
                )
        return snapshot

    @tool()
    def list_tasks(
        ctx: Context,
        status: str | None = None,
        parent_task_id: str | None = None,
        include_terminal: bool = False,
        limit: int | None = None,
    ) -> dict:
        """Authenticated read only: list backlog tasks ordered by priority and creation time."""
        authorize_context(ctx)
        if task_backlog_reads_provider is None:
            raise RuntimeError("task backlog reads provider is not configured")
        request = ListTasksInput(
            status=status,
            parent_task_id=parent_task_id,
            include_terminal=include_terminal,
            limit=limit,
        )
        with task_backlog_reads_provider() as list_uc:
            return {
                "tasks": [
                    _task_list_item_response(item) for item in list_uc.execute(request)
                ]
            }

    @tool()
    def reopen_blocked_task(task_id: str, reason: str, ctx: Context) -> dict:
        """Authenticated mutation: atomically acknowledge BLOCKED dispatch(es) and reopen task to DRAFT."""
        authorize_context(ctx)
        if task_reopen_provider is None:
            raise RuntimeError("task reopen provider is not configured")
        request = ReopenBlockedTaskInput(task_id=task_id, reason=reason)
        with task_reopen_provider() as reopen_uc:
            return _task_summary_response(reopen_uc.execute(request))

    @tool()
    def resume_task(
        task_id: str,
        resume_mode: str,
        reason: str,
        ctx: Context,
        add_allowed_write_paths: list[str] | None = None,
        phase_assignments: PhaseAssignments | None = None,
        owner_confirmed_protected_paths: bool = False,
        owner_confirmed_extra_review: bool = False,
    ) -> dict:
        """Authenticated Tech Lead mutation: resume a task in code, publish, or review mode."""
        authorize_context(ctx)
        authorize_techlead()
        if resume_mode == "extra_review_round" and not owner_confirmed_extra_review:
            raise PermissionError(
                "extra_review_round requires explicit Owner confirmation"
            )
        if task_resume_provider is None:
            raise RuntimeError("task resume provider is not configured")
        request = ResumeTaskInput(
            task_id=task_id,
            resume_mode=resume_mode,
            reason=reason,
            add_allowed_write_paths=tuple(add_allowed_write_paths or ()),
            phase_assignments=(
                None
                if phase_assignments is None
                else {key: item.to_domain() for key, item in phase_assignments.items()}
            ),
            owner_confirmed_protected_paths=owner_confirmed_protected_paths,
            owner_confirmed_extra_review=owner_confirmed_extra_review,
        )
        with task_resume_provider() as resume_uc:
            return _task_summary_response(resume_uc.execute(request))

    if mcp.settings.auth is None:
        return

    workflow_scope = mcp.settings.auth.required_scopes[0]
    techlead_scopes = [workflow_scope, TECHLEAD_SCOPE]
    techlead_meta = {"securitySchemes": [{"type": "oauth2", "scopes": techlead_scopes}]}
    metadata_url = build_resource_metadata_url(mcp.settings.auth.resource_server_url)

    def techlead_challenge() -> CallToolResult | None:
        try:
            authorize_techlead()
        except TechLeadScopeRequired as exc:
            return CallToolResult(
                content=[TextContent(type="text", text=str(exc))],
                isError=True,
                _meta={
                    "mcp/www_authenticate": [
                        'Bearer error="insufficient_scope", '
                        'error_description="Tech Lead OAuth authorization required", '
                        f'resource_metadata="{metadata_url}", '
                        f'scope="{" ".join(techlead_scopes)}"'
                    ]
                },
            )
        return None

    @tool(meta=techlead_meta)
    async def tl_github_identity(
        repository: GitHubRepository = DEFAULT_GITHUB_REPOSITORY,
    ) -> dict:
        """Verify the dedicated Tech Lead GitHub App, installation and bot."""
        if challenge := techlead_challenge():
            return challenge
        return asdict(await techlead_github_provider(repository)[0].execute())

    @tool(meta=techlead_meta)
    async def tl_github_get_pr(
        pr_number: StrictInt, repository: GitHubRepository = DEFAULT_GITHUB_REPOSITORY
    ) -> dict:
        """Read minimal metadata and the exact HEAD of a selected repository PR."""
        if challenge := techlead_challenge():
            return challenge
        return asdict(await techlead_github_provider(repository)[1].execute(pr_number))

    if enable_legacy_manual_tools:

        @tool(meta=techlead_meta)
        async def tl_github_comment_review(
            pr_number: StrictInt,
            expected_head_sha: str,
            body: str,
            repository: GitHubRepository = DEFAULT_GITHUB_REPOSITORY,
        ) -> dict:
            """Submit a COMMENT review pinned to the current HEAD of an allowlisted test PR."""
            if challenge := techlead_challenge():
                return challenge
            result = asdict(
                await techlead_github_provider(repository)[2].execute(
                    ReviewCommand(pr_number, expected_head_sha, "COMMENT", body)
                )
            )
            del result["state"]
            return result

    @tool(meta=techlead_meta)
    async def tl_github_submit_review(
        pr_number: StrictInt,
        expected_head_sha: str,
        event: ReviewEvent,
        body: str,
        repository: GitHubRepository = DEFAULT_GITHUB_REPOSITORY,
    ) -> dict:
        """Submit a native review pinned to the current HEAD of a repository PR."""
        if challenge := techlead_challenge():
            return challenge
        return asdict(
            await techlead_github_provider(repository)[2].execute(
                ReviewCommand(pr_number, expected_head_sha, event, body)
            )
        )

    if enable_legacy_notion_tools or enable_legacy_manual_tools:

        @tool(meta=techlead_meta)
        async def tl_notion_identity() -> dict:
            """Verify the dedicated Tech Lead Notion integration bot."""
            if challenge := techlead_challenge():
                return challenge
            return asdict(await techlead_notion_provider()[0].execute())

        @tool(meta=techlead_meta)
        async def tl_notion_get_task(page_id: str) -> dict:
            """Read a bounded text preview of an allowlisted Notion task page."""
            if challenge := techlead_challenge():
                return challenge
            result = asdict(await techlead_notion_provider()[1].execute(page_id))
            result["blocks"] = list(result["blocks"])
            return result

        @tool(meta=techlead_meta)
        async def tl_notion_comment(page_id: str, body: str) -> dict:
            """Add a comment to an allowlisted Notion test page."""
            if challenge := techlead_challenge():
                return challenge
            return asdict(
                await techlead_notion_provider()[2].execute(
                    NotionCommentCommand(page_id, body)
                )
            )
