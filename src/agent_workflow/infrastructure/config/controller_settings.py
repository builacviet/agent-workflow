"""Layer: Infrastructure
Responsibility: Define immutable nonsecret Controller settings and reference rules.
Dependencies: Pydantic and canonical Domain dispatch identity validation; no IO.
"""

from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from agent_workflow.domain.dispatch.identity import DispatchIdentity

_SHA256_IMAGE_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_DOCKER_TAG_RE = re.compile(
    r"^(?:[a-zA-Z0-9.-]+(?::[0-9]+)?/)?"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*"
    r":[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$"
)


def validate_image_ref(value: str) -> str:
    """Accept an immutable sha256 digest or an explicit repo:tag reference."""
    if value.startswith("sha256:"):
        if not _SHA256_IMAGE_RE.fullmatch(value):
            raise ValueError("invalid sha256 image digest")
        return value
    if not _DOCKER_TAG_RE.fullmatch(value):
        raise ValueError("invalid Docker image reference")
    return value


Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", max_length=100)]
Text = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^\S(?:.*\S)?$")]
Image = Annotated[
    str, Field(min_length=1, max_length=255), AfterValidator(validate_image_ref)
]


def absolute_path(value: str) -> str:
    """Check canonical POSIX or Windows drive path syntax without filesystem IO."""
    if value.startswith("/"):
        remainder = value[1:]
    elif (
        len(value) >= 3
        and value[0].isascii()
        and value[0].isalpha()
        and value[1:3] == ":/"
    ):
        remainder = value[3:]
    else:
        raise ValueError("invalid absolute path")
    if (
        not remainder
        or any(part in {"", ".", ".."} for part in remainder.split("/"))
        or any(ord(char) < 32 or ord(char) == 127 for char in remainder)
        or any(char in remainder for char in "\\:$~")
    ):
        raise ValueError("invalid absolute path")
    return value


def relative_path(value: str) -> str:
    """Validate repository references lexically; runtime owns physical admission."""
    denied = {".git", ".secret", ".runtime", ".codex", "agents.md"}
    devices = {"con", "prn", "aux", "nul"} | {
        f"{prefix}{number}" for prefix in ("com", "lpt") for number in range(1, 10)
    }
    parts = value.split("/")
    if (
        not value
        or len(value) > 4096
        or any(
            not re.fullmatch(r"[A-Za-z0-9_.-]+", part)
            or part in {".", ".."}
            or part.casefold() in denied
            or part.casefold().startswith(".env")
            or part.endswith(".")
            or part.split(".")[0].casefold() in devices
            for part in parts
        )
        or PurePosixPath(value).suffix.lower() in {".pem", ".key"}
    ):
        raise ValueError("invalid repository path")
    return value


def instruction_path(value: str) -> str:
    relative_path(value)
    if PurePosixPath(value).suffix != ".md":
        raise ValueError("Markdown instruction reference required")
    return value


class Settings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, hide_input_in_errors=True
    )


class SystemSettings(Settings):
    repository: Literal["builacviet/agent-workflow"]
    scratch: str

    _path = field_validator("scratch")(absolute_path)


class DatabaseSettings(Settings):
    env: Literal["PG_RUNTIME_DSN"]


class TrustedGitSettings(Settings):
    image: Image


class CISettings(Settings):
    controller_identity: Name
    gate_required: bool


class IdentitySettings(Settings):
    id: Name
    app_id: int
    installation_id: int
    app_slug: str
    bot_id: int
    credential: Name
    access: Literal["read-only", "worker", "review"]

    @model_validator(mode="after")
    def identity(self) -> Self:
        DispatchIdentity(self.app_id, self.installation_id, self.app_slug, self.bot_id)
        return self


class CredentialSettings(Settings):
    id: Name
    kind: Literal["github-app", "agent-auth"]
    env: str | None = None
    volume: str | None = None
    purpose: Name | None = None

    @model_validator(mode="after")
    def reference(self) -> Self:
        if self.kind == "github-app":
            if (
                self.env is None
                or not re.fullmatch(r"[A-Z][A-Z0-9_]*_KEY_FILE", self.env)
                or self.volume is not None
                or self.purpose is not None
            ):
                raise ValueError("invalid App credential reference")
            return self
        has_volume = self.volume is not None
        has_env = self.env is not None
        if self.purpose is None or has_volume == has_env:
            raise ValueError("invalid agent credential reference")
        if has_volume:
            assert self.volume is not None
            if not re.fullmatch(
                r"agent-workflow-[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?",
                self.volume,
            ):
                raise ValueError("invalid agent credential reference")
        else:
            assert self.env is not None
            if not re.fullmatch(
                r"[A-Z][A-Z0-9_]*_(?:API_KEY|TOKEN|AUTH_FILE)",
                self.env,
            ):
                raise ValueError("invalid agent credential reference")
        return self


class AgentSettings(Settings):
    id: Name
    identity_ref: Name
    runtime: Name
    provider: Name
    model: Text | None = None
    effort: Text | None = None
    enabled: bool = True
    default_model: Text | None = None
    default_effort: Text | None = None
    allowed_models: tuple[Text, ...] | None = None
    allowed_providers: tuple[Name, ...] | None = None
    image: Image
    credential: Name

    @field_validator("allowed_models", "allowed_providers", mode="before")
    @classmethod
    def _allowlists(cls, value: object) -> object:
        if isinstance(value, list):
            return tuple(value)
        return value

    @model_validator(mode="after")
    def _model_and_provider_policy(self) -> Self:
        if self.model is None and self.default_model is None:
            raise ValueError("model or default_model is required")
        if (
            self.model is not None
            and self.default_model is not None
            and self.model != self.default_model
        ):
            raise ValueError("conflicting model and default_model")
        if (
            self.effort is not None
            and self.default_effort is not None
            and self.effort != self.default_effort
        ):
            raise ValueError("conflicting effort and default_effort")
        if (
            self.allowed_models is not None
            and self.resolved_model not in self.allowed_models
        ):
            raise ValueError("model not in allowed_models")
        if (
            self.allowed_providers is not None
            and self.provider not in self.allowed_providers
        ):
            raise ValueError("provider not in allowed_providers")
        return self

    @property
    def resolved_model(self) -> str:
        value = self.default_model if self.default_model is not None else self.model
        assert value is not None
        return value

    @property
    def resolved_effort(self) -> str | None:
        return self.default_effort if self.default_effort is not None else self.effort


class RoleSettings(Settings):
    id: Name
    phase: Name
    agent: Name | None = None
    default_agent: Name | None = None
    role_instructions: str
    phase_instructions: str

    _instructions = field_validator("role_instructions", "phase_instructions")(
        instruction_path
    )

    @model_validator(mode="after")
    def _agent_reference(self) -> Self:
        if self.agent is None and self.default_agent is None:
            raise ValueError("agent or default_agent is required")
        if (
            self.agent is not None
            and self.default_agent is not None
            and self.agent != self.default_agent
        ):
            raise ValueError("conflicting agent and default_agent")
        return self

    @property
    def resolved_agent(self) -> str:
        value = self.default_agent if self.default_agent is not None else self.agent
        assert value is not None
        return value


class TaskSettings(Settings):
    id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")]
    worktree: str
    write_paths: Annotated[tuple[str, ...], Field(min_length=1)]
    handoff_path: str

    _worktree = field_validator("worktree")(absolute_path)
    _handoff = field_validator("handoff_path")(relative_path)

    @field_validator("write_paths", mode="before")
    @classmethod
    def paths(cls, value: object) -> object:
        if isinstance(value, list):
            return tuple(value)
        return value

    @model_validator(mode="after")
    def allowlist(self) -> Self:
        for path in self.write_paths:
            relative_path(path)
        if len(set(self.write_paths)) != len(self.write_paths):
            raise ValueError("duplicate write path")
        return self


class DispatchSettings(Settings):
    controller_identity: Name
    gate_required: bool
    worker_identity: Name
    role: Literal["dev"]
    phase: Literal["code"]
    timeout_seconds: Annotated[int, Field(ge=60, le=3600)]
    worktrees_root: str | None = None
    tasks: tuple[TaskSettings, ...] = ()

    @field_validator("worktrees_root")
    @classmethod
    def _validate_worktrees_root(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return absolute_path(value)

    @field_validator("tasks", mode="before")
    @classmethod
    def task_sequence(cls, value: object) -> object:
        if isinstance(value, list):
            return tuple(value)
        return value

    @model_validator(mode="after")
    def unique_tasks(self) -> Self:
        if self.worktrees_root is None and not self.tasks:
            raise ValueError("dispatch tasks or worktrees_root is required")
        if len({item.id for item in self.tasks}) != len(self.tasks) or len(
            {item.worktree for item in self.tasks}
        ) != len(self.tasks):
            raise ValueError("duplicate task or worktree")
        return self


def validate_references(
    *,
    ci: CISettings | None,
    dispatch: DispatchSettings | None,
    trusted_git: TrustedGitSettings | None,
    identities: tuple[IdentitySettings, ...],
    credentials: tuple[CredentialSettings, ...],
    agents: tuple[AgentSettings, ...],
    roles: tuple[RoleSettings, ...],
    mode: Literal["ci", "dispatch"],
) -> None:
    """Resolve only selected-mode references, without credentials or providers."""
    identity_map = {item.id: item for item in identities}
    credential_map = {item.id: item for item in credentials}
    agent_map = {item.id: item for item in agents}
    role_map = {(item.id, item.phase): item for item in roles}
    if any(
        len(items) != len(keys)
        for items, keys in (
            (identities, identity_map),
            (credentials, credential_map),
            (agents, agent_map),
            (roles, role_map),
        )
    ):
        raise ValueError("duplicate configuration IDs")
    # Conflicting identity and credential declarations are always invalid.
    for attribute in ("app_id", "installation_id", "app_slug", "bot_id", "credential"):
        if len({getattr(item, attribute) for item in identities}) != len(identities):
            raise ValueError("conflicting identity references")
    references = [(item.env, item.volume) for item in credentials]
    if len(set(references)) != len(references):
        raise ValueError("conflicting credential references")
    role_instructions: dict[str, str] = {}
    for role in roles:
        if (
            role.id in role_instructions
            and role_instructions[role.id] != role.role_instructions
        ):
            raise ValueError("conflicting role instruction references")
        role_instructions[role.id] = role.role_instructions
    selected = ci if mode == "ci" else dispatch
    if selected is None:
        raise ValueError("selected mode settings required")
    controller = identity_map[selected.controller_identity]
    if (
        controller.access != "read-only"
        or credential_map[controller.credential].kind != "github-app"
    ):
        raise ValueError("read-only Controller identity required")
    if mode == "ci":
        return
    if dispatch is None or trusted_git is None:
        raise ValueError("dispatch settings required")
    worker = identity_map[dispatch.worker_identity]
    if (
        worker.access != "worker"
        or credential_map[worker.credential].kind != "github-app"
    ):
        raise ValueError("separate Worker identity required")
    if (techlead := identity_map.get("techlead")) is not None:
        if (
            techlead.access != "review"
            or credential_map[techlead.credential].kind != "github-app"
        ):
            raise ValueError("review Tech Lead identity required")
    for declared_role in roles:
        if declared_role.resolved_agent not in agent_map:
            raise ValueError("unknown role agent reference")
    role = role_map[(dispatch.role, dispatch.phase)]
    agent = agent_map[role.resolved_agent]
    if not agent.enabled:
        raise ValueError("selected agent is disabled")
    if agent.identity_ref != worker.id:
        raise ValueError("selected agent and Worker identity must agree")
    if credential_map[agent.credential].kind != "agent-auth":
        raise ValueError("agent credential required")
    if trusted_git.image == agent.image:
        raise ValueError("distinct immutable image pins required")
