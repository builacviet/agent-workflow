"""Layer: Infrastructure
Responsibility: Validate local Worker configuration, paths and credential separation.
Dependencies: Application request and runtime contracts, Domain workflow identity,
shared local Worker App credential validation, runtime and Controller GitHub adapters.
"""

import re
import stat
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath

from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.github_app_credentials import validate_worker_app_credentials
from agent_workflow.infrastructure.config.resolved_controller import (
    WorkerSettings,
    WorkerTaskSettings,
)
from agent_workflow.infrastructure.github.app_token import ControllerAppToken
from agent_workflow.infrastructure.github.client import GitHubClient
from agent_workflow.infrastructure.runtime.registry import (
    RuntimeRegistry,
    runtime_spec_from_config,
)

DENIED = {".git", ".secret", ".runtime", ".codex", ".env", "AGENTS.md"}
WINDOWS_DEVICES = {"con", "prn", "aux", "nul"} | {
    f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10)
}


def is_linked(path: Path) -> bool:
    info = path.lstat()
    return path.is_symlink() or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


LEGACY_CODEX_AUTH_VOLUME = "techlead-review-poc_codex_auth"
CODEX_AUTH_PURPOSE_LABEL = "org.agent-workflow.credential"
AGY_AUTH_PURPOSE_LABEL = "org.agent-workflow.purpose"
_DYNAMIC_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def validate_codex_auth_volume(value: object) -> str:
    """Accept only explicit project credential-volume names, never mount syntax."""
    if not isinstance(value, str) or (
        value != LEGACY_CODEX_AUTH_VOLUME
        and not re.fullmatch(
            r"agent-workflow-codex-auth-[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?", value
        )
    ):
        raise InvalidApplicationRequestError("approved Codex auth volume name required")
    return value


def validate_gemini_auth_env(value: object) -> str:
    """Accept only the approved Gemini API key environment variable name."""
    if type(value) is not str or value != "GEMINI_API_KEY":
        raise InvalidApplicationRequestError("approved Gemini API key env required")
    return value


def validate_agy_auth_volume(value: object) -> str:
    """Accept only explicit project Agy credential-volume names, never mount syntax."""
    if not isinstance(value, str) or not re.fullmatch(
        r"agent-workflow-[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?", value
    ):
        raise InvalidApplicationRequestError("approved Agy auth volume name required")
    return value


_RUNTIME_AUTH_VALIDATORS: Mapping[str, Callable[[WorkerSettings], str]] = {
    "codex": lambda config: validate_codex_auth_volume(config.codex_auth_volume),
    "gemini": lambda config: validate_gemini_auth_env(config.agent_auth_env),
    "agy": lambda config: validate_agy_auth_volume(config.codex_auth_volume),
}


def _is_allowed_runtime_template(path: PurePosixPath) -> bool:
    if len(path.parts) == 1 and path.parts[0] == ".env.example":
        return True
    return (
        len(path.parts) == 2
        and path.parts[0].casefold() == ".runtime"
        and (path.parts[1] == "README.md" or path.parts[1].endswith(".example"))
    )


def safe_path(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or "\\" in value
        or ":" in value
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or (
            not _is_allowed_runtime_template(path)
            and any(
                part.casefold() in {name.casefold() for name in DENIED}
                or part.casefold().startswith(".env")
                or part.endswith((" ", "."))
                or part.split(".")[0].casefold() in WINDOWS_DEVICES
                for part in path.parts
            )
        )
        or path.suffix.lower() in {".pem", ".key"}
    ):
        raise InvalidApplicationRequestError("unsafe coder path")
    return value


def independent_path(path: Path, *, directory: bool = False) -> None:
    forbidden = (
        "agent_workflow_v2",
        "workflow_console_v2",
        "workflow-console-v2",
    )
    for candidate in (path, path.resolve()):
        directories = candidate.parts if directory else candidate.parts[:-1]
        if any(part.casefold().startswith(forbidden) for part in directories):
            raise InvalidApplicationRequestError("v2 paths are forbidden")


def validate_image_ids(config: WorkerSettings) -> tuple[str, str]:
    """Require explicit, independent operator-approved worker image pins."""
    pins = tuple(
        getattr(config, key)
        for key in ("trusted_git_image_id", "agent_runtime_image_id")
    )
    if (
        any(
            not isinstance(pin, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", pin)
            for pin in pins
        )
        or pins[0] == pins[1]
    ):
        raise InvalidApplicationRequestError(
            "distinct immutable worker image IDs required"
        )
    return pins


def resolve_dynamic_task_settings(
    config: WorkerSettings,
    task_id: object,
    metadata: Mapping[str, object],
) -> WorkerTaskSettings:
    """Derive canonical worktree and write paths for a DB-claimed task fail-closed."""
    if (
        type(task_id) is not str
        or not _DYNAMIC_TASK_ID_RE.fullmatch(task_id)
        or ".." in task_id
    ):
        raise RuntimeContractError("unsafe dynamic task_id")
    try:
        safe_path(task_id)
    except InvalidApplicationRequestError:
        raise RuntimeContractError("unsafe dynamic task_id") from None
    if not isinstance(config.worktrees_root, str) or not config.worktrees_root.strip():
        raise RuntimeContractError("worktrees_root required for dynamic task")
    wt_root = Path(config.worktrees_root)
    if not wt_root.is_absolute() or is_linked(wt_root) or not wt_root.is_dir():
        raise RuntimeContractError("dedicated canonical worktrees_root required")
    wt_root_resolved = wt_root.resolve(strict=True)
    if str(wt_root_resolved) != str(wt_root):
        raise RuntimeContractError("noncanonical worktrees_root")
    worktree = f"{config.worktrees_root}/{task_id}"
    task_root = Path(worktree)
    if not task_root.is_absolute():
        raise RuntimeContractError("dedicated canonical dynamic worktree required")
    if task_root.exists() or task_root.is_symlink():
        if is_linked(task_root) or not task_root.is_dir():
            raise RuntimeContractError("dedicated canonical dynamic worktree required")
        task_root_resolved = task_root.resolve(strict=True)
    else:
        task_root_resolved = task_root.resolve(strict=False)
    if (
        not task_root_resolved.is_relative_to(wt_root_resolved)
        or task_root_resolved == wt_root_resolved
        or task_root_resolved.parent != wt_root_resolved
        or str(task_root_resolved) != str(task_root)
    ):
        raise RuntimeContractError("dynamic worktree escapes worktrees_root")
    try:
        independent_path(task_root_resolved, directory=True)
    except InvalidApplicationRequestError:
        raise RuntimeContractError("v2 paths are forbidden") from None
    raw_paths = metadata.get("allowed_write_paths")
    if (
        type(raw_paths) not in (list, tuple)
        or not raw_paths
        or not all(isinstance(prefix, str) for prefix in raw_paths)
        or len(set(raw_paths)) != len(raw_paths)
    ):
        raise RuntimeContractError("valid non-empty allowed_write_paths required")
    try:
        for prefix in raw_paths:
            safe_path(prefix)
    except InvalidApplicationRequestError:
        raise RuntimeContractError("unsafe allowed_write_paths entry") from None
    raw_handoff = metadata.get("handoff_path")
    if raw_handoff is None:
        handoff_path = f".handoff/{task_id}.md"
    elif isinstance(raw_handoff, str) and raw_handoff:
        handoff_path = raw_handoff
    else:
        raise RuntimeContractError("invalid handoff_path in task metadata")
    try:
        safe_path(handoff_path)
    except InvalidApplicationRequestError:
        raise RuntimeContractError("unsafe handoff_path in task metadata") from None
    return WorkerTaskSettings(
        worktree=worktree,
        write_paths=tuple(raw_paths),
        handoff_path=handoff_path,
    )


def validate_config(config: WorkerSettings) -> None:
    if type(config) is not WorkerSettings:
        raise InvalidApplicationRequestError("typed Worker settings required")
    if config.repository != REPOSITORY or (
        not config.tasks and not config.worktrees_root
    ):
        raise InvalidApplicationRequestError(
            "explicit repository and task allowlist or worktrees_root required"
        )
    if config.worktrees_root is not None:
        if (
            not isinstance(config.worktrees_root, str)
            or not config.worktrees_root.strip()
        ):
            raise InvalidApplicationRequestError(
                "dedicated canonical worktrees_root required"
            )
        wt_root = Path(config.worktrees_root)
        if not wt_root.is_absolute() or is_linked(wt_root) or not wt_root.is_dir():
            raise InvalidApplicationRequestError(
                "dedicated canonical worktrees_root required"
            )
        if wt_root.resolve() != wt_root:
            raise InvalidApplicationRequestError("noncanonical worktrees_root")
        independent_path(wt_root, directory=True)
    for key in ("pem", "scratch"):
        path = Path(getattr(config, key))
        if not path.is_absolute():
            raise InvalidApplicationRequestError("absolute operator paths required")
        independent_path(path, directory=key == "scratch")
    auth_validator = _RUNTIME_AUTH_VALIDATORS.get(config.runtime)
    if auth_validator is not None:
        auth_validator(config)
    validate_image_ids(config)
    if not isinstance(config.model, str) or not config.model.strip():
        raise InvalidApplicationRequestError("operator-selected model required")
    roots = set()
    for task in config.tasks.values():
        root = Path(task.worktree)
        if not root.is_absolute() or is_linked(root) or not root.is_dir():
            raise InvalidApplicationRequestError(
                "dedicated canonical worktree required"
            )
        if root.resolve() != root or root.resolve() in roots:
            raise InvalidApplicationRequestError("duplicate or noncanonical worktree")
        if not (root / ".git").is_file():
            raise InvalidApplicationRequestError("task requires linked Git worktree")
        independent_path(root, directory=True)
        roots.add(root.resolve())
        if not task.write_paths:
            raise InvalidApplicationRequestError(
                "explicit write path allowlist required"
            )
        for prefix in task.write_paths:
            safe_path(prefix)
    if (
        type(config.timeout_seconds) is not int
        or not 60 <= config.timeout_seconds <= 3600
    ):
        raise InvalidApplicationRequestError("invalid timeout")


def validate_dispatch_worker_config(
    config: WorkerSettings,
    registry: RuntimeRegistry,
) -> None:
    """Validate local settings only: no database, Docker or GitHub requests."""
    try:
        validate_config(config)
        # The approved registry is shared with the per-claim Worker.
        registry.validate_selection(
            runtime_spec_from_config(config),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )
        # Validate locally, independently of the trusted Worker's publication client.
        worker_pem = validate_worker_app_credentials(
            config.app_id,
            config.installation_id,
            Path(config.pem),
            config.app_slug,
            config.bot_id,
        )
        gate = config.controller_github_app
        if gate is None:
            raise InvalidApplicationRequestError("Controller settings required")
        controller = ControllerAppToken(
            app_id=gate.app_id,
            installation_id=gate.installation_id,
            pem_path=gate.pem,
            request_json=GitHubClient().request_json,
        )
        controller_pem = Path(gate.pem).resolve(strict=True)
        if (
            not controller_pem.is_file()
            or worker_pem == controller_pem
            or config.app_id == controller.app_id
            or config.installation_id == controller.installation_id
        ):
            raise InvalidApplicationRequestError(
                "separate Controller and Worker credentials required"
            )
        roots = [Path(config.scratch).resolve()] + [
            Path(task.worktree).resolve() for task in config.tasks.values()
        ]
        if config.worktrees_root is not None:
            roots.append(Path(config.worktrees_root).resolve())
        if any(
            pem.is_relative_to(root)
            for pem in (worker_pem, controller_pem)
            for root in roots
        ):
            raise InvalidApplicationRequestError(
                "App credentials must remain outside Worker paths"
            )
    except (
        KeyError,
        TypeError,
        ValueError,
        OSError,
        RuntimeAdmissionError,
        InvalidApplicationRequestError,
    ):
        raise InvalidApplicationRequestError(
            "invalid PostgreSQL dispatch Worker configuration"
        ) from None
