"""Layer: Interfaces/CLI
Responsibility: Read the canonical YAML Controller document for the selected mode.
Dependencies: AppConfig and filesystem paths; no resource construction.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import re
import subprocess
from typing import Literal

from agent_workflow.app_config import AppConfig, ResolvedControllerSettings
from agent_workflow.infrastructure.config.controller_settings import image_reference
from agent_workflow.infrastructure.config.yaml_loader import ConfigurationError

_SHA256_IMAGE_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def _docker_image_inspect(tag: str) -> str:
    result = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", tag],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    return result.stdout.strip()


def resolve_image_tag(
    image: str, *, inspect: Callable[[str], str] | None = None
) -> str:
    """Resolve a valid Docker image tag to an immutable sha256 digest."""
    try:
        validated = image_reference(image)
        if _SHA256_IMAGE_RE.fullmatch(validated):
            return validated
        resolver = _docker_image_inspect if inspect is None else inspect
        digest = resolver(validated).strip()
        if not _SHA256_IMAGE_RE.fullmatch(digest):
            raise ValueError("resolved image is not a sha256 digest")
        return digest
    except (ValueError, TypeError, OSError, subprocess.SubprocessError):
        pass
    raise ConfigurationError("invalid Controller image reference")


def read_controller_config(
    path: Path,
    *,
    mode: Literal["ci", "dispatch"],
    image_resolver: Callable[[str], str] | None = None,
) -> ResolvedControllerSettings:
    if path.suffix.lower() not in {".yaml", ".yml"}:
        raise ValueError("Controller configuration requires YAML")
    resolved = AppConfig.from_yaml(
        path.resolve(strict=True).read_text(encoding="utf-8-sig"), mode=mode
    ).resolve_controller(mode=mode)
    if mode == "dispatch" and resolved.worker is not None:
        trusted_git_image = resolve_image_tag(
            resolved.worker.trusted_git_image_id, inspect=image_resolver
        )
        agent_runtime_image = resolve_image_tag(
            resolved.worker.agent_runtime_image_id, inspect=image_resolver
        )
        if trusted_git_image == agent_runtime_image:
            raise ConfigurationError("distinct immutable image pins required")
        worker = resolved.worker.model_copy(
            update={
                "trusted_git_image_id": trusted_git_image,
                "agent_runtime_image_id": agent_runtime_image,
            }
        )
        return ResolvedControllerSettings(
            app_config=resolved.app_config,
            controller=resolved.controller,
            worker=worker,
        )
    return resolved
