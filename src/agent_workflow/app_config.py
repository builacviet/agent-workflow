"""Layer: Infrastructure
Responsibility: Provide canonical validated settings for composition boundaries.
Dependencies: Pydantic, configuration schemas and existing validation contracts.

Settings are read when from_env() is called, not at import time. No implicit
.env loading: deployment injects process environment; disposable local tests
may set their environment explicitly.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from agent_workflow.application.techlead.validators import notion_uuid
from agent_workflow.infrastructure.config.controller_settings import (
    AgentSettings,
    CISettings,
    CredentialSettings,
    DatabaseSettings,
    DispatchSettings,
    IdentitySettings,
    RoleSettings,
    SystemSettings,
    TrustedGitSettings,
    absolute_path,
    validate_references,
)
from agent_workflow.infrastructure.config.resolved_controller import (
    GitHubSettings as GitHubSettings,
)
from agent_workflow.infrastructure.config.resolved_controller import (
    ResolvedControllerSettings as ResolvedControllerSettings,
)
from agent_workflow.infrastructure.config.resolved_controller import (
    WorkerSettings as WorkerSettings,
)
from agent_workflow.infrastructure.config.resolved_controller import (
    WorkerTaskSettings as WorkerTaskSettings,
)
from agent_workflow.infrastructure.config.yaml_loader import (
    ConfigurationError,
    load_yaml,
)
from agent_workflow.sandbox_state_paths import validate_sandbox_state_dir


def validate_pg_runtime_dsn(value: object) -> str:
    """Accept only an unambiguous, credentialed TCP psycopg URL."""
    try:
        if (
            not isinstance(value, str)
            or not value
            or re.search(r"\s|[?#\\\\]|%(?![0-9a-fA-F]{2})", value)
        ):
            raise ValueError
        url = urlsplit(value)
        if (
            url.scheme != "postgresql+psycopg"
            or not url.hostname
            or not url.username
            or not url.password
            or not url.path.startswith("/")
            or not url.path[1:]
            or "/" in url.path[1:]
            or url.query
            or url.fragment
            or url.netloc.count("@") != 1
            or url.netloc.split("@")[0].count(":") != 1
            or (url.port is not None and not 1 <= url.port <= 65535)
            or "/" in unquote(url.path[1:])
            or "%" in url.hostname
            or "," in url.hostname
        ):
            raise ValueError
        for part in (url.username, url.password, url.path[1:]):
            decoded = unquote(part, errors="strict")
            if not decoded.strip() or any(
                ord(c) < 32 or ord(c) == 127 for c in decoded
            ):
                raise ValueError
    except (ValueError, TypeError, UnicodeError):
        raise ValueError(
            "PG_RUNTIME_DSN must be an explicit PostgreSQL psycopg TCP URL "
            "with user, password and database"
        ) from None
    return value


class AppConfig(BaseModel):
    """Typed, immutable settings object; extend here during Config Cleanup."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    ci_gate_required: StrictBool = True
    pg_runtime_dsn: str | None = Field(default=None, repr=False)
    sandbox_state_dir: Path = Field(
        default_factory=lambda: Path.home() / ".agent-workflow" / "sandbox-fences"
    )

    # Optional for existing environment-based callers; required by from_yaml.
    version: Literal[1] | None = None
    system: SystemSettings | None = None
    database: DatabaseSettings | None = None
    trusted_git: TrustedGitSettings | None = None
    ci: CISettings | None = None
    identities: tuple[IdentitySettings, ...] = ()
    credentials: tuple[CredentialSettings, ...] = ()
    agents: tuple[AgentSettings, ...] = ()
    roles: tuple[RoleSettings, ...] = ()
    dispatch: DispatchSettings | None = None

    @classmethod
    def from_yaml(cls, text: str, *, mode: Literal["ci", "dispatch"]) -> AppConfig:
        """Parse nonsecret YAML without activating any runtime consumers."""
        try:
            if mode not in {"ci", "dispatch"}:
                raise ValueError
            config = cls(**load_yaml(text))
            if (
                mode == "dispatch"
                and "sandbox_state_dir" not in config.model_fields_set
            ):
                raise ValueError("explicit durable sandbox state path required")
            validate_references(
                ci=config.ci,
                dispatch=config.dispatch,
                trusted_git=config.trusted_git,
                identities=config.identities,
                credentials=config.credentials,
                agents=config.agents,
                roles=config.roles,
                mode=mode,
            )
            selected = config.ci if mode == "ci" else config.dispatch
            return config.model_copy(
                update={"ci_gate_required": selected.gate_required}
            )
        except (ValueError, TypeError, KeyError):
            pass
        raise ConfigurationError("invalid Controller YAML configuration")

    def __init__(self, **data: object) -> None:
        if data.get("pg_runtime_dsn") is not None:
            validate_pg_runtime_dsn(data["pg_runtime_dsn"])
        super().__init__(**data)

    def resolve_controller(
        self, *, mode: Literal["ci", "dispatch"]
    ) -> ResolvedControllerSettings:
        """Resolve canonical YAML references at the Controller startup boundary."""
        return resolve_controller_settings(self, mode=mode)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "AppConfig":
        source = os.environ if environ is None else environ
        value = source.get("WFC_CI_GATE_REQUIRED", "1")
        if value not in {"0", "1"}:
            raise ValueError("WFC_CI_GATE_REQUIRED must be 0 or 1")
        dsn = source.get("PG_RUNTIME_DSN")
        if dsn is not None:
            validate_pg_runtime_dsn(dsn)
        state = source.get("WFC_SANDBOX_STATE_DIR")
        try:
            options: dict[str, object] = {
                "ci_gate_required": value == "1",
                "pg_runtime_dsn": dsn,
            }
            if state is not None:
                options["sandbox_state_dir"] = Path(state)
            config = cls(**options)
            validate_sandbox_state_dir(config.sandbox_state_dir)
        except (ValueError, TypeError, OSError):
            raise ValueError(
                "WFC_SANDBOX_STATE_DIR must be a safe, durable local directory"
            ) from None
        return config

    @classmethod
    def for_local_task_authorization(
        cls, environ: Mapping[str, str] | None = None
    ) -> AppConfig:
        """Read PostgreSQL settings for explicit loopback-only provisioning."""
        source = os.environ if environ is None else environ
        dsn = source.get("PG_RUNTIME_DSN")
        if dsn is None:
            raise ValueError("PG_RUNTIME_DSN is required")
        config = cls(pg_runtime_dsn=dsn)
        if urlsplit(dsn).hostname not in {"127.0.0.1", "::1"}:
            raise ValueError("PG_RUNTIME_DSN must target 127.0.0.1 or ::1")
        if source.get("PGHOSTADDR") or source.get("PGSERVICE"):
            raise ValueError(
                "PGHOSTADDR and PGSERVICE are unsupported for local provisioning"
            )
        return config

    def resolve_techlead_github(
        self,
        environ: Mapping[str, str] | None = None,
    ) -> TechLeadGitHubConfig | None:
        """Resolve opt-in Tech Lead GitHub App settings from identities.techlead."""
        identity = next(
            (item for item in self.identities if item.id == "techlead"), None
        )
        if identity is None:
            return None
        source = os.environ if environ is None else environ
        credential = next(
            (item for item in self.credentials if item.id == identity.credential), None
        )
        if (
            identity.access != "review"
            or credential is None
            or credential.kind != "github-app"
            or credential.env is None
        ):
            raise ValueError("Tech Lead GitHub connection disabled or invalid")
        raw_key_file = source.get(credential.env, "")
        if not raw_key_file:
            return None
        try:
            if (
                not re.fullmatch(
                    r"[a-z0-9](?:[a-z0-9-]{0,98}[a-z0-9])?", identity.app_slug
                )
                or identity.app_slug == "builacviet-wfc-coder"
                or str(identity.installation_id)
                == source.get("WFC_CONTROLLER_INSTALLATION_ID")
            ):
                raise ValueError
            return TechLeadGitHubConfig(
                app_id=identity.app_id,
                installation_id=identity.installation_id,
                app_slug=identity.app_slug,
                bot_id=identity.bot_id,
                key_file=_secret_file(raw_key_file),
            )
        except ValueError:
            raise ValueError(
                "Tech Lead GitHub connection disabled or invalid"
            ) from None

    @staticmethod
    def techlead_github(
        environ: Mapping[str, str] | None = None,
    ) -> TechLeadGitHubConfig:
        """Load independent settings only for an authorized GitHub tool call."""
        source = os.environ if environ is None else environ
        try:
            slug = source["TECHLEAD_GITHUB_APP_SLUG"]
            installation_id = _github_id(source["TECHLEAD_GITHUB_INSTALLATION_ID"])
            if (
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,98}[a-z0-9])?", slug)
                or slug == "builacviet-wfc-coder"
                or str(installation_id) == source.get("WFC_CONTROLLER_INSTALLATION_ID")
            ):
                raise ValueError
            return TechLeadGitHubConfig(
                app_id=_github_id(source["TECHLEAD_GITHUB_APP_ID"]),
                installation_id=installation_id,
                app_slug=slug,
                bot_id=_github_id(source["TECHLEAD_GITHUB_BOT_ID"]),
                key_file=_secret_file(source["TECHLEAD_GITHUB_KEY_FILE"]),
            )
        except (KeyError, ValueError):
            raise ValueError(
                "Tech Lead GitHub connection disabled or invalid"
            ) from None

    @staticmethod
    def techlead_notion(
        environ: Mapping[str, str] | None = None,
    ) -> TechLeadNotionConfig:
        """Load independent settings only for an authorized Notion tool call."""
        source = os.environ if environ is None else environ
        try:
            return TechLeadNotionConfig(
                bot_id=_notion_id(source["TECHLEAD_NOTION_BOT_ID"]),
                token_file=_secret_file(source["TECHLEAD_NOTION_TOKEN_FILE"]),
            )
        except (KeyError, ValueError):
            raise ValueError(
                "Tech Lead Notion connection disabled or invalid"
            ) from None


def _github_id(raw: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]{0,18}", raw) or int(raw) > 2**63 - 1:
        raise ValueError
    return int(raw)


def _notion_id(raw: str) -> str:
    normalized = notion_uuid(raw)
    if normalized is None:
        raise ValueError
    return normalized


def _secret_file(raw: str) -> Path:
    path = Path(raw)
    if not path.is_absolute() or ".." in path.parts or raw.startswith(("//", "\\\\")):
        raise ValueError
    return path


@dataclass(frozen=True)
class TechLeadGitHubConfig:
    app_id: int
    installation_id: int
    app_slug: str
    bot_id: int
    key_file: Path = field(repr=False)

    @property
    def bot_login(self) -> str:
        return f"{self.app_slug}[bot]"


@dataclass(frozen=True)
class TechLeadNotionConfig:
    bot_id: str
    token_file: Path = field(repr=False)


def resolve_controller_settings(
    config: AppConfig,
    *,
    mode: Literal["ci", "dispatch"],
    environ: Mapping[str, str] | None = None,
) -> ResolvedControllerSettings:
    """Resolve only selected secrets; never read keys, instructions or worker files."""
    source = os.environ if environ is None else environ
    try:
        validate_references(
            ci=config.ci,
            dispatch=config.dispatch,
            trusted_git=config.trusted_git,
            identities=config.identities,
            credentials=config.credentials,
            agents=config.agents,
            roles=config.roles,
            mode=mode,
        )
        selected = config.ci if mode == "ci" else config.dispatch
        if mode not in {"ci", "dispatch"} or selected is None:
            raise ValueError
        # These legacy overrides belong to from_env callers, never YAML commands.
        if any(
            key in source for key in ("WFC_CI_GATE_REQUIRED", "WFC_SANDBOX_STATE_DIR")
        ):
            raise ValueError
        dsn = validate_pg_runtime_dsn(source["PG_RUNTIME_DSN"])
        identities = {item.id: item for item in config.identities}
        credentials = {item.id: item for item in config.credentials}

        def github(identity: IdentitySettings) -> GitHubSettings:
            credential = credentials[identity.credential]
            path = absolute_path(source[credential.env])
            if Path(path).suffix.lower() != ".pem" or not Path(path).is_file():
                raise ValueError
            return GitHubSettings(
                app_id=identity.app_id,
                installation_id=identity.installation_id,
                app_slug=identity.app_slug,
                bot_id=identity.bot_id,
                pem=path,
            )

        controller = github(identities[selected.controller_identity])
        app_config = config.model_copy(
            update={"pg_runtime_dsn": dsn, "ci_gate_required": selected.gate_required}
        )
        worker = None
        if mode == "dispatch":
            dispatch = config.dispatch
            role = next(
                item
                for item in config.roles
                if (item.id, item.phase) == ("dev", "code")
            )
            agent = next(
                item for item in config.agents if item.id == role.resolved_agent
            )
            agent_credential = credentials[agent.credential]
            worker_app = github(identities[dispatch.worker_identity])
            worker = WorkerSettings(
                repository=config.system.repository,
                scratch=config.system.scratch,
                app_id=worker_app.app_id,
                installation_id=worker_app.installation_id,
                app_slug=worker_app.app_slug,
                bot_id=worker_app.bot_id,
                pem=worker_app.pem,
                controller_github_app=controller,
                runtime=agent.runtime,
                provider=agent.provider,
                model=agent.resolved_model,
                effort=agent.resolved_effort,
                trusted_git_image_id=config.trusted_git.image,
                agent_runtime_image_id=agent.image,
                codex_auth_volume=agent_credential.volume or "",
                agent_auth_env=agent_credential.env,
                worktrees_root=dispatch.worktrees_root,
                timeout_seconds=dispatch.timeout_seconds,
                tasks={
                    task.id: WorkerTaskSettings(
                        worktree=task.worktree,
                        write_paths=task.write_paths,
                        handoff_path=task.handoff_path,
                    )
                    for task in dispatch.tasks
                },
            )
        return ResolvedControllerSettings(
            app_config=app_config, controller=controller, worker=worker
        )
    except (KeyError, ValueError, TypeError, OSError, StopIteration):
        pass
    raise ConfigurationError("invalid Controller selected-mode configuration")
