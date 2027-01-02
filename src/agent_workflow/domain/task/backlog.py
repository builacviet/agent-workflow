"""Layer: Domain
Responsibility: Validate task backlog invariants, repo-relative paths, and hierarchy/dependency DAGs.
Dependencies: Canonical domain exceptions, workflow states, and task authorization specification.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields
from types import MappingProxyType

from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.task.authorization import TaskAuthorizationSpec
from agent_workflow.domain.workflow_identity import REPOSITORY, validate_sha

_LOCAL_EFFORTS = frozenset(("instant", "medium", "high"))
PHASE_ASSIGNMENT_KEY_PATTERN = (
    r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*\.[a-z][a-z0-9]*(?:-[a-z0-9]+)*$"
)
_PHASE_KEY_RE = re.compile(PHASE_ASSIGNMENT_KEY_PATTERN)
_NAME_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
_TEXT_RE = re.compile(r"^\S(?:.*\S)?$")
_PHASE_ASSIGNMENT_FIELDS = frozenset(("agent", "provider", "model", "effort"))
_MAX_PHASE_ASSIGNMENTS = 16
_MAX_PHASE_KEY_LENGTH = 100
_MAX_NAME_LENGTH = 100
_MAX_TEXT_LENGTH = 200


@dataclass(frozen=True)
class PhaseAssignment:
    agent: str
    provider: str | None = None
    model: str | None = None
    effort: str | None = None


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
    normalized = path.rstrip("/")
    if not normalized or not normalized.strip():
        raise BusinessRuleError(f"{field_name} must be repository-relative")
    if field_name == "allowed_write_paths":
        # These entries act as directory prefixes downstream. Keep prefixes
        # bounded and literal so a task cannot accidentally authorize a tree.
        if any(token in normalized for token in ("*", "?", "[")):
            raise BusinessRuleError(
                "allowed_write_paths must use bounded literal paths"
            )
        if normalized == "." or ("/" not in normalized and "." not in normalized):
            raise BusinessRuleError(
                "allowed_write_paths must not authorize a repository root directory"
            )
    return normalized


def validate_repo_relative_paths(
    paths: Sequence[str], field_name: str
) -> tuple[str, ...]:
    if type(paths) not in (list, tuple):
        raise BusinessRuleError(f"{field_name} must be a list of strings")
    return tuple(
        dict.fromkeys(validate_repo_relative_path(path, field_name) for path in paths)
    )


def validate_priority(priority: int) -> int:
    if type(priority) is not int:
        raise BusinessRuleError("priority must be an integer")
    return priority


def _validate_slug_name(value: object, field_name: str) -> str:
    if (
        type(value) is not str
        or len(value) > _MAX_NAME_LENGTH
        or not _NAME_RE.fullmatch(value)
    ):
        raise BusinessRuleError(f"{field_name} must be a valid slug name")
    return value


def _validate_optional_text(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    if (
        type(value) is not str
        or not 1 <= len(value) <= _MAX_TEXT_LENGTH
        or not _TEXT_RE.fullmatch(value)
    ):
        raise BusinessRuleError(f"{field_name} must be nonblank text")
    validate_storage_text(value, field_name)
    return value


def validate_phase_assignments(
    assignments: Mapping[str, PhaseAssignment | Mapping[str, object]] | None,
) -> Mapping[str, PhaseAssignment]:
    if assignments is None:
        return MappingProxyType({})
    if not isinstance(assignments, Mapping):
        raise BusinessRuleError("phase_assignments must be a mapping")
    if len(assignments) > _MAX_PHASE_ASSIGNMENTS:
        raise BusinessRuleError("phase_assignments must have at most 16 entries")
    validated: dict[str, PhaseAssignment] = {}
    for key, raw in assignments.items():
        if (
            type(key) is not str
            or len(key) > _MAX_PHASE_KEY_LENGTH
            or not _PHASE_KEY_RE.fullmatch(key)
        ):
            raise BusinessRuleError("phase_assignments key must match <role>.<phase>")
        validate_storage_text(key, "phase_assignments key")
        if isinstance(raw, PhaseAssignment):
            agent_raw: object = raw.agent
            provider_raw: object = raw.provider
            model_raw: object = raw.model
            effort_raw: object = raw.effort
        elif isinstance(raw, Mapping):
            extra_keys = set(raw) - _PHASE_ASSIGNMENT_FIELDS
            if extra_keys:
                raise BusinessRuleError(
                    "phase_assignments entry has unsupported fields"
                )
            if "agent" not in raw:
                raise BusinessRuleError("phase_assignments entry requires agent")
            agent_raw = raw["agent"]
            provider_raw = raw.get("provider")
            model_raw = raw.get("model")
            effort_raw = raw.get("effort")
        else:
            raise BusinessRuleError("phase_assignments value must be a PhaseAssignment")
        agent = _validate_slug_name(agent_raw, "phase_assignments.agent")
        provider = (
            None
            if provider_raw is None
            else _validate_slug_name(provider_raw, "phase_assignments.provider")
        )
        model = _validate_optional_text(model_raw, "phase_assignments.model")
        effort = _validate_optional_text(effort_raw, "phase_assignments.effort")
        validated[key] = PhaseAssignment(
            agent=agent,
            provider=provider,
            model=model,
            effort=effort,
        )
    return MappingProxyType(validated)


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
    """Validate the full authorization contract required for READY."""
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


@dataclass(frozen=True)
class TaskMetadata:
    """Canonical task metadata; column-backed values may be absent in legacy rows."""

    title: str
    task_id: str = ""
    description: str = ""
    acceptance_criteria: tuple[str, ...] = ()
    definition_of_done: str = ""
    repository: str = ""
    branch: str | None = None
    base_sha: str | None = None
    requested_effort: str = ""
    risk_level: str = ""
    require_verified_effort: bool = False
    context_paths: tuple[str, ...] = ()
    allowed_write_paths: tuple[str, ...] = ()
    phase_assignments: Mapping[str, PhaseAssignment] = field(default_factory=dict)
    synthetic: bool = False

    def __post_init__(self) -> None:
        for name in (
            "task_id",
            "title",
            "description",
            "definition_of_done",
            "repository",
            "requested_effort",
            "risk_level",
        ):
            validate_storage_text(getattr(self, name), name)
        for name in ("branch", "base_sha"):
            value = getattr(self, name)
            if value is not None:
                validate_storage_text(value, name)
        for name in ("require_verified_effort", "synthetic"):
            if type(getattr(self, name)) is not bool:
                raise BusinessRuleError(f"{name} must be a boolean")
        for name in ("acceptance_criteria", "context_paths", "allowed_write_paths"):
            values = getattr(self, name)
            if type(values) not in (list, tuple):
                raise BusinessRuleError(f"{name} must be a list of strings")
            for value in values:
                validate_storage_text(value, name)
            object.__setattr__(self, name, tuple(values))
        if not isinstance(self.phase_assignments, Mapping):
            raise BusinessRuleError("phase_assignments must be a mapping")
        object.__setattr__(
            self,
            "phase_assignments",
            validate_phase_assignments(self.phase_assignments),
        )

    @classmethod
    def from_mapping(cls, payload: object, *, summary: bool = False) -> TaskMetadata:
        """Validate JSON shape, with title-only compatibility for read projections."""
        if type(payload) is not dict:
            raise BusinessRuleError("task metadata must be an object")
        names = {item.name for item in fields(cls)}
        required = (
            {"title"}
            if summary
            else {
                "title",
                "description",
                "acceptance_criteria",
                "definition_of_done",
                "risk_level",
                "context_paths",
                "task_id",
                "repository",
                "requested_effort",
            }
        )
        if set(payload) - names or required - set(payload):
            raise BusinessRuleError("task metadata has unsupported or missing fields")
        for name in ("acceptance_criteria", "context_paths", "allowed_write_paths"):
            if name in payload and type(payload[name]) is not list:
                raise BusinessRuleError(f"{name} must be a list of strings")
        if (
            "phase_assignments" in payload
            and type(payload["phase_assignments"]) is not dict
        ):
            raise BusinessRuleError("phase_assignments must be an object")
        return cls(**payload)

    def to_mapping(self) -> dict[str, object]:
        payload = {item.name: getattr(self, item.name) for item in fields(self)}
        for name in ("acceptance_criteria", "context_paths", "allowed_write_paths"):
            payload[name] = list(payload[name])
        payload["phase_assignments"] = {
            key: {
                "agent": value.agent,
                "provider": value.provider,
                "model": value.model,
                "effort": value.effort,
            }
            for key, value in sorted(self.phase_assignments.items())
        }
        return payload

    def encode(self) -> str:
        return json.dumps(
            self.to_mapping(), sort_keys=True, separators=(",", ":"), allow_nan=False
        )


def _load_metadata_object(text: str) -> dict[str, object]:
    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise BusinessRuleError("duplicate task metadata key")
            result[key] = value
        return result

    try:
        payload = json.loads(text, object_pairs_hook=unique_object)
    except (TypeError, ValueError, RecursionError):
        raise BusinessRuleError("invalid task metadata JSON") from None
    if type(payload) is not dict:
        raise BusinessRuleError("task metadata must be an object")
    return payload


def decode_task_metadata(text: str, *, summary: bool = False) -> TaskMetadata:
    """Decode canonical metadata, rejecting duplicate JSON object keys."""
    return TaskMetadata.from_mapping(_load_metadata_object(text), summary=summary)


def decode_stored_task_metadata(
    text: str,
    *,
    summary: bool = False,
) -> tuple[TaskMetadata, str | None]:
    """Separate the existing one-shot retry marker from canonical contract fields."""
    payload = _load_metadata_object(text)
    if "resume_mode" in payload and payload["resume_mode"] != "retry_publish":
        raise BusinessRuleError("invalid persisted resume mode")
    resume_mode = payload.pop("resume_mode", None)
    return TaskMetadata.from_mapping(payload, summary=summary), resume_mode


def encode_stored_task_metadata(metadata: TaskMetadata, resume_mode: str | None) -> str:
    if resume_mode is None:
        return metadata.encode()
    if resume_mode != "retry_publish":
        raise BusinessRuleError("invalid persisted resume mode")
    payload = metadata.to_mapping()
    payload["resume_mode"] = resume_mode
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
