"""Layer: Infrastructure
Responsibility: Define typed settings for resolved Controller dependency references.
Dependencies: Canonical settings and AppConfig annotations; no IO or environment access.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

from pydantic import Field, field_validator

if TYPE_CHECKING:
    from agent_workflow.app_config import AppConfig
from agent_workflow.infrastructure.config.controller_settings import (
    Settings,
)


class GitHubSettings(Settings):
    app_id: int
    installation_id: int
    app_slug: str
    bot_id: int
    pem: str = Field(repr=False)


class WorkerTaskSettings(Settings):
    worktree: str
    write_paths: tuple[str, ...]
    handoff_path: str


class WorkerSettings(Settings):
    """Resolved selected Worker only; no environment access or provider activation."""

    repository: str = "builacviet/agent-workflow"
    app_id: int = 0
    installation_id: int = 0
    app_slug: str = ""
    bot_id: int = 0
    pem: str = Field(default="", repr=False)
    scratch: str = ""
    runtime: str = "codex"
    provider: str = "openai"
    model: str = ""
    effort: str | None = None
    trusted_git_image_id: str = ""
    agent_runtime_image_id: str = ""
    codex_auth_volume: str = ""
    agent_auth_env: str | None = None
    worktrees_root: str | None = None
    seccomp_profile: str = ""
    seccomp_sha256: str = ""
    timeout_seconds: int = 1800
    tasks: Mapping[str, WorkerTaskSettings] = Field(default_factory=dict)
    controller_github_app: GitHubSettings | None = None

    @field_validator("tasks")
    @classmethod
    def immutable_tasks(
        cls, value: Mapping[str, WorkerTaskSettings]
    ) -> Mapping[str, WorkerTaskSettings]:
        return MappingProxyType(dict(value))


@dataclass(frozen=True)
class ResolvedControllerSettings:
    app_config: AppConfig = field(repr=False)
    controller: GitHubSettings
    worker: WorkerSettings | None = None
