"""Layer: Infrastructure
Responsibility: Define immutable nonsecret Controller settings and reference rules.
Dependencies: Pydantic and canonical Domain dispatch identity validation; no IO.
"""

from __future__ import annotations

import re
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agent_workflow.domain.dispatch.identity import DispatchIdentity

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$", max_length=100)]
Text = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^\S(?:.*\S)?$")]
Image = Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]


def absolute_path(value: str) -> str:
    """Check canonical POSIX syntax without touching the filesystem."""
    if (
        not value.startswith("/")
        or value == "/"
        or any(part in {"", ".", ".."} for part in value[1:].split("/"))
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
        or any(char in value for char in "\\:$~")
    ):
        raise ValueError("invalid absolute path")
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
    access: Literal["read-only", "worker"]

    @model_validator(mode="after")
    def identity(self) -> Self:
        DispatchIdentity(self.app_id, self.installation_id, self.app_slug, self.bot_id)
        return self


class CredentialSettings(Settings):
    id: Name
    kind: Literal["github-app", "agent-auth"]
    env: str | None = None
    volume: str | None = None
    purpose: Literal["codex-auth"] | None = None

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
        elif (
            self.env is not None
            or self.volume is None
            or not re.fullmatch(
                r"agent-workflow-codex-auth-[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?",
                self.volume,
            )
            or self.purpose != "codex-auth"
        ):
            raise ValueError("invalid agent credential reference")
        return self


class AgentSettings(Settings):
    id: Name
    runtime: Name
    provider: Name
    model: Text
    effort: Text | None = None
    image: Image
    credential: Name


class RoleSettings(Settings):
    id: Name
    phase: Name
    agent: Name


class DispatchSettings(Settings):
    controller_identity: Name
    gate_required: bool
    worker_identity: Name
    role: Literal["dev"]
    phase: Literal["code"]
    timeout_seconds: Annotated[int, Field(ge=60, le=3600)]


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
    role = role_map[(dispatch.role, dispatch.phase)]
    agent = agent_map[role.agent]
    if credential_map[agent.credential].kind != "agent-auth":
        raise ValueError("agent credential required")
    if trusted_git.image == agent.image:
        raise ValueError("distinct immutable image pins required")
