"""Layer: Domain
Responsibility: Validate task backlog invariants, repo-relative paths, and hierarchy/dependency DAGs.
Dependencies: Canonical domain exceptions, workflow states, and task authorization specification.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.task.authorization import TaskAuthorizationSpec
from agent_workflow.domain.workflow_identity import REPOSITORY, validate_sha

_LOCAL_EFFORTS = frozenset(("instant", "medium", "high"))


def validate_storage_text(value: str, field_name: str) -> str:
    if type(value) is not str:
        raise BusinessRuleError(f"{field_name} must be a string")
    if "\0" in value:
        raise BusinessRuleError(f"{field_name} must not contain NUL")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise BusinessRuleError(f"{field_name} must be valid UTF-8") from None
    return value


def validate_nonblank_str(value: str, field_name: str) -> str:
    validate_storage_text(value, field_name)
    if not value.strip():
        raise BusinessRuleError(f"{field_name} must be nonempty")
    return value


def validate_repo_relative_path(path: str, field_name: str) -> str:
    validate_storage_text(path, field_name)
    if (
        not path
        or not path.strip()
        or path.startswith(("/", "\\"))
        or ".." in path.replace("\\", "/").split("/")
        or ":" in path
    ):
        raise BusinessRuleError(f"{field_name} must be repository-relative")
    return path


def validate_repo_relative_paths(
    paths: Sequence[str], field_name: str
) -> tuple[str, ...]:
    if type(paths) not in (list, tuple):
        raise BusinessRuleError(f"{field_name} must be a list of strings")
    return tuple(validate_repo_relative_path(path, field_name) for path in paths)


def validate_priority(priority: int) -> int:
    if type(priority) is not int:
        raise BusinessRuleError("priority must be an integer")
    return priority


def validate_branch(branch: str | None) -> str | None:
    if branch is None:
        return None
    validate_nonblank_str(branch, "branch")
    if any(char.isspace() or ord(char) < 32 for char in branch):
        raise BusinessRuleError("branch must be a nonblank ref")
    return branch


def validate_optional_base_sha(base_sha: str | None) -> str | None:
    if base_sha is None:
        return None
    validate_storage_text(base_sha, "base_sha")
    validate_sha(base_sha)
    return base_sha


def validate_repository_and_effort(repository: str, requested_effort: str) -> None:
    validate_storage_text(repository, "repository")
    validate_storage_text(requested_effort, "requested_effort")
    if repository != REPOSITORY or requested_effort not in _LOCAL_EFFORTS:
        raise BusinessRuleError("unauthorized repository or unsupported effort")


def validate_depends_on(
    task_id: str, depends_on: Sequence[str] | None
) -> tuple[str, ...]:
    if depends_on is None:
        return ()
    if type(depends_on) not in (list, tuple):
        raise BusinessRuleError("depends_on must be a list of task IDs")
    seen: dict[str, None] = {}
    for dep_id in depends_on:
        validate_nonblank_str(dep_id, "depends_on")
        if dep_id == task_id:
            raise BusinessRuleError("task cannot depend on itself")
        seen[dep_id] = None
    return tuple(seen)


def validate_parent_task_id(task_id: str, parent_task_id: str | None) -> str | None:
    if parent_task_id is None:
        return None
    validate_nonblank_str(parent_task_id, "parent_task_id")
    if parent_task_id == task_id:
        raise BusinessRuleError("task cannot be its own parent")
    return parent_task_id


def validate_no_parent_cycle(
    task_id: str,
    parent_task_id: str | None,
    parent_links: Mapping[str, str | None],
) -> None:
    """Ensure setting task_id -> parent_task_id does not create a hierarchy cycle."""
    if parent_task_id is None:
        return
    if parent_task_id == task_id:
        raise BusinessRuleError("parent_task_id cannot create a cycle")
    visited = {task_id}
    current: str | None = parent_task_id
    while current is not None:
        if current in visited:
            raise BusinessRuleError("parent_task_id cannot create a cycle")
        visited.add(current)
        current = parent_links.get(current)


def validate_no_dependency_cycle(
    task_id: str,
    depends_on: Sequence[str],
    dependency_edges: Mapping[str, Sequence[str]],
) -> None:
    """Ensure setting task_id -> depends_on does not create a dependency cycle."""
    if not depends_on:
        return
    stack = list(depends_on)
    visited: set[str] = set()
    while stack:
        current = stack.pop()
        if current == task_id:
            raise BusinessRuleError("depends_on cannot create a cycle")
        if current in visited:
            continue
        visited.add(current)
        stack.extend(dependency_edges.get(current, ()))


def validate_authorization_contract(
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
) -> TaskAuthorizationSpec:
    """Validate the full authorization contract required for AWAITING_HANDOFF."""
    if branch is None or base_sha is None:
        raise BusinessRuleError(
            "branch and base_sha are required when authorizing a task"
        )
    validate_branch(branch)
    validate_nonblank_str(risk_level, "risk_level")
    if any(type(item) is not str or not item.strip() for item in acceptance_criteria):
        raise BusinessRuleError("acceptance_criteria entries must be nonempty strings")
    return TaskAuthorizationSpec(
        task_id=task_id,
        title=title,
        description=description,
        acceptance_criteria=tuple(acceptance_criteria),
        definition_of_done=definition_of_done,
        repository=repository,
        branch=branch,
        base_sha=base_sha,
        requested_effort=requested_effort,
        risk_level=risk_level,
        require_verified_effort=require_verified_effort,
        context_paths=tuple(context_paths),
        synthetic=False,
    )
