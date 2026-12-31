"""Layer: Application
Responsibility: Create a DRAFT or immediately authorized task in the backlog transactionally.
Dependencies: Unit of Work port, task backlog port/DTOs, and Domain task backlog rules.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from pathlib import Path

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.runtime.dynamic_config_ports import (
    IDynamicConfigReader,
)
from agent_workflow.application.shared.unit_of_work import IUnitOfWork
from agent_workflow.application.task.backlog_dtos import (
    CreateTaskInput,
    TaskBacklogRecord,
    TaskSummary,
)
from agent_workflow.application.task.backlog_ports import ITaskBacklogRepository
from agent_workflow.application.task.write_path_suggester import (
    auto_merge_non_protected_tests,
)
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.protected_paths import find_protected_paths
from agent_workflow.domain.runtime.dynamic_config import (
    routing_tier,
    snapshot_phase_assignments,
    validate_phase_assignments_against_agents,
)
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.backlog import (
    PhaseAssignment,
    validate_authorization_contract,
    validate_branch,
    validate_depends_on,
    validate_no_dependency_cycle,
    validate_no_parent_cycle,
    validate_nonblank_str,
    validate_optional_base_sha,
    validate_parent_task_id,
    validate_phase_assignments,
    validate_priority,
    validate_repo_relative_paths,
    validate_repository_and_effort,
    validate_storage_text,
)

_PLACEHOLDER_BASE_SHA = "0" * 40


def resolve_authorized_status(
    *,
    task_id: str,
    title: str,
    description: str,
    acceptance_criteria: Sequence[str],
    definition_of_done: str,
    repository: str,
    branch: str | None,
    base_sha: str | None,
    requested_effort: str,
    risk_level: str,
    require_verified_effort: bool,
    context_paths: Sequence[str],
    dependencies_met: bool,
) -> tuple[WorkflowStatus, str]:
    """Validate authorization contract and return (status, event_action)."""
    if dependencies_met:
        if branch is None:
            raise BusinessRuleError("branch is required when authorizing a task")
        validate_authorization_contract(
            task_id=task_id,
            title=title,
            description=description,
            acceptance_criteria=acceptance_criteria,
            definition_of_done=definition_of_done,
            repository=repository,
            branch=branch,
            base_sha=base_sha if base_sha is not None else _PLACEHOLDER_BASE_SHA,
            requested_effort=requested_effort,
            risk_level=risk_level,
            require_verified_effort=require_verified_effort,
            context_paths=context_paths,
        )
        return WorkflowStatus.READY, "TASK_AUTHORIZED"

    if branch is None:
        raise BusinessRuleError("branch is required when authorizing a queued task")
    validate_authorization_contract(
        task_id=task_id,
        title=title,
        description=description,
        acceptance_criteria=acceptance_criteria,
        definition_of_done=definition_of_done,
        repository=repository,
        branch=branch,
        base_sha=base_sha if base_sha is not None else _PLACEHOLDER_BASE_SHA,
        requested_effort=requested_effort,
        risk_level=risk_level,
        require_verified_effort=require_verified_effort,
        context_paths=context_paths,
    )
    return WorkflowStatus.QUEUED, "TASK_QUEUED"


def _validate_acceptance_criteria(criteria: tuple[str, ...]) -> tuple[str, ...]:
    if type(criteria) not in (list, tuple):
        raise BusinessRuleError("acceptance_criteria must be a list of strings")
    return tuple(
        validate_storage_text(item, "acceptance_criteria") for item in criteria
    )


def validate_task_phase_assignments_against_db(
    phase_assignments: dict[str, PhaseAssignment] | object,
    agent_config_reader: IDynamicConfigReader | None,
) -> None:
    """Validate non-empty phase_assignments against persisted DB agents when reader is provided."""
    if agent_config_reader is None or not phase_assignments:
        return
    agent_ids = tuple(dict.fromkeys(item.agent for item in phase_assignments.values()))
    agents = agent_config_reader.get_agents_by_ids(agent_ids)
    validate_phase_assignments_against_agents(
        phase_assignments, agents, agent_config_reader.list_runtime_models()
    )


def snapshot_authorized_phase_assignments(
    phase_assignments: dict[str, PhaseAssignment],
    agent_config_reader: IDynamicConfigReader | None,
    *,
    risk_level: str,
    allowed_write_paths: tuple[str, ...],
    rotation_key: str | None = None,
) -> dict[str, PhaseAssignment]:
    """Fill missing phase assignments at authorization using current dynamic config."""
    if agent_config_reader is None:
        return phase_assignments
    defaults = snapshot_phase_assignments(
        risk_level=risk_level,
        allowed_write_paths=allowed_write_paths,
        agents=agent_config_reader.list_agents(),
        role_routing=agent_config_reader.list_role_routing(),
        routing_matrix=agent_config_reader.list_routing_matrix(),
        runtime_models=agent_config_reader.list_runtime_models(),
        rotation_key=rotation_key,
    )
    assignments = {**defaults, **phase_assignments}
    agents_by_id = agent_config_reader.get_agents_by_ids(
        tuple(item.agent for item in assignments.values())
    )
    assignments = {
        key: PhaseAssignment(
            agent=value.agent,
            provider=value.provider
            or (
                agents_by_id[value.agent].provider
                if value.agent in agents_by_id
                else None
            ),
            model=value.model,
            effort=value.effort,
        )
        for key, value in assignments.items()
    }
    if (
        routing_tier(risk_level, allowed_write_paths) == "strict"
        and assignments["dev.code"].provider == assignments["reviewer.review"].provider
    ):
        if "reviewer.review" in phase_assignments:
            raise BusinessRuleError("strict tier requires a cross-provider reviewer")
        coder_provider = assignments["dev.code"].provider
        reviewer = next(
            (
                agent
                for agent in agent_config_reader.list_agents()
                if agent.enabled and agent.provider != coder_provider
            ),
            None,
        )
        if reviewer is None:
            raise BusinessRuleError("strict tier requires a cross-provider reviewer")
        assignments["reviewer.review"] = PhaseAssignment(
            reviewer.agent_id,
            reviewer.provider,
            reviewer.default_model,
            reviewer.default_effort,
        )
    validate_task_phase_assignments_against_db(assignments, agent_config_reader)
    return assignments


class CreateTaskUseCase:
    def __init__(
        self,
        uow: IUnitOfWork,
        repository: ITaskBacklogRepository,
        *,
        clock: Callable[[], float] = time.time,
        agent_config_reader: IDynamicConfigReader | None = None,
    ) -> None:
        self._uow = uow
        self._repository = repository
        self._clock = clock
        self._agent_config_reader = agent_config_reader

    def execute(self, request: CreateTaskInput) -> TaskSummary:
        if type(request) is not CreateTaskInput:
            raise InvalidApplicationRequestError("CreateTaskInput is required")
        if type(request.require_verified_effort) is not bool:
            raise BusinessRuleError("require_verified_effort must be a boolean")
        if type(request.authorize) is not bool:
            raise BusinessRuleError("authorize must be a boolean")
        if type(request.allow_protected_paths) is not bool:
            raise BusinessRuleError("allow_protected_paths must be a boolean")

        task_id = validate_nonblank_str(request.task_id, "task_id")
        title = validate_nonblank_str(request.title, "title")
        description = validate_nonblank_str(request.description, "description")
        definition_of_done = validate_storage_text(
            request.definition_of_done, "definition_of_done"
        )
        risk_level = validate_nonblank_str(request.risk_level, "risk_level")
        validate_repository_and_effort(request.repository, request.requested_effort)
        acceptance_criteria = _validate_acceptance_criteria(request.acceptance_criteria)
        context_paths = validate_repo_relative_paths(
            request.context_paths, "context_paths"
        )
        allowed_write_paths = (
            validate_repo_relative_paths(
                request.allowed_write_paths, "allowed_write_paths"
            )
            if request.allowed_write_paths is not None
            else ()
        )
        violating_protected = find_protected_paths(allowed_write_paths)
        if violating_protected and not request.allow_protected_paths:
            raise BusinessRuleError(
                "allowed_write_paths contains protected paths without allow_protected_paths=True: "
                + ", ".join(violating_protected)
            )
        parent_task_id = validate_parent_task_id(task_id, request.parent_task_id)
        depends_on = validate_depends_on(task_id, request.depends_on)
        priority = validate_priority(request.priority)
        branch = validate_branch(request.branch)
        base_sha = validate_optional_base_sha(request.base_sha)
        phase_assignments = validate_phase_assignments(request.phase_assignments)

        if request.authorize:
            resolve_authorized_status(
                task_id=task_id,
                title=title,
                description=description,
                acceptance_criteria=acceptance_criteria,
                definition_of_done=definition_of_done,
                repository=request.repository,
                branch=branch,
                base_sha=base_sha,
                requested_effort=request.requested_effort,
                risk_level=risk_level,
                require_verified_effort=request.require_verified_effort,
                context_paths=context_paths,
                dependencies_met=not depends_on,
            )

        (
            allowed_write_paths,
            auto_added_test_paths,
            missing_source_paths,
            missing_test_paths,
            protected_paths,
        ) = auto_merge_non_protected_tests(
            Path.cwd(), allowed_write_paths, context_paths
        )

        with self._uow:
            if request.authorize:
                phase_assignments = snapshot_authorized_phase_assignments(
                    phase_assignments,
                    self._agent_config_reader,
                    risk_level=risk_level,
                    allowed_write_paths=allowed_write_paths,
                    rotation_key=task_id,
                )
            validate_task_phase_assignments_against_db(
                phase_assignments, self._agent_config_reader
            )
            self._repository.acquire_backlog_lock()
            if self._repository.exists(task_id):
                raise BusinessRuleError("task already exists")

            referenced_ids: list[str] = []
            if parent_task_id is not None:
                referenced_ids.append(parent_task_id)
            referenced_ids.extend(depends_on)
            if referenced_ids:
                existing_ids = self._repository.existing_task_ids(referenced_ids)
                if parent_task_id is not None and parent_task_id not in existing_ids:
                    raise BusinessRuleError(
                        f"parent_task_id does not exist: {parent_task_id}"
                    )
                missing_deps = [dep for dep in depends_on if dep not in existing_ids]
                if missing_deps:
                    raise BusinessRuleError(
                        f"depends_on task does not exist: {', '.join(missing_deps)}"
                    )

            if parent_task_id is not None:
                validate_no_parent_cycle(
                    task_id, parent_task_id, self._repository.list_parent_links()
                )
            if depends_on:
                validate_no_dependency_cycle(
                    task_id, depends_on, self._repository.list_dependency_edges()
                )

            dep_statuses = (
                self._repository.get_task_statuses(depends_on) if depends_on else {}
            )
            dependencies_met = all(
                dep_statuses.get(dep_id) == WorkflowStatus.MERGED
                for dep_id in depends_on
            )
            if depends_on and not dependencies_met and base_sha is not None:
                raise BusinessRuleError(
                    "base_sha must be null while dependencies are not merged"
                )
            if request.authorize:
                status, event_action = resolve_authorized_status(
                    task_id=task_id,
                    title=title,
                    description=description,
                    acceptance_criteria=acceptance_criteria,
                    definition_of_done=definition_of_done,
                    repository=request.repository,
                    branch=branch,
                    base_sha=base_sha,
                    requested_effort=request.requested_effort,
                    risk_level=risk_level,
                    require_verified_effort=request.require_verified_effort,
                    context_paths=context_paths,
                    dependencies_met=dependencies_met,
                )
            else:
                status = WorkflowStatus.DRAFT
                event_action = "TASK_CREATED"

            now = self._clock()
            record = TaskBacklogRecord(
                task_id=task_id,
                title=title,
                description=description,
                acceptance_criteria=acceptance_criteria,
                definition_of_done=definition_of_done,
                repository=request.repository,
                branch=branch,
                base_sha=base_sha,
                requested_effort=request.requested_effort,
                risk_level=risk_level,
                require_verified_effort=request.require_verified_effort,
                context_paths=context_paths,
                allowed_write_paths=allowed_write_paths,
                parent_task_id=parent_task_id,
                depends_on=depends_on,
                priority=priority,
                status=status,
                created_at=now,
                updated_at=now,
                phase_assignments=phase_assignments,
            )
            self._repository.create(record, event_action, now)
            self._uow.commit()

        return TaskSummary(
            task_id=record.task_id,
            title=record.title,
            status=record.status,
            repository=record.repository,
            branch=record.branch,
            base_sha=record.base_sha,
            requested_effort=record.requested_effort,
            risk_level=record.risk_level,
            priority=record.priority,
            parent_task_id=record.parent_task_id,
            depends_on=record.depends_on,
            dependencies_met=dependencies_met,
            allowed_write_paths=record.allowed_write_paths,
            created_at=record.created_at,
            updated_at=record.updated_at,
            phase_assignments=record.phase_assignments,
            suggested_missing_paths=tuple((*missing_source_paths, *missing_test_paths)),
            suggested_missing_source_paths=missing_source_paths,
            suggested_missing_test_paths=missing_test_paths,
            auto_added_test_paths=auto_added_test_paths,
            protected_paths_warning=protected_paths,
        )
