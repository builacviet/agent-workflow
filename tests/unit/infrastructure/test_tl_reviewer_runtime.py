"""Unit tests for AC-02 (Plug-n-Play tl-reviewer runtime) and AC-04 (Ephemeral Docker reviewer)."""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.review.bundle import ReviewExecutionRequest
from agent_workflow.application.runtime.dtos import RuntimeSpec
from agent_workflow.contracts.agent_runtime import (
    WIRE_VERSION,
    AgentSpec,
    ExecuteAgentRequest,
    decode_request,
    encode_request,
)
from agent_workflow.infrastructure.config.controller_settings import (
    AgentSettings,
    CredentialSettings,
    RoleSettings,
)
from agent_workflow.infrastructure.review.docker_reviewer import (
    CONTAINER_BUNDLE_PATH,
    EphemeralDockerReviewExecutor,
)
from agent_workflow.infrastructure.runtime.registry import resolve_phase_runtime_spec
from agent_workflow.infrastructure.runtime.worker_config import (
    AGY_AUTH_PURPOSE_LABEL,
    CODEX_AUTH_PURPOSE_LABEL,
)

REVIEWER_IMAGE = "sha256:" + "a" * 64
OTHER_IMAGE = "sha256:" + "b" * 64


def _agent(
    agent_id: str,
    *,
    runtime: str = "claude",
    provider: str = "anthropic",
    model: str = "claude-sonnet-4-6",
    effort: str | None = "high",
    enabled: bool = True,
    allowed_models: tuple[str, ...] | None = None,
    allowed_providers: tuple[str, ...] | None = None,
    image: str = REVIEWER_IMAGE,
    credential: str = "reviewer-auth",
) -> AgentSettings:
    return AgentSettings(
        id=agent_id,
        runtime=runtime,
        provider=provider,
        model=model,
        effort=effort,
        enabled=enabled,
        allowed_models=allowed_models,
        allowed_providers=allowed_providers,
        image=image,
        credential=credential,
    )


def _reviewer_role(agent_id: str = "claude-reviewer") -> RoleSettings:
    return RoleSettings(
        id="reviewer",
        phase="review",
        default_agent=agent_id,
        role_instructions="docs/roles/worker-reviewer.md",
        phase_instructions="docs/conventions/engineering-standards.md",
    )


def test_execute_agent_request_accepts_dev_and_tl_reviewer_only():
    spec = AgentSpec("claude", "anthropic", "claude-sonnet-4-6", "high")
    for role in ("dev", "reviewer"):
        req = ExecuteAgentRequest(
            version=WIRE_VERSION,
            dispatch_id="a" * 32,
            input_sha="b" * 40,
            spec=spec,
            role=role,
            prompt="Review bundle",
            deadline=123456.0,
        )
        decoded = decode_request(encode_request(req))
        assert decoded.role == role

    with pytest.raises(ValueError, match="invalid agent request"):
        ExecuteAgentRequest(
            version=WIRE_VERSION,
            dispatch_id="a" * 32,
            input_sha="b" * 40,
            spec=spec,
            role="admin",
            prompt="Review bundle",
            deadline=123456.0,
        )


def test_resolve_phase_runtime_spec_uses_task_override_or_role_default():
    claude = _agent(
        "claude-reviewer",
        runtime="claude",
        provider="anthropic",
        model="claude-sonnet-4-6",
        allowed_providers=("anthropic", "vertex"),
        allowed_models=("claude-sonnet-4-6", "claude-opus-4-6"),
    )
    gemini = _agent(
        "gemini-reviewer",
        runtime="gemini",
        provider="google",
        model="gemini-2.5-pro",
        image=OTHER_IMAGE,
    )
    roles = (_reviewer_role("claude-reviewer"),)

    # Explicit phase_assignments["reviewer.review"] override
    spec_override = resolve_phase_runtime_spec(
        spec_json=json.dumps(
            {
                "phase_assignments": {
                    "reviewer.review": {
                        "agent": "claude-reviewer",
                        "provider": "vertex",
                        "model": "claude-opus-4-6",
                        "effort": "high",
                    }
                }
            }
        ),
        agents=(claude, gemini),
        roles=roles,
        phase_key="reviewer.review",
    )
    assert spec_override == RuntimeSpec(
        runtime="claude",
        provider="vertex",
        model="claude-opus-4-6",
        effort="high",
        agent_id="claude-reviewer",
    )

    # Fallback to (tl-reviewer, review) default agent when phase_assignments absent
    spec_default = resolve_phase_runtime_spec(
        spec_json=json.dumps({"title": "No overrides"}),
        agents=(claude, gemini),
        roles=roles,
        phase_key="reviewer.review",
    )
    assert spec_default == RuntimeSpec(
        runtime="claude",
        provider="anthropic",
        model="claude-sonnet-4-6",
        effort="high",
        agent_id="claude-reviewer",
    )


def test_resolve_phase_runtime_spec_distinguishes_agents_with_identical_runtime():
    agents = (_agent("default-reviewer"), _agent("assigned-reviewer"))
    roles = (_reviewer_role("default-reviewer"),)

    default = resolve_phase_runtime_spec(
        spec_json="{}",
        agents=agents,
        roles=roles,
        phase_key="reviewer.review",
    )
    assigned = resolve_phase_runtime_spec(
        spec_json=json.dumps(
            {"phase_assignments": {"reviewer.review": {"agent": "assigned-reviewer"}}}
        ),
        agents=agents,
        roles=roles,
        phase_key="reviewer.review",
    )

    assert (default.agent_id, assigned.agent_id) == (
        "default-reviewer",
        "assigned-reviewer",
    )
    assert default != assigned


def test_resolve_phase_runtime_spec_fails_closed_on_disabled_or_disallowed():
    disabled = _agent("disabled-reviewer", enabled=False)
    restricted = _agent(
        "restricted-reviewer",
        allowed_providers=("anthropic",),
        allowed_models=("claude-sonnet-4-6",),
    )

    with pytest.raises(RuntimeAdmissionError, match="disabled agent"):
        resolve_phase_runtime_spec(
            spec_json=json.dumps(
                {
                    "phase_assignments": {
                        "reviewer.review": {"agent": "disabled-reviewer"}
                    }
                }
            ),
            agents=(disabled,),
            phase_key="reviewer.review",
        )

    with pytest.raises(RuntimeAdmissionError, match="unknown agent"):
        resolve_phase_runtime_spec(
            spec_json=json.dumps(
                {"phase_assignments": {"reviewer.review": {"agent": "missing"}}}
            ),
            agents=(restricted,),
            phase_key="reviewer.review",
        )

    with pytest.raises(RuntimeAdmissionError, match="allowed_models"):
        resolve_phase_runtime_spec(
            spec_json=json.dumps(
                {
                    "phase_assignments": {
                        "reviewer.review": {
                            "agent": "restricted-reviewer",
                            "model": "unapproved-model",
                        }
                    }
                }
            ),
            agents=(restricted,),
            phase_key="reviewer.review",
        )

    with pytest.raises(RuntimeAdmissionError, match="allowed_providers"):
        resolve_phase_runtime_spec(
            spec_json=json.dumps(
                {
                    "phase_assignments": {
                        "reviewer.review": {
                            "agent": "restricted-reviewer",
                            "provider": "openai",
                        }
                    }
                }
            ),
            agents=(restricted,),
            phase_key="reviewer.review",
        )

    with pytest.raises(RuntimeAdmissionError, match="no agent configured"):
        resolve_phase_runtime_spec(
            spec_json=json.dumps({}),
            agents=(restricted,),
            roles=(),
            phase_key="reviewer.review",
        )


@pytest.mark.parametrize("reverse_catalog", [False, True])
def test_ephemeral_docker_reviewer_mounts_ro_uses_rm_and_no_github_or_db_creds(
    tmp_path: Path, reverse_catalog: bool
):
    bundle = tmp_path / "review_bundle.json"
    bundle.write_text('{"task": {}}', encoding="utf-8")

    agent = _agent("claude-reviewer", credential="claude-key")
    agent_cred = CredentialSettings(
        id="claude-key",
        kind="agent-auth",
        env="ANTHROPIC_API_KEY",
        purpose="reviewer",
    )

    other_agent = _agent("other-reviewer", credential="other-key", image=OTHER_IMAGE)
    other_cred = CredentialSettings(
        id="other-key",
        kind="agent-auth",
        env="OTHER_API_KEY",
        purpose="reviewer",
    )
    agents = (other_agent, agent)
    if reverse_catalog:
        agents = agents[::-1]

    captured: dict[str, object] = {}

    def fake_runner(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["stdin"] = kwargs["input"]
        captured["env"] = kwargs["env"]
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout=json.dumps(
                {
                    "verdict": "APPROVED",
                    "summary": "All acceptance criteria satisfied.",
                    "findings": [],
                    "prior_resolutions": {},
                }
            ),
            stderr="",
        )

    executor = EphemeralDockerReviewExecutor(
        agents=agents,
        credentials=(agent_cred, other_cred),
        runner=fake_runner,
        environ={
            "ANTHROPIC_API_KEY": "test-key",
            "OTHER_API_KEY": "other-test-key",
            "PG_RUNTIME_DSN": "postgresql+psycopg://secret:secret@127.0.0.1/db",
            "GITHUB_TOKEN": "ghp_secret",
            "CONTROLLER_KEY_FILE": "/run/secret/app.pem",
        },
    )

    payload = executor.execute(
        ReviewExecutionRequest(
            attempt_id="attempt-123",
            task_id="SH-02B-3",
            reviewed_head_sha="c" * 40,
            review_round=1,
            bundle_path=bundle,
            runtime_spec=RuntimeSpec(
                runtime="claude",
                provider="anthropic",
                model="claude-sonnet-4-6",
                effort="high",
                agent_id=agent.id,
            ),
        )
    )

    assert payload.verdict == "APPROVED"
    cmd = captured["cmd"]
    assert isinstance(cmd, list)
    assert "--rm" in cmd
    assert cmd.count("--name") == 1
    assert re.fullmatch(
        r"my-wfc-review-sh-02b-3-r1-[a-f0-9]{32}",
        cmd[cmd.index("--name") + 1],
    )
    assert "--read-only" in cmd
    assert f"type=bind,src={bundle},dst={CONTAINER_BUNDLE_PATH},readonly" in cmd
    # MAJOR-01: pass --env <name> only on argv, never KEY=VALUE or secret value
    assert "--env" in cmd
    assert "ANTHROPIC_API_KEY" in cmd
    assert "OTHER_API_KEY" not in cmd
    assert cmd[-2] == REVIEWER_IMAGE
    joined = " ".join(cmd)
    assert "test-key" not in joined
    assert "ANTHROPIC_API_KEY=" not in joined
    assert "PG_RUNTIME_DSN" not in joined
    assert "GITHUB_TOKEN" not in joined
    assert ".pem" not in joined

    runner_env = captured["env"]
    assert isinstance(runner_env, dict)
    assert runner_env["ANTHROPIC_API_KEY"] == "test-key"
    assert "PG_RUNTIME_DSN" not in runner_env
    assert "GITHUB_TOKEN" not in runner_env
    assert "CONTROLLER_KEY_FILE" not in runner_env

    wire_req = decode_request(captured["stdin"])
    assert wire_req.role == "reviewer"
    assert wire_req.input_sha == "c" * 40


@pytest.mark.parametrize(
    "task_id",
    ["SH-OBS-1", "--TASK / Unsafe:ID\n", "任務🚀", "A" * 1000, "...___---"],
)
def test_review_container_name_is_safe_deterministic_and_attempt_specific(
    tmp_path: Path, task_id: str
):
    bundle = tmp_path / "review_bundle.json"
    bundle.write_text("{}", encoding="utf-8")
    agent = _agent("claude-reviewer")
    executor = EphemeralDockerReviewExecutor(agents=(agent,), environ={})
    request = ReviewExecutionRequest(
        attempt_id="retry / ONE",
        task_id=task_id,
        reviewed_head_sha="c" * 40,
        review_round=1,
        bundle_path=bundle,
        runtime_spec=RuntimeSpec(
            runtime="claude", provider="anthropic", model="claude-sonnet-4-6"
        ),
    )

    def name_for(req: ReviewExecutionRequest) -> str:
        cmd = executor.build_docker_command(req, agent=agent, credential=None)
        assert cmd.count("--name") == 1
        name = cmd[cmd.index("--name") + 1]
        assert re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", name)
        assert name.startswith("my-wfc-review-")
        assert f"-r{req.review_round}-" in name
        return name

    name = name_for(request)
    assert name_for(request) == name
    assert name_for(replace(request, review_round=2)) != name
    assert name_for(replace(request, attempt_id="retry / TWO")) != name
    # Distinguish task IDs even when their readable slugs normalize identically.
    assert name_for(replace(request, task_id=task_id.lower() + "/")) != name


@pytest.mark.parametrize(
    "task_ids", [("TASK/ID", "TASK:ID"), ("A" * 100, "A" * 99 + "B")]
)
def test_review_container_name_distinguishes_normalized_or_truncated_task_ids(
    tmp_path: Path, task_ids: tuple[str, str]
):
    bundle = tmp_path / "review_bundle.json"
    bundle.write_text("{}", encoding="utf-8")
    agent = _agent("claude-reviewer")
    executor = EphemeralDockerReviewExecutor(agents=(agent,), environ={})
    names = []
    for task_id in task_ids:
        request = ReviewExecutionRequest(
            attempt_id="same-attempt",
            task_id=task_id,
            reviewed_head_sha="c" * 40,
            review_round=1,
            bundle_path=bundle,
            runtime_spec=RuntimeSpec(
                runtime="claude", provider="anthropic", model="claude-sonnet-4-6"
            ),
        )
        cmd = executor.build_docker_command(request, agent=agent, credential=None)
        names.append(cmd[cmd.index("--name") + 1])
    assert names[0].rsplit("-", 1)[0] == names[1].rsplit("-", 1)[0]
    assert names[0] != names[1]


@pytest.mark.parametrize(
    ("runtime", "provider", "model", "home", "purpose_label"),
    [
        ("codex", "openai", "gpt-6-luna", ".codex", CODEX_AUTH_PURPOSE_LABEL),
        ("agy", "google", "gemini-3-pro", ".gemini", AGY_AUTH_PURPOSE_LABEL),
    ],
)
@pytest.mark.parametrize(
    "failure",
    [None, "missing", "wrong-label", "local-options", "invalid-name", "env-only"],
)
def test_oauth_reviewer_admits_only_selected_existing_volume(
    tmp_path: Path,
    runtime: str,
    provider: str,
    model: str,
    home: str,
    purpose_label: str,
    failure: str | None,
):
    bundle = tmp_path / "review_bundle.json"
    bundle.write_text("{}", encoding="utf-8")
    prefix = f"agent-workflow-{runtime}-auth-"
    volume_name = prefix + "reviewer-fixture"
    if failure == "env-only":
        volume_name = None
    expected_error = {
        "missing": "could not inspect",
        "wrong-label": "metadata differs",
        "local-options": "metadata differs",
        "invalid-name": f"approved {runtime.capitalize()} auth volume name",
        "env-only": f"approved {runtime.capitalize()} auth volume name",
    }.get(failure)
    agent = _agent(
        "selected-reviewer",
        runtime=runtime,
        provider=provider,
        model=model,
        effort=None,
    )
    coder = agent.model_copy(
        update={"id": "coder", "credential": "coder-auth", "image": OTHER_IMAGE}
    )
    coder_volume = prefix + "coder-fixture"
    selected_credential = CredentialSettings(
        id=agent.credential,
        kind="agent-auth",
        volume=volume_name,
        env="REVIEWER_API_KEY" if volume_name is None else None,
        purpose="reviewer",
    )
    if failure == "invalid-name":
        volume_name = "agent-workflow-reviewer-fixture"
        if runtime == "agy":
            volume_name += ",readonly"
        selected_credential = selected_credential.model_copy(
            update={"volume": volume_name}
        )
    coder_credential = CredentialSettings(
        id=coder.credential, kind="agent-auth", volume=coder_volume, purpose="coder"
    )
    endpoint = "npipe:////./pipe/reviewer-fixture"
    calls = []

    def fake_runner(cmd, **kwargs):
        calls.append(cmd)
        env = kwargs["env"]
        assert {"GITHUB_TOKEN", "DATABASE_URL", "CONTROLLER_KEY_FILE"}.isdisjoint(env)
        if cmd[1:3] == ["context", "inspect"]:
            assert env["DOCKER_CONTEXT"] == "review-context"
            return subprocess.CompletedProcess(cmd, 0, endpoint + "\n", "")
        assert cmd[:3] == ["docker", "--host", endpoint]
        assert "DOCKER_CONTEXT" not in env
        if cmd[3:5] == ["volume", "inspect"]:
            assert cmd[5:] == [volume_name]
            if failure == "missing":
                return subprocess.CompletedProcess(cmd, 1, "", "volume does not exist")
            metadata = {
                "Name": volume_name,
                "Driver": "local",
                "Labels": {
                    purpose_label: "wrong" if failure == "wrong-label" else runtime
                },
                "Options": {"device": "/unexpected"}
                if failure == "local-options"
                else None,
            }
            return subprocess.CompletedProcess(cmd, 0, json.dumps([metadata]), "")
        assert expected_error is None
        assert cmd[3] == "run"
        assert cmd[-2:] == [agent.image, "review"]
        assert {
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--rm",
        } <= set(cmd)
        assert "/tmp:rw,nosuid,nodev,noexec,size=64m" in cmd
        assert [
            cmd[index + 1] for index, arg in enumerate(cmd) if arg == "--mount"
        ] == [
            f"type=bind,src={bundle},dst={CONTAINER_BUNDLE_PATH},readonly",
            f"type=volume,src={volume_name},dst=/home/coder/{home}",
        ]
        assert [
            cmd[index + 1].split("=")[0]
            for index, arg in enumerate(cmd)
            if arg == "--env"
        ] == [
            "WFC_REVIEW_BUNDLE",
            "WFC_REVIEW_MODEL",
            "WFC_RUNTIME_SECONDS",
        ] + (["CODEX_HOME"] if runtime == "codex" else [])
        if runtime == "codex":
            assert "CODEX_HOME=/home/coder/.codex" in cmd
        wire_request = decode_request(kwargs["input"])
        assert wire_request.role == "reviewer"
        return subprocess.CompletedProcess(
            cmd,
            0,
            '{"verdict":"APPROVED","summary":"Reviewed","findings":[],"prior_resolutions":{}}',
            "",
        )

    executor = EphemeralDockerReviewExecutor(
        agents=(coder, agent),
        credentials=(coder_credential, selected_credential),
        runner=fake_runner,
        environ={
            "DOCKER_CONTEXT": "review-context",
            "DOCKER_HOST": "npipe:////./pipe/wrong-fixture",
            "GITHUB_TOKEN": "synthetic",
            "DATABASE_URL": "synthetic",
            "CONTROLLER_KEY_FILE": "/synthetic/key.pem",
            "REVIEWER_API_KEY": "synthetic",
        },
    )
    request = ReviewExecutionRequest(
        attempt_id="attempt-review-volume",
        task_id="SH-04B-1C.2",
        reviewed_head_sha="c" * 40,
        review_round=1,
        bundle_path=bundle,
        runtime_spec=RuntimeSpec(runtime, provider, model, None, agent_id=agent.id),
    )
    if expected_error:
        with pytest.raises(RuntimeAdmissionError, match=expected_error):
            executor.execute(request)
        assert len(calls) == (1 if failure in {"invalid-name", "env-only"} else 2)
    else:
        assert executor.execute(request).verdict == "APPROVED"
        assert len(calls) == 3


@pytest.mark.parametrize(
    ("selected_id", "selected_agent", "error"),
    [
        ("missing-reviewer", _agent("selected-reviewer"), "no enabled catalog agent"),
        (
            "selected-reviewer",
            _agent("selected-reviewer", enabled=False),
            "no enabled catalog agent",
        ),
        (
            "selected-reviewer",
            _agent("selected-reviewer", runtime="gemini"),
            "no enabled catalog agent",
        ),
        (
            "selected-reviewer",
            _agent(
                "selected-reviewer", provider="vertex", allowed_providers=("vertex",)
            ),
            "no enabled catalog agent",
        ),
        (
            "selected-reviewer",
            _agent(
                "selected-reviewer",
                model="other-model",
                allowed_models=("other-model",),
            ),
            "no enabled catalog agent",
        ),
        (
            "selected-reviewer",
            _agent("selected-reviewer", credential="missing-key"),
            "missing configured reviewer agent-auth credential",
        ),
        (
            "selected-reviewer",
            _agent("selected-reviewer", credential="github-key"),
            "may only use agent-auth credentials",
        ),
        (None, _agent("selected-reviewer"), "multiple catalog agents"),
    ],
)
def test_ephemeral_docker_reviewer_rejects_invalid_or_ambiguous_agent_selection(
    tmp_path: Path,
    selected_id: str | None,
    selected_agent: AgentSettings,
    error: str,
):
    bundle = tmp_path / "review_bundle.json"
    bundle.write_text("{}", encoding="utf-8")
    executor = EphemeralDockerReviewExecutor(
        agents=(_agent("fallback-reviewer"), selected_agent),
        credentials=(
            CredentialSettings(
                id="reviewer-auth",
                kind="agent-auth",
                env="ANTHROPIC_API_KEY",
                purpose="reviewer",
            ),
            CredentialSettings(
                id="github-key", kind="github-app", env="GITHUB_APP_KEY_FILE"
            ),
        ),
        runner=lambda *args, **kwargs: pytest.fail("must not launch container"),
        environ={"ANTHROPIC_API_KEY": "test-key"},
    )
    req = ReviewExecutionRequest(
        attempt_id="attempt-agent-selection",
        task_id="SH-04B-1B.1",
        reviewed_head_sha="c" * 40,
        review_round=1,
        bundle_path=bundle,
        runtime_spec=RuntimeSpec(
            "claude", "anthropic", "claude-sonnet-4-6", "high", agent_id=selected_id
        ),
    )

    with pytest.raises(RuntimeAdmissionError, match=error):
        executor.execute(req)


def test_ephemeral_docker_reviewer_fails_closed_when_credential_env_missing_or_empty(
    tmp_path: Path,
):
    bundle = tmp_path / "review_bundle.json"
    bundle.write_text("{}", encoding="utf-8")
    agent = _agent("claude-reviewer", credential="claude-key")
    agent_cred = CredentialSettings(
        id="claude-key",
        kind="agent-auth",
        env="ANTHROPIC_API_KEY",
        purpose="reviewer",
    )
    req = ReviewExecutionRequest(
        attempt_id="attempt-missing-env",
        task_id="SH-02B-3",
        reviewed_head_sha="c" * 40,
        review_round=1,
        bundle_path=bundle,
        runtime_spec=RuntimeSpec("claude", "anthropic", "claude-sonnet-4-6", "high"),
    )

    for bad_env in ({}, {"ANTHROPIC_API_KEY": ""}):
        executor = EphemeralDockerReviewExecutor(
            agents=(agent,),
            credentials=(agent_cred,),
            runner=lambda *a, **kw: pytest.fail("must not launch container"),
            environ=bad_env,
        )
        with pytest.raises(RuntimeAdmissionError, match="missing required agent-auth"):
            executor.execute(req)


def test_ephemeral_docker_reviewer_fails_closed_on_nonzero_exit_or_bad_json(
    tmp_path: Path,
):
    bundle = tmp_path / "review_bundle.json"
    bundle.write_text("{}", encoding="utf-8")
    agent = _agent("claude-reviewer")
    credentials = (
        CredentialSettings(
            id="reviewer-auth",
            kind="agent-auth",
            volume="agent-workflow-reviewer",
            purpose="reviewer",
        ),
    )
    req = ReviewExecutionRequest(
        attempt_id="attempt-err",
        task_id="SH-02B-3",
        reviewed_head_sha="d" * 40,
        review_round=1,
        bundle_path=bundle,
        runtime_spec=RuntimeSpec("claude", "anthropic", "claude-sonnet-4-6", "high"),
    )

    failing_executor = EphemeralDockerReviewExecutor(
        agents=(agent,),
        credentials=credentials,
        runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "boom"),
    )
    with pytest.raises(RuntimeContractError, match="exited with status 1"):
        failing_executor.execute(req)

    bad_json_executor = EphemeralDockerReviewExecutor(
        agents=(agent,),
        credentials=credentials,
        runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "not-json", ""),
    )
    with pytest.raises(RuntimeContractError, match="non-JSON"):
        bad_json_executor.execute(req)

    missing_req = ReviewExecutionRequest(
        attempt_id="attempt-missing",
        task_id="SH-02B-3",
        reviewed_head_sha="d" * 40,
        review_round=1,
        bundle_path=tmp_path / "missing.json",
        runtime_spec=RuntimeSpec("claude", "anthropic", "claude-sonnet-4-6", "high"),
    )
    with pytest.raises(InvalidApplicationRequestError, match="existing non-symlink"):
        bad_json_executor.execute(missing_req)
