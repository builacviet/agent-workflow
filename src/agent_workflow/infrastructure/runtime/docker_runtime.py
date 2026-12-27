"""Layer: Infrastructure
Responsibility: Execute Docker stages and manage durable engine admission and recovery.
Dependencies: Application dispatch/runtime contracts, dispatch budget and Sandbox operations.
"""

import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.runtime.dtos import (
    RuntimePlan,
    RuntimeRequest,
    RuntimeSpec,
)
from agent_workflow.application.runtime.ports import IDispatchLaunchState
from agent_workflow.budget import check_deadline, cleanup_budget, operation_timeout
from agent_workflow.contracts.agent_runtime import (
    WIRE_VERSION,
    AgentSpec,
    ExecuteAgentRequest,
    encode_request,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.infrastructure.config.controller_settings import (
    AgentSettings,
    CredentialSettings,
)
from agent_workflow.infrastructure.config.resolved_controller import WorkerSettings
from agent_workflow.infrastructure.runtime import sandbox
from agent_workflow.infrastructure.runtime.failure_diagnostics import (
    record_container_failure,
    sanitize_stderr_tail,
)
from agent_workflow.infrastructure.runtime.registry import resolve_runtime_agent
from agent_workflow.infrastructure.runtime.sandbox import (
    _DOCKER_HOST,
    SandboxManager,
    SandboxPolicy,
    _assert_daemon,
    _assert_selected_host,
    _bind_host,
    _environment,
    _require_engine,
    _selected_host,
    docker_security_args,
)
from agent_workflow.infrastructure.runtime.worker_config import (
    AGY_AUTH_PURPOSE_LABEL,
    CODEX_AUTH_PURPOSE_LABEL,
    LEGACY_CODEX_AUTH_VOLUME,
    is_linked,
    validate_agy_auth_volume,
    validate_codex_auth_volume,
    validate_gemini_auth_env,
    validate_image_ids,
)
from agent_workflow.sandbox_state_paths import validate_sandbox_state_dir

CODEX_HOME = "/home/coder/.codex"
_IMAGE_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
_LOGGER = logging.getLogger(__name__)


def _build_expected_plan(
    runtime: str, *, include_effort: bool = True
) -> Callable[[str, str | None], RuntimePlan]:
    def _expected_plan(model: str, effort: str | None) -> RuntimePlan:
        env_pairs: list[tuple[str, str]] = [
            ("WFC_PLUGIN_RUNTIME", runtime),
            ("WFC_PLUGIN_MODEL", model),
        ]
        if include_effort and effort is not None:
            env_pairs.append(("WFC_PLUGIN_EFFORT", effort))
        return RuntimePlan(("code",), tuple(env_pairs))

    return _expected_plan


def _inspect_and_mount_auth_volume(
    *,
    run_docker: Callable[[list[str]], bytes | str],
    volume: str,
    mount_dst: str,
    purpose_label: str,
    expected_purpose: str,
    display_name: str,
    legacy_volume: str | None = None,
) -> list[str]:
    # Inspect only this existing named volume; Docker must never provision it.
    raw = run_docker(["docker", "volume", "inspect", volume])
    try:
        rows = json.loads(raw)
        metadata = rows[0] if isinstance(rows, list) and len(rows) == 1 else {}
        valid = (
            isinstance(metadata, dict)
            and metadata.get("Name") == volume
            and metadata.get("Driver") == "local"
            and metadata.get("Options") in (None, {})
            and (
                (legacy_volume is not None and volume == legacy_volume)
                or (
                    isinstance(metadata.get("Labels"), dict)
                    and metadata["Labels"].get(purpose_label) == expected_purpose
                )
            )
        )
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise RuntimeAdmissionError(f"{display_name} auth volume metadata differs")
    return ["--mount", f"type=volume,src={volume},dst={mount_dst}"]


def codex_auth_mount_args(
    volume_name: str | None, run_docker: Callable[[list[str]], bytes | str]
) -> list[str]:
    try:
        volume = validate_codex_auth_volume(volume_name)
    except InvalidApplicationRequestError:
        raise RuntimeAdmissionError(
            "approved Codex auth volume name required"
        ) from None
    return _inspect_and_mount_auth_volume(
        volume=volume,
        run_docker=run_docker,
        mount_dst=CODEX_HOME,
        purpose_label=CODEX_AUTH_PURPOSE_LABEL,
        expected_purpose="codex",
        display_name="Codex",
        legacy_volume=LEGACY_CODEX_AUTH_VOLUME,
    )


def _attach_codex_auth(config: WorkerSettings) -> list[str]:
    return codex_auth_mount_args(config.codex_auth_volume, sandbox.docker_command)


def _attach_gemini_auth(config: WorkerSettings) -> list[str]:
    try:
        auth_env = validate_gemini_auth_env(config.agent_auth_env)
    except InvalidApplicationRequestError:
        raise RuntimeAdmissionError("approved Gemini API key env required") from None
    raw_key = os.environ.get(auth_env)
    if not isinstance(raw_key, str) or not raw_key.strip():
        raise RuntimeAdmissionError("missing required Gemini API key env")
    # Pass env var name only so Docker inherits the secret from process env.
    return ["--env", auth_env]


def agy_auth_mount_args(
    volume_name: str | None, run_docker: Callable[[list[str]], bytes | str]
) -> list[str]:
    try:
        volume = validate_agy_auth_volume(volume_name)
    except InvalidApplicationRequestError:
        raise RuntimeAdmissionError("approved Agy auth volume name required") from None
    return _inspect_and_mount_auth_volume(
        volume=volume,
        run_docker=run_docker,
        mount_dst="/home/coder/.gemini",
        purpose_label=AGY_AUTH_PURPOSE_LABEL,
        expected_purpose="agy",
        display_name="Agy",
    )


def _attach_agy_auth(config: WorkerSettings) -> list[str]:
    return agy_auth_mount_args(config.codex_auth_volume, sandbox.docker_command)


@dataclass(frozen=True)
class _BuiltinRuntimePolicy:
    display_name: str
    expected_plan: Callable[[str, str | None], RuntimePlan]
    attach_auth: Callable[[WorkerSettings], list[str]]


_BUILTIN_RUNTIMES: Mapping[str, _BuiltinRuntimePolicy] = {
    "codex": _BuiltinRuntimePolicy(
        display_name="Codex",
        expected_plan=_build_expected_plan("codex"),
        attach_auth=_attach_codex_auth,
    ),
    "gemini": _BuiltinRuntimePolicy(
        display_name="Gemini",
        expected_plan=_build_expected_plan("gemini", include_effort=False),
        attach_auth=_attach_gemini_auth,
    ),
    "agy": _BuiltinRuntimePolicy(
        display_name="Agy",
        expected_plan=_build_expected_plan("agy"),
        attach_auth=_attach_agy_auth,
    ),
}


class DockerRuntime:
    """Docker adapter for a Worker scope, with no phase orchestration."""

    def __init__(
        self,
        config: WorkerSettings,
        *,
        dispatch: IDispatchLaunchState,
        leadership_guard: Callable[[], bool],
        sandbox: SandboxManager,
        fixture_runtime_image: str | None = None,
        allowed_agents: tuple[AgentSettings, ...] = (),
        allowed_agents_provider: Callable[[], tuple[AgentSettings, ...]] | None = None,
        credentials: tuple[CredentialSettings, ...] = (),
    ) -> None:
        if (
            not callable(getattr(dispatch, "is_pre_launch", None))
            or not callable(getattr(dispatch, "retire_pre_launch", None))
            or not callable(leadership_guard)
            or type(sandbox) is not SandboxManager
            or not isinstance(sandbox._fence_dir, Path)
            or not sandbox._fence_dir.is_absolute()
        ):
            raise TypeError(
                "Worker requires injected dispatch, leadership and durable sandbox"
            )
        validate_sandbox_state_dir(sandbox._fence_dir)
        if type(config) is not WorkerSettings:
            raise TypeError("Worker requires typed settings")
        self.config = config
        self._fixture_runtime_image = fixture_runtime_image
        self._allowed_agents = allowed_agents
        self._allowed_agents_provider = allowed_agents_provider
        self._credentials = {credential.id: credential for credential in credentials}
        self.dispatch = dispatch
        self.sandbox = sandbox
        self._leadership_guard = leadership_guard
        self._code_stage_context: ContextVar[
            tuple[RuntimeSpec, str, WorkerSettings] | None
        ] = ContextVar("code_stage_context", default=None)

    def _resolve_allowed_agents(self) -> tuple[AgentSettings, ...]:
        if self._allowed_agents_provider is not None:
            return self._allowed_agents_provider()
        return self._allowed_agents

    def require_leadership(self) -> None:
        check_deadline()
        if self._leadership_guard() is not True:
            raise PermissionError("runtime leadership guard rejected execution")
        check_deadline()

    def validate_image(self, approved_image_id: str | None) -> None:
        trusted_image, runtime_image = validate_image_ids(self.config)
        if self.config.runtime in _BUILTIN_RUNTIMES:
            if approved_image_id == runtime_image:
                return
            if (
                isinstance(approved_image_id, str)
                and _IMAGE_DIGEST_RE.fullmatch(approved_image_id) is not None
                and approved_image_id != trusted_image
                and any(
                    agent.enabled
                    and agent.runtime in _BUILTIN_RUNTIMES
                    and agent.image == approved_image_id
                    for agent in self._resolve_allowed_agents()
                )
            ):
                return
            raise RuntimeAdmissionError("built-in image differs from approved pin")
        elif approved_image_id is None or not self._fixture_runtime_image:
            raise RuntimeAdmissionError(
                "explicit sandbox image required for runtime plugin"
            )

    @contextmanager
    def bind_engine(self, dispatch_id: str) -> Iterator[None]:
        self.require_leadership()
        host = _selected_host()
        with _bind_host(host):
            self.require_leadership()
            daemon_id = _require_engine()
            self._record_engine(dispatch_id, host, daemon_id)
            yield
            self.require_leadership()
            _assert_daemon(daemon_id)
            self.require_leadership()

    def run_code(
        self,
        claim: DispatchClaim,
        source: Path,
        plan: RuntimePlan,
        request: RuntimeRequest,
        prompt: str,
        approved_image_id: str | None,
    ) -> tuple[bytes, str | None]:
        if (
            type(request) is not RuntimeRequest
            or request.dispatch_id != claim.dispatch_id
            or request.input_sha != claim.input_sha
            or (request.role, request.phase) != ("dev", "code")
        ):
            raise RuntimeContractError("runtime request differs from claim or config")
        agent = resolve_runtime_agent(
            self.config, request.spec, self._resolve_allowed_agents()
        )
        if agent is not None and approved_image_id != agent.image:
            raise RuntimeContractError(
                "approved runtime image differs from selected agent"
            )
        builtin_policy = _BUILTIN_RUNTIMES.get(request.spec.runtime)
        if agent is not None and builtin_policy is None:
            raise RuntimeAdmissionError(
                "selected agent runtime has no authentication policy"
            )
        auth_config = self._auth_config(agent)
        if builtin_policy is not None:
            trusted_image, runtime_image = validate_image_ids(self.config)
            if (
                self.config.runtime == request.spec.runtime
                and approved_image_id != runtime_image
            ) or (
                not isinstance(approved_image_id, str)
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", approved_image_id)
                or approved_image_id == trusted_image
            ):
                raise RuntimeContractError(
                    f"{builtin_policy.display_name} image differs from admission"
                )
            try:
                prompt = encode_request(
                    ExecuteAgentRequest(
                        WIRE_VERSION,
                        request.dispatch_id,
                        request.input_sha,
                        AgentSpec(
                            request.spec.runtime,
                            request.spec.provider,
                            request.spec.model,
                            request.spec.effort,
                        ),
                        request.role,
                        prompt,
                        min(
                            claim.deadline, time.time() + self._remaining_seconds(claim)
                        ),
                    )
                )
            except (ValueError, TypeError, RecursionError):
                raise RuntimeContractError("invalid agent request") from None
        elif approved_image_id is None:
            raise RuntimeAdmissionError("approved runtime image required")
        if builtin_policy is not None:
            token = self._code_stage_context.set(
                (request.spec, approved_image_id, auth_config)
            )
            try:
                output = self.run_stage(claim, source, "code", prompt, code_plan=plan)
            finally:
                self._code_stage_context.reset(token)
            return output, approved_image_id

        policy = SandboxPolicy(timeout_seconds=self._remaining_seconds(claim))
        self.require_leadership()
        started = time.monotonic()
        try:
            launch = self.sandbox.run(
                policy,
                dispatch_id=claim.dispatch_id,
                workspace=source,
                image=self._fixture_runtime_image,
                approved_image_id=approved_image_id,
                command=plan.command,
                env=plan.env,
                stdin=prompt,
            )
        except Exception as exc:
            self._record_stage_failure(
                claim=claim,
                phase="code",
                runtime=request.spec.runtime,
                started=started,
                exc=exc,
            )
            raise
        return launch.output, launch.image_id

    def _auth_config(self, agent: AgentSettings | None) -> WorkerSettings:
        if agent is None:
            return self.config
        credential = self._credentials.get(agent.credential)
        if credential is None or credential.kind != "agent-auth":
            raise RuntimeAdmissionError(
                "selected agent requires a configured agent-auth credential"
            )
        return self.config.model_copy(
            update={
                "codex_auth_volume": credential.volume or "",
                "agent_auth_env": credential.env,
            }
        )

    def _validate_code_plan(
        self,
        plan: RuntimePlan | None,
        *,
        runtime: str | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> None:
        stage_runtime = self.config.runtime if runtime is None else runtime
        expected_model = self.config.model if model is None else model
        expected_effort = (
            self.config.effort if runtime is None and effort is None else effort
        )
        policy = _BUILTIN_RUNTIMES.get(stage_runtime)
        if policy is None:
            raise RuntimeContractError("built-in runtime plan differs from admission")
        if plan != policy.expected_plan(expected_model, expected_effort):
            raise RuntimeContractError(
                f"built-in {policy.display_name} plan differs from admission"
            )

    @staticmethod
    def _remaining_seconds(claim: DispatchClaim) -> int:
        remaining = int(claim.deadline - time.time())
        if remaining <= 0:
            raise TimeoutError("dispatch deadline exceeded")
        remaining = int(operation_timeout(remaining))
        if remaining <= 0:
            raise TimeoutError("dispatch deadline exceeded")
        return remaining

    def reconcile(self, dispatch_id: str) -> None:
        self.require_leadership()
        if self.dispatch.is_pre_launch(dispatch_id):
            if self.sandbox.has_launch_records(dispatch_id):
                raise RuntimeContractError(
                    "pre-launch evidence conflicts with Docker records"
                )
            return
        host, daemon_id = self.sandbox.recovery_engine(dispatch_id)
        self.require_leadership()
        with cleanup_budget(), _bind_host(host):
            _assert_daemon(daemon_id)
            self.stop(dispatch_id)
            self.sandbox.stop(dispatch_id)
            _assert_daemon(daemon_id)

    def stop(self, dispatch_id: str) -> None:
        if not re.fullmatch(r"[a-f0-9]{32}", dispatch_id):
            raise RuntimeAdmissionError("invalid dispatch identifier")
        host, daemon_id = self.sandbox.recovery_engine(dispatch_id)
        with cleanup_budget(), _bind_host(host):
            _assert_daemon(daemon_id)
            for suffix in ("code", "test", "probe", "prepare", "publish"):
                name = f"my-wfc-{dispatch_id}-{suffix}"
                # docker rm -f is scoped to our exact persisted names. No v2 operations.
                found = sandbox.docker_command(
                    [
                        "docker",
                        "container",
                        "ls",
                        "-aq",
                        "--filter",
                        f"name=^/{name}$",
                    ]
                )
                if found.strip():
                    sandbox.docker_command(["docker", "rm", "-f", name])
                if sandbox.docker_command(
                    [
                        "docker",
                        "container",
                        "ls",
                        "-aq",
                        "--filter",
                        f"name=^/{name}$",
                    ]
                ).strip():
                    raise RuntimeContractError("runtime termination not confirmed")
            _assert_daemon(daemon_id)

    def run_stage(
        self,
        claim: DispatchClaim,
        stage: Path,
        mode: str,
        prompt: str = "",
        *,
        code_plan: RuntimePlan | None = None,
    ) -> bytes:
        dispatch_id = claim.dispatch_id
        host = _DOCKER_HOST.get()
        if host is None:
            # The standalone probe/test entry point also needs a durable pin.
            self.require_leadership()
            existing = self.sandbox._engine_path(dispatch_id).exists()
            if existing and self.dispatch.is_pre_launch(dispatch_id):
                raise RuntimeContractError(
                    "pre-launch evidence conflicts with Docker records"
                )
            host = (
                self.sandbox.recovery_engine(dispatch_id)[0]
                if existing
                else _selected_host()
            )
            with _bind_host(host):
                if not existing:
                    self.require_leadership()
                    self._record_engine(dispatch_id, host, _require_engine())
                return self._docker_bound(claim, stage, mode, prompt, code_plan)
        return self._docker_bound(claim, stage, mode, prompt, code_plan)

    def _docker_bound(
        self,
        claim: DispatchClaim,
        stage: Path,
        mode: str,
        prompt: str,
        code_plan: RuntimePlan | None,
    ) -> bytes:
        host, daemon_id = self.sandbox.recovery_engine(claim.dispatch_id)
        _assert_selected_host(host)
        _assert_daemon(daemon_id)
        if mode not in {"prepare", "publish", "code", "test", "probe"}:
            raise RuntimeAdmissionError("unknown worker stage")
        stage_context = self._code_stage_context.get() if mode == "code" else None
        spec, runtime_image_id, auth_config = (
            stage_context if stage_context is not None else (None, None, self.config)
        )
        stage_runtime = spec.runtime if spec is not None else self.config.runtime
        trusted_image, runtime_image = validate_image_ids(self.config)
        image_id = (
            trusted_image
            if mode in {"prepare", "publish"}
            else (runtime_image_id or runtime_image)
        )
        if sandbox._local_image(image_id, builtin_worker=True) != image_id:
            raise RuntimeContractError("worker image differs from approved pin")
        name = f"my-wfc-{claim.dispatch_id}-{mode}"
        args = [
            "docker",
            "run",
            "--pull=never",
            "--name",
            name,
            "--label",
            "my-wfc.phase=3.1",
            *docker_security_args(SandboxPolicy()),
            "--mount",
            f"type=bind,src={stage},dst=/workspace",
            "-i",
        ]
        if mode in {"code", "probe"}:
            args += [
                "--tmpfs",
                "/home/coder:rw,nosuid,nodev,size=128m,uid=10001,gid=10001,mode=0700",
            ]
        if mode in {"prepare", "publish"}:
            try:
                configured = DispatchIdentity(
                    self.config.app_id,
                    self.config.installation_id,
                    self.config.app_slug,
                    self.config.bot_id,
                )
                envelope = json.loads(prompt)
                bound = DispatchIdentity(
                    *(
                        envelope[name]
                        for name in ("app_id", "installation_id", "app_slug", "bot_id")
                    )
                )
            except (KeyError, TypeError, ValueError, BusinessRuleError):
                raise RuntimeContractError(
                    "invalid trusted dispatch identity"
                ) from None
            if (
                type(claim.identity) is not DispatchIdentity
                or configured != claim.identity
                or bound != claim.identity
            ):
                raise RuntimeContractError(
                    "trusted dispatch identity differs from claim"
                )
            key = Path(self.config.pem).resolve(strict=True)
            args += [
                "--mount",
                f"type=bind,src={key},dst=/run/.secret/coder-app.pem,readonly",
            ]
            if mode == "prepare":
                cache_dir = self._prepare_git_cache_dir(stage)
                if cache_dir is not None:
                    args += [
                        "--mount",
                        f"type=bind,src={cache_dir},dst=/run/wfc-git-cache",
                    ]
        command = (mode,)
        if mode in {"code", "test", "probe"}:
            args += _environment(code_plan.env if mode == "code" and code_plan else ())
        if mode == "code":
            self._validate_code_plan(
                code_plan,
                runtime=stage_runtime,
                model=spec.model if spec is not None else None,
                effort=spec.effort if spec is not None else self.config.effort,
            )
            policy = _BUILTIN_RUNTIMES.get(stage_runtime)
            if policy is None:
                raise RuntimeAdmissionError("unsupported built-in runtime")
            args += policy.attach_auth(auth_config)
        elif mode not in {"prepare", "publish"}:
            args += ["--network=none"]

        remaining = self._remaining_seconds(claim)
        args += [
            "--env",
            "WFC_RUNTIME_SECONDS=" + str(remaining),
            image_id,
            *command,
        ]
        self.require_leadership()
        started = time.monotonic()
        try:
            output = sandbox.run_container(args, prompt, remaining)
        except Exception as exc:
            self._record_stage_failure(
                claim=claim,
                phase=mode,
                runtime=stage_runtime
                if mode in {"code", "test", "probe"}
                else "trusted_git",
                started=started,
                exc=exc,
            )
            raise
        if mode == "code" and not output.strip():
            # --log-driver=none disables docker logs; inspect container State instead.
            state_summary = ""
            try:
                state_bytes = sandbox.docker_command(
                    [
                        "docker",
                        "container",
                        "inspect",
                        "--format",
                        "{{json .State}}",
                        name,
                    ]
                )
                state_summary = sanitize_stderr_tail(state_bytes, max_length=2000)
            except Exception:
                state_summary = "(container state unavailable)"
            empty_exc = RuntimeContractError(
                f"empty {stage_runtime} worker receipt (raw_bytes={len(output)})"
            )
            setattr(empty_exc, "container_returncode", 0)
            setattr(empty_exc, "container_stderr_tail", state_summary)
            setattr(
                empty_exc,
                "container_output_excerpt",
                sanitize_stderr_tail(state_summary, max_length=500),
            )
            self._record_stage_failure(
                claim=claim,
                phase=mode,
                runtime=stage_runtime,
                started=started,
                exc=empty_exc,
            )
        _assert_daemon(daemon_id)
        observed = (
            sandbox.docker_command(
                [
                    "docker",
                    "container",
                    "inspect",
                    "--format",
                    "{{.Image}}",
                    name,
                ]
            )
            .decode("ascii", errors="replace")
            .strip()
        )
        if observed != image_id:
            raise RuntimeContractError(
                "worker container image differs from approved pin"
            )
        return output

    @staticmethod
    def _prepare_git_cache_dir(stage: Path) -> Path | None:
        if not isinstance(stage, Path):
            return None
        if stage.parent.name != "dispatch" or stage.parent.parent.name != ".runtime":
            return None
        runtime_dir = stage.parent.parent
        if is_linked(runtime_dir) or not runtime_dir.is_dir():
            raise RuntimeAdmissionError("unsafe runtime directory for git cache")
        cache_dir = runtime_dir / "git-cache"
        if cache_dir.exists() or cache_dir.is_symlink():
            if is_linked(cache_dir) or not cache_dir.is_dir():
                raise RuntimeAdmissionError("unsafe git cache directory")
        else:
            cache_dir.mkdir(mode=0o700, exist_ok=True)
        cache_dir.chmod(0o777)
        return cache_dir

    def _record_stage_failure(
        self,
        *,
        claim: DispatchClaim,
        phase: str,
        runtime: str | None,
        started: float,
        exc: Exception,
    ) -> None:
        duration_ms = getattr(exc, "container_duration_ms", None)
        if duration_ms is None:
            duration_ms = round((time.monotonic() - started) * 1000, 1)
        returncode = getattr(exc, "container_returncode", None)
        timed_out = bool(
            getattr(exc, "container_timed_out", False) or isinstance(exc, TimeoutError)
        )
        if returncode is None and timed_out:
            returncode = 124
        stderr_tail = getattr(exc, "container_stderr_tail", None)
        if stderr_tail is None:
            stderr_tail = str(exc)
        output_excerpt = getattr(exc, "container_output_excerpt", None) or str(exc)
        record_container_failure(
            _LOGGER,
            task_id=claim.task_id,
            dispatch_id=claim.dispatch_id,
            phase=phase,
            returncode=returncode,
            duration_ms=duration_ms,
            stderr_tail=stderr_tail,
            scratch_dir=self.config.scratch,
            error_type=type(exc).__name__,
            runtime=runtime,
            detail=str(exc),
            output_excerpt=output_excerpt,
            timed_out=timed_out,
        )

    def _record_engine(self, dispatch_id: str, host: str, daemon_id: str) -> None:
        self.require_leadership()
        self.dispatch.retire_pre_launch(dispatch_id)
        self.require_leadership()
        self.sandbox.record_engine(dispatch_id, host, daemon_id)

    def release_engine(self, dispatch_id: str) -> None:
        """Drop the pin only after the dispatch ledger reaches a terminal state."""
        self.require_leadership()
        self.sandbox.clear_engine(dispatch_id)

    def assert_engine(self, dispatch_id: str) -> None:
        _, daemon_id = self.sandbox.recovery_engine(dispatch_id)
        _assert_daemon(daemon_id)
