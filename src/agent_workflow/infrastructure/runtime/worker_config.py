"""Layer: Infrastructure
Responsibility: Validate local Worker configuration, paths and credential separation.
Dependencies: Application request and runtime contracts, Domain workflow identity,
shared local Worker App credential validation, runtime and Controller GitHub adapters.
"""

import hashlib
import re
from pathlib import Path, PurePosixPath

from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
)
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.github_app_credentials import validate_worker_app_credentials
from agent_workflow.infrastructure.config.resolved_controller import WorkerSettings
from agent_workflow.infrastructure.github.app_token import ControllerAppToken
from agent_workflow.infrastructure.github.client import GitHubClient
from agent_workflow.infrastructure.runtime.registry import (
    RuntimeRegistry,
    runtime_spec_from_config,
)
from agent_workflow.infrastructure.runtime.workspace import is_linked

DENIED = {".git", ".secret", ".runtime", ".codex", ".env", "AGENTS.md"}
WINDOWS_DEVICES = {"con", "prn", "aux", "nul"} | {
    f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10)
}


LEGACY_CODEX_AUTH_VOLUME = "techlead-review-poc_codex_auth"
CODEX_AUTH_PURPOSE_LABEL = "org.agent-workflow.credential"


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


def safe_path(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or "\\" in value
        or ":" in value
        or any(part in {"", ".", ".."} for part in value.split("/"))
        or any(
            part.casefold() in {name.casefold() for name in DENIED}
            or part.casefold().startswith(".env")
            or part.endswith((" ", "."))
            or part.split(".")[0].casefold() in WINDOWS_DEVICES
            for part in path.parts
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


def validate_config(config: WorkerSettings) -> None:
    if type(config) is not WorkerSettings:
        raise InvalidApplicationRequestError("typed Worker settings required")
    if config.repository != REPOSITORY or not config.tasks:
        raise InvalidApplicationRequestError(
            "explicit repository and task allowlist required"
        )
    for key in ("pem", "scratch"):
        path = Path(getattr(config, key))
        if not path.is_absolute():
            raise InvalidApplicationRequestError("absolute operator paths required")
        independent_path(path, directory=key == "scratch")
    if config.runtime == "codex":
        profile = Path(config.seccomp_profile)
        if not profile.is_absolute() or not profile.is_file() or profile.is_symlink():
            raise InvalidApplicationRequestError(
                "absolute independent seccomp profile required"
            )
        independent_path(profile)
        if hashlib.sha256(profile.read_bytes()).hexdigest() != config.seccomp_sha256:
            raise InvalidApplicationRequestError("seccomp profile digest mismatch")
        validate_codex_auth_volume(config.codex_auth_volume)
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
        if str(root.resolve()) != str(root) or root.resolve() in roots:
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
