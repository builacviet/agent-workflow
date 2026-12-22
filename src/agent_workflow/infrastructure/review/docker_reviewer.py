"""Layer: Infrastructure
Responsibility: Execute an ephemeral read-only TL reviewer container with zero GitHub/DB credentials.
Dependencies: Application review/runtime contracts, wire protocol, YAML agent/credential settings, subprocess.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import time
from collections.abc import Callable, Mapping
from functools import partial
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
from agent_workflow.application.runtime.phase_telemetry import (
    PhaseTelemetryPayload,
    emit_phase_completed,
    emit_phase_started,
    parse_telemetry_from_stderr,
)
from agent_workflow.application.runtime.prompts import REVIEW_PROMPT_HEADER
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
from agent_workflow.infrastructure.runtime.docker_runtime import (
    CODEX_HOME,
    agy_auth_mount_args,
    codex_auth_mount_args,
)
from agent_workflow.infrastructure.runtime.failure_diagnostics import (
    record_container_failure,
    sanitize_stderr_tail,
)
from agent_workflow.infrastructure.runtime.sandbox import _selected_host

_LOGGER = logging.getLogger(__name__)

CONTAINER_BUNDLE_PATH = "/run/review/review_bundle.json"
DEFAULT_REVIEW_TIMEOUT_SECONDS = 300

_OAUTH_MOUNT_ARGS = {"codex": codex_auth_mount_args, "agy": agy_auth_mount_args}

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


def _read_bundle_metrics(
    bundle_path: Path,
) -> tuple[int | None, int | None, int | None]:
    """Best-effort read (bundle_chars, diff_chars, files_changed_count) from staged bundle."""
    try:
        raw = bundle_path.read_text(encoding="utf-8")
        bundle_chars = len(raw)
        data = json.loads(raw)
    except (OSError, TypeError, ValueError):
        return None, None, None
    if not isinstance(data, Mapping):
        return bundle_chars, None, None
    diff_chars: int | None = None
    diff = data.get("diff")
    if isinstance(diff, Mapping) and isinstance(diff.get("content"), str):
        diff_chars = len(diff["content"])
    files_changed_count: int | None = None
    checks = data.get("deterministic_checks")
    if isinstance(checks, Mapping) and isinstance(checks.get("changed_files"), list):
        files_changed_count = len(checks["changed_files"])
    return bundle_chars, diff_chars, files_changed_count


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
        scratch_dir: str | Path | None = None,
    ) -> None:
        if type(timeout_seconds) is not int or not 30 <= timeout_seconds <= 3600:
            raise InvalidApplicationRequestError("invalid reviewer timeout")
        self._agents = agents
        self._credentials = credentials
        self._timeout_seconds = timeout_seconds
        self._runner = runner
        self._environ = os.environ if environ is None else environ
        self._scratch_dir = scratch_dir

    def _resolve_scratch_dir(self, bundle_path: Path) -> Path | None:
        if self._scratch_dir is not None and str(self._scratch_dir).strip():
            return Path(self._scratch_dir)
        if (
            bundle_path.parent.parent.name == "reviews"
            and bundle_path.parent.parent.parent != bundle_path.parent.parent
        ):
            return bundle_path.parent.parent.parent
        env_scratch = self._environ.get("WFC_SCRATCH_DIR")
        if isinstance(env_scratch, str) and env_scratch.strip():
            return Path(env_scratch.strip())
        return None

    def build_docker_command(
        self,
        request: ReviewExecutionRequest,
        *,
        agent: AgentSettings,
        credential: CredentialSettings | None,
        inspect_volume: Callable[[list[str]], str] | None = None,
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

        if credential is not None and credential.kind != "agent-auth":
            raise RuntimeAdmissionError(
                "forbidden non-agent credential for reviewer container"
            )
        mount_auth = _OAUTH_MOUNT_ARGS.get(agent.runtime)
        if mount_auth is not None:
            if credential is None or inspect_volume is None:
                raise RuntimeAdmissionError(
                    f"reviewer requires an inspected {agent.runtime.capitalize()} auth volume"
                )
            args += mount_auth(credential.volume, inspect_volume)
            if agent.runtime == "codex":
                args += ["--env", f"CODEX_HOME={CODEX_HOME}"]
        elif credential is not None:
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

    def _sanitized_runner_env(self) -> dict[str, str]:
        return {
            key: value
            for key, value in self._environ.items()
            if key not in _FORBIDDEN_ENV_KEYS and not key.endswith("_KEY_FILE")
        }

    def _inspect_volume(
        self,
        runtime: str,
        docker_prefix: list[str],
        env: dict[str, str],
        args: list[str],
    ) -> str:
        try:
            completed = self._runner(
                [*docker_prefix, *args[1:]],
                env=env,
                capture_output=True,
                text=True,
                timeout=min(30, self._timeout_seconds),
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            _LOGGER.warning(
                "reviewer_volume_inspect_failed runtime=%s error_type=%s stderr_tail=%s",
                runtime,
                type(exc).__name__,
                sanitize_stderr_tail(getattr(exc, "stderr", None)) or "<empty>",
                extra={
                    "event": "reviewer_volume_inspect_failed",
                    "phase": "review",
                    "runtime": runtime,
                    "error_type": type(exc).__name__,
                },
            )
            raise RuntimeAdmissionError(
                f"could not inspect reviewer {runtime.capitalize()} auth volume"
            ) from None
        if completed.returncode != 0:
            stderr_tail = sanitize_stderr_tail(getattr(completed, "stderr", None))
            _LOGGER.warning(
                "reviewer_volume_inspect_failed runtime=%s returncode=%s stderr_tail=%s",
                runtime,
                completed.returncode,
                stderr_tail or "<empty>",
                extra={
                    "event": "reviewer_volume_inspect_failed",
                    "phase": "review",
                    "runtime": runtime,
                    "returncode": completed.returncode,
                    "stderr_tail": stderr_tail or None,
                },
            )
            raise RuntimeAdmissionError(
                f"could not inspect reviewer {runtime.capitalize()} auth volume"
            )
        return completed.stdout

    def execute(self, request: ReviewExecutionRequest) -> ReviewVerdictPayload:
        agent, credential = _resolve_agent_and_credential(
            request.runtime_spec, self._agents, self._credentials
        )
        runner_env = self._sanitized_runner_env()
        docker_prefix = ["docker"]
        inspect_volume = None
        if agent.runtime in _OAUTH_MOUNT_ARGS:
            # Both inspection and launch must use the resolved local endpoint.
            host = _selected_host(env=runner_env, runner=self._runner)
            runner_env.pop("DOCKER_CONTEXT", None)
            docker_prefix += ["--host", host]
            inspect_volume = partial(
                self._inspect_volume, agent.runtime, docker_prefix, runner_env
            )
        cmd = self.build_docker_command(
            request, agent=agent, credential=credential, inspect_volume=inspect_volume
        )
        cmd = [*docker_prefix, *cmd[1:]]

        header = REVIEW_PROMPT_HEADER.format(bundle_path=CONTAINER_BUNDLE_PATH)
        review_prompt = (
            f"{header}\n\n{request.instructions}" if request.instructions else header
        )
        dispatch_id = _dispatch_id_for_attempt(request.attempt_id)
        scratch_dir = self._resolve_scratch_dir(request.bundle_path)
        wire_request = ExecuteAgentRequest(
            version=WIRE_VERSION,
            dispatch_id=dispatch_id,
            input_sha=request.reviewed_head_sha,
            spec=AgentSpec(
                runtime=request.runtime_spec.runtime,
                provider=request.runtime_spec.provider,
                model=request.runtime_spec.model,
                effort=request.runtime_spec.effort,
            ),
            role="reviewer",
            prompt=review_prompt,
            deadline=time.time() + self._timeout_seconds,
        )
        stdin_payload = encode_request(wire_request)
        bundle_chars, diff_chars, files_changed_count = _read_bundle_metrics(
            request.bundle_path
        )
        prompt_chars = len(review_prompt)
        emit_phase_started(
            _LOGGER,
            PhaseTelemetryPayload(
                task_id=request.task_id,
                dispatch_id=dispatch_id,
                phase="review",
                round=request.review_round,
                runtime=request.runtime_spec.runtime,
                model=request.runtime_spec.model,
                effort=request.runtime_spec.effort,
                prompt_chars=prompt_chars,
                bundle_chars=bundle_chars,
                diff_chars=diff_chars,
                files_changed_count=files_changed_count,
            ),
        )

        started = time.monotonic()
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
        except subprocess.TimeoutExpired as exc:
            duration_ms = round((time.monotonic() - started) * 1000, 1)
            emit_phase_completed(
                _LOGGER,
                PhaseTelemetryPayload(
                    task_id=request.task_id,
                    dispatch_id=dispatch_id,
                    phase="review",
                    round=request.review_round,
                    runtime=request.runtime_spec.runtime,
                    model=request.runtime_spec.model,
                    effort=request.runtime_spec.effort,
                    duration_ms=duration_ms,
                    outcome="timeout",
                    prompt_chars=prompt_chars,
                    bundle_chars=bundle_chars,
                    diff_chars=diff_chars,
                    files_changed_count=files_changed_count,
                ),
            )
            raw_stderr = getattr(exc, "stderr", None)
            record_container_failure(
                _LOGGER,
                task_id=request.task_id,
                dispatch_id=dispatch_id,
                phase="review",
                returncode=124,
                duration_ms=duration_ms,
                stderr_tail=raw_stderr,
                scratch_dir=scratch_dir,
                error_type="TimeoutExpired",
                runtime=request.runtime_spec.runtime,
                detail=f"ephemeral reviewer container timed out after {self._timeout_seconds}s",
                output_excerpt=raw_stderr,
                timed_out=True,
            )
            raise RuntimeContractError(
                "ephemeral reviewer container timed out"
            ) from None
        except OSError as exc:
            duration_ms = round((time.monotonic() - started) * 1000, 1)
            emit_phase_completed(
                _LOGGER,
                PhaseTelemetryPayload(
                    task_id=request.task_id,
                    dispatch_id=dispatch_id,
                    phase="review",
                    round=request.review_round,
                    runtime=request.runtime_spec.runtime,
                    model=request.runtime_spec.model,
                    effort=request.runtime_spec.effort,
                    duration_ms=duration_ms,
                    outcome="failed",
                    prompt_chars=prompt_chars,
                    bundle_chars=bundle_chars,
                    diff_chars=diff_chars,
                    files_changed_count=files_changed_count,
                ),
            )
            record_container_failure(
                _LOGGER,
                task_id=request.task_id,
                dispatch_id=dispatch_id,
                phase="review",
                returncode=None,
                duration_ms=duration_ms,
                stderr_tail=str(exc),
                scratch_dir=scratch_dir,
                error_type=type(exc).__name__,
                runtime=request.runtime_spec.runtime,
                detail=f"failed to launch ephemeral reviewer container: {exc}",
            )
            raise RuntimeContractError(
                f"failed to launch ephemeral reviewer container: {exc}"
            ) from None

        if completed.returncode != 0:
            duration_ms = round((time.monotonic() - started) * 1000, 1)
            emit_phase_completed(
                _LOGGER,
                PhaseTelemetryPayload(
                    task_id=request.task_id,
                    dispatch_id=dispatch_id,
                    phase="review",
                    round=request.review_round,
                    runtime=request.runtime_spec.runtime,
                    model=request.runtime_spec.model,
                    effort=request.runtime_spec.effort,
                    duration_ms=duration_ms,
                    outcome="failed",
                    prompt_chars=prompt_chars,
                    bundle_chars=bundle_chars,
                    diff_chars=diff_chars,
                    files_changed_count=files_changed_count,
                ),
            )
            record_container_failure(
                _LOGGER,
                task_id=request.task_id,
                dispatch_id=dispatch_id,
                phase="review",
                returncode=completed.returncode,
                duration_ms=duration_ms,
                stderr_tail=completed.stderr,
                scratch_dir=scratch_dir,
                error_type="CalledProcessError",
                runtime=request.runtime_spec.runtime,
                detail=f"ephemeral reviewer container exited with status {completed.returncode}",
                output_excerpt=completed.stderr or completed.stdout,
            )
            raise RuntimeContractError(
                f"ephemeral reviewer container exited with status {completed.returncode}"
            )

        duration_ms = round((time.monotonic() - started) * 1000, 1)
        try:
            parsed = json.loads(completed.stdout)
        except (TypeError, ValueError):
            emit_phase_completed(
                _LOGGER,
                PhaseTelemetryPayload(
                    task_id=request.task_id,
                    dispatch_id=dispatch_id,
                    phase="review",
                    round=request.review_round,
                    runtime=request.runtime_spec.runtime,
                    model=request.runtime_spec.model,
                    effort=request.runtime_spec.effort,
                    duration_ms=duration_ms,
                    outcome="failed",
                    prompt_chars=prompt_chars,
                    bundle_chars=bundle_chars,
                    diff_chars=diff_chars,
                    files_changed_count=files_changed_count,
                ),
            )
            raise RuntimeContractError(
                "ephemeral reviewer returned non-JSON verdict payload"
            ) from None
        if not isinstance(parsed, Mapping):
            emit_phase_completed(
                _LOGGER,
                PhaseTelemetryPayload(
                    task_id=request.task_id,
                    dispatch_id=dispatch_id,
                    phase="review",
                    round=request.review_round,
                    runtime=request.runtime_spec.runtime,
                    model=request.runtime_spec.model,
                    effort=request.runtime_spec.effort,
                    duration_ms=duration_ms,
                    outcome="failed",
                    prompt_chars=prompt_chars,
                    bundle_chars=bundle_chars,
                    diff_chars=diff_chars,
                    files_changed_count=files_changed_count,
                ),
            )
            raise RuntimeContractError(
                "ephemeral reviewer verdict payload must be a JSON object"
            )
        usage = parse_telemetry_from_stderr(getattr(completed, "stderr", None))
        emit_phase_completed(
            _LOGGER,
            PhaseTelemetryPayload(
                task_id=request.task_id,
                dispatch_id=dispatch_id,
                phase="review",
                round=request.review_round,
                runtime=request.runtime_spec.runtime,
                model=request.runtime_spec.model,
                effort=request.runtime_spec.effort,
                duration_ms=duration_ms,
                outcome="success",
                prompt_chars=prompt_chars,
                bundle_chars=bundle_chars,
                diff_chars=diff_chars,
                files_changed_count=files_changed_count,
                input_tokens=usage.get("input_tokens"),
                output_tokens=usage.get("output_tokens"),
                cached_tokens=usage.get("cached_tokens"),
                total_tokens=usage.get("total_tokens"),
                turns_count=usage.get("turns_count"),
                tool_calls_count=usage.get("tool_calls_count"),
                tool_error_count=usage.get("tool_error_count"),
            ),
        )
        return ReviewVerdictPayload.from_mapping(parsed)
