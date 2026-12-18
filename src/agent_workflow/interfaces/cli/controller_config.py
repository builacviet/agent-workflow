"""Layer: Interfaces/CLI
Responsibility: Read the canonical YAML Controller document for the selected mode.
Dependencies: AppConfig and filesystem paths; no resource construction.
"""

import re
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Literal

from agent_workflow.app_config import (
    AppConfig,
    ConfigurationError,
    ResolvedControllerSettings,
)

ImageResolver = Callable[[str], str]
_SHA256_IMAGE_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def _inspect_docker_image(image: str) -> str:
    """Resolve a local Docker image tag to its exact sha256 image ID."""
    result = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if result.returncode != 0:
        raise ValueError("docker image inspect failed")
    return result.stdout.strip()


def resolve_docker_image_id(
    image: str, *, resolver: ImageResolver | None = None
) -> str:
    """Pass through sha256 digests or resolve a Docker tag fail-closed."""
    if _SHA256_IMAGE_RE.fullmatch(image):
        return image
    inspect = _inspect_docker_image if resolver is None else resolver
    try:
        resolved = inspect(image).strip()
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        raise ConfigurationError(
            "invalid Controller selected-mode configuration"
        ) from None
    if not _SHA256_IMAGE_RE.fullmatch(resolved):
        raise ConfigurationError("invalid Controller selected-mode configuration")
    return resolved


def read_controller_config(
    path: Path,
    *,
    mode: Literal["ci", "dispatch"],
    image_resolver: ImageResolver | None = None,
) -> ResolvedControllerSettings:
    if path.suffix.lower() not in {".yaml", ".yml"}:
        raise ValueError("Controller configuration requires YAML")
    resolved = AppConfig.from_yaml(
        path.resolve(strict=True).read_text(encoding="utf-8-sig"), mode=mode
    ).resolve_controller(mode=mode)
    if mode != "dispatch" or resolved.worker is None:
        return resolved
    resolved_cache: dict[str, str] = {}

    def _resolve_cached(image: str) -> str:
        if image not in resolved_cache:
            resolved_cache[image] = resolve_docker_image_id(
                image, resolver=image_resolver
            )
        return resolved_cache[image]

    trusted_id = _resolve_cached(resolved.worker.trusted_git_image_id)
    agent_id = _resolve_cached(resolved.worker.agent_runtime_image_id)
    if trusted_id == agent_id:
        raise ConfigurationError("invalid Controller selected-mode configuration")
    worker = resolved.worker.model_copy(
        update={
            "trusted_git_image_id": trusted_id,
            "agent_runtime_image_id": agent_id,
        }
    )
    resolved_agents = tuple(
        agent.model_copy(update={"image": _resolve_cached(agent.image)})
        for agent in resolved.app_config.agents
    )
    app_config = resolved.app_config.model_copy(update={"agents": resolved_agents})
    return replace(resolved, app_config=app_config, worker=worker)
