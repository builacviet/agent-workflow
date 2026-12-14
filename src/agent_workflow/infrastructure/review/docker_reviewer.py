"""Layer: Infrastructure
Responsibility: Execute an ephemeral read-only TL reviewer container with zero GitHub/DB credentials.
Dependencies: Application review/runtime contracts, wire protocol, YAML agent/credential settings, subprocess.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.review.bundle import (
    ReviewExecutionRequest,
    ReviewVerdictPayload,
)
from agent_workflow.application.runtime.dtos import RuntimeSpec
from agent_workflow.contracts.agent_runtime import (
    WIRE_VERSION,
    AgentSpec,
    ExecuteAgentRequest,
    encode_request,
)
from agent_workflow.infrastructure.config.controller_settings import (
    AgentSettings,
    CredentialSettings,
)

CONTAINER_BUNDLE_PATH = "/run/review/review_bundle.json"
DEFAULT_REVIEW_TIMEOUT_SECONDS = 300

_FORBIDDEN_ENV_KEYS = frozenset(
    {
        "PG_RUNTIME_DSN",
        "DATABASE_URL",
        "GITHUB_TOKEN",
        "GH_TOKEN",
    }
)

SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]


def _resolve_agent_and_credential(
    spec: RuntimeSpec,
    agents: tuple[AgentSettings, ...],
    credentials: tuple[CredentialSettings, ...],
) -> tuple[AgentSettings, CredentialSettings]:
    matches = []
    for agent in agents:
        if spec.agent_id is not None and agent.id != spec.agent_id:
            continue
        if agent.enabled is not True or agent.runtime != spec.runtime:
            continue
        provider_ok = (
            spec.provider in agent.allowed_providers
            if agent.allowed_providers is not None
            else spec.provider == agent.provider
        )
        model_ok = (
            spec.model in agent.allowed_models
            if agent.allowed_models is not None
            else spec.model == agent.resolved_model
        )
        if provider_ok and model_ok:
            matches.append(agent)

    if not matches:
        raise RuntimeAdmissionError(
            "no enabled catalog agent matches reviewer RuntimeSpec"
        )
    if len(matches) > 1:
        raise RuntimeAdmissionError(
            "multiple catalog agents match reviewer RuntimeSpec"
        )

    agent = matches[0]
    credential_map = {item.id: item for item in credentials}
    credential = credential_map.get(agent.credential)
    if credential is None:
        raise RuntimeAdmissionError("missing configured reviewer agent-auth credential")
    if credential.kind != "agent-auth":
        raise RuntimeAdmissionError(
            "reviewer container may only use agent-auth credentials"
        )
    return agent, credential


def _dispatch_id_for_attempt(attempt_id: str) -> str:
    return hashlib.sha256(attempt_id.encode("utf-8")).hexdigest()[:32]


class EphemeralDockerReviewExecutor:
    """Launch an ephemeral --rm container with review_bundle.json mounted read-only."""

    def __init__(
        self,
        *,
        agents: tuple[AgentSettings, ...],
        credentials: tuple[CredentialSettings, ...] = (),
        timeout_seconds: int = DEFAULT_REVIEW_TIMEOUT_SECONDS,
        runner: SubprocessRunner = subprocess.run,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        if type(timeout_seconds) is not int or not 30 <= timeout_seconds <= 3600:
            raise InvalidApplicationRequestError("invalid reviewer timeout")
        self._agents = agents
        self._credentials = credentials
        self._timeout_seconds = timeout_seconds
        self._runner = runner
        self._environ = os.environ if environ is None else environ

    def build_docker_command(
        self,
        request: ReviewExecutionRequest,
        *,
        agent: AgentSettings,
        credential: CredentialSettings | None,
    ) -> list[str]:
        bundle_path = request.bundle_path
        if (
            not isinstance(bundle_path, Path)
            or not bundle_path.is_absolute()
            or bundle_path.is_symlink()
            or not bundle_path.is_file()
        ):
            raise InvalidApplicationRequestError(
                "review_bundle.json must be an existing non-symlink absolute file"
            )

        args: list[str] = [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=256",
            "--memory=1g",
            "--cpus=1",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,size=64m",
            "--mount",
            f"type=bind,src={bundle_path},dst={CONTAINER_BUNDLE_PATH},readonly",
            "-i",
            "--env",
            f"WFC_REVIEW_BUNDLE={CONTAINER_BUNDLE_PATH}",
            "--env",
            f"WFC_REVIEW_MODEL={request.runtime_spec.model}",
            "--env",
            f"WFC_RUNTIME_SECONDS={self._timeout_seconds}",
        ]

        if credential is not None:
            if credential.kind != "agent-auth":
                raise RuntimeAdmissionError(
                    "forbidden non-agent credential for reviewer container"
                )
            if credential.volume:
                args += [
                    "--mount",
                    f"type=volume,src={credential.volume},dst=/run/agent-auth,readonly",
                ]
            elif credential.env:
                if credential.env in _FORBIDDEN_ENV_KEYS or credential.env.endswith(
                    "_KEY_FILE"
                ):
                    raise RuntimeAdmissionError(
                        "forbidden credential env for reviewer container"
                    )
                value = self._environ.get(credential.env)
                if not isinstance(value, str) or not value:
                    raise RuntimeAdmissionError(
                        f"missing required agent-auth credential env: {credential.env}"
                    )
                args += ["--env", credential.env]

        args += [agent.image, "review"]
        return args

    def _sanitized_runner_env(
        self, credential: CredentialSettings | None
    ) -> dict[str, str]:
        sanitized = {
            key: value
            for key, value in self._environ.items()
            if key not in _FORBIDDEN_ENV_KEYS and not key.endswith("_KEY_FILE")
        }
        if credential is not None and credential.env:
            value = self._environ.get(credential.env)
            if not isinstance(value, str) or not value:
                raise RuntimeAdmissionError(
                    f"missing required agent-auth credential env: {credential.env}"
                )
            sanitized[credential.env] = value
        return sanitized

    def execute(self, request: ReviewExecutionRequest) -> ReviewVerdictPayload:
        agent, credential = _resolve_agent_and_credential(
            request.runtime_spec, self._agents, self._credentials
        )
        cmd = self.build_docker_command(request, agent=agent, credential=credential)
        runner_env = self._sanitized_runner_env(credential)

        wire_request = ExecuteAgentRequest(
            version=WIRE_VERSION,
            dispatch_id=_dispatch_id_for_attempt(request.attempt_id),
            input_sha=request.reviewed_head_sha,
            spec=AgentSpec(
                runtime=request.runtime_spec.runtime,
                provider=request.runtime_spec.provider,
                model=request.runtime_spec.model,
                effort=request.runtime_spec.effort,
            ),
            role="tl-reviewer",
            prompt=f"Review staged evidence bundle at {CONTAINER_BUNDLE_PATH} and emit JSON verdict.",
            deadline=time.time() + self._timeout_seconds,
        )
        stdin_payload = encode_request(wire_request)

        try:
            completed = self._runner(
                cmd,
                input=stdin_payload,
                env=runner_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeContractError(
                "ephemeral reviewer container timed out"
            ) from None
        except OSError as exc:
            raise RuntimeContractError(
                f"failed to launch ephemeral reviewer container: {exc}"
            ) from None

        if completed.returncode != 0:
            raise RuntimeContractError(
                f"ephemeral reviewer container exited with status {completed.returncode}"
            )

        try:
            parsed = json.loads(completed.stdout)
        except (TypeError, ValueError):
            raise RuntimeContractError(
                "ephemeral reviewer returned non-JSON verdict payload"
            ) from None
        if not isinstance(parsed, Mapping):
            raise RuntimeContractError(
                "ephemeral reviewer verdict payload must be a JSON object"
            )
        return ReviewVerdictPayload.from_mapping(parsed)
