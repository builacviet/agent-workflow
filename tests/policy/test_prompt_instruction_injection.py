"""Focused tests for SH-04C-1: safe instruction loading, prompt injection, YAML defaults, and shared review prompt."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workflow.app_config import AppConfig
from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.review.bundle import (
    CiDigest,
    DeterministicChecks,
    ReviewBundle,
    ReviewBundleDiff,
    ReviewBundleTask,
    ReviewExecutionRequest,
    ReviewVerdictPayload,
    StagedReviewBundle,
)
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.review.use_cases.run_review_pass import (
    RunReviewPassInput,
    RunReviewPassUseCase,
)
from agent_workflow.application.review.use_cases.write_contracts import (
    ClaimReviewOutput,
    SubmitReviewOutput,
)
from agent_workflow.application.runtime.dtos import (
    RuntimePlan,
    RuntimeSpec,
)
from agent_workflow.application.runtime.ports import RuntimeAdapters
from agent_workflow.application.runtime.prompts import (
    CODE_PROMPT_HEADER,
    REVIEW_PROMPT_HEADER,
    load_and_format_instructions,
    load_safe_instruction_file,
)
from agent_workflow.application.runtime.services.agent_execution import (
    AgentExecutionService,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
)
from agent_workflow.contracts.agent_runtime import (
    WIRE_VERSION,
    AgentSpec,
    ExecuteAgentRequest,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.infrastructure.config.controller_settings import (
    AgentSettings,
    CredentialSettings,
)
from agent_workflow.infrastructure.review.docker_reviewer import (
    CONTAINER_BUNDLE_PATH,
    EphemeralDockerReviewExecutor,
)
from agent_workflow.workers.agent_runtime.application.executor_helpers import (
    REVIEW_VERDICT_CONTRACT,
    build_review_prompt,
)
from agent_workflow.workers.agent_runtime.infrastructure import (
    agy_executor,
    codex_executor,
    gemini_executor,
)
from agent_workflow.workers.agent_runtime.infrastructure.agy_executor import (
    AgyCliExecutor,
)
from agent_workflow.workers.agent_runtime.infrastructure.codex_executor import (
    CodexCliExecutor,
)
from agent_workflow.workers.agent_runtime.infrastructure.gemini_executor import (
    GeminiCliExecutor,
)


def _try_symlink(link_path: Path, target_path: Path, *, is_dir: bool = False) -> None:
    try:
        os.symlink(target_path, link_path, target_is_directory=is_dir)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink creation unavailable in environment: {exc}")


# ---------------------------------------------------------------------------
# Safe instruction loader negative & positive tests
# ---------------------------------------------------------------------------


def test_load_safe_instruction_file_reads_valid_bounded_utf8(tmp_path: Path) -> None:
    doc = tmp_path / "docs" / "roles" / "worker-dev.md"
    doc.parent.mkdir(parents=True)
    doc.write_text("# Dev Worker\nFollow R2.\n", encoding="utf-8")

    content = load_safe_instruction_file(tmp_path, "docs/roles/worker-dev.md")
    assert content == "# Dev Worker\nFollow R2."

    formatted = load_and_format_instructions(
        tmp_path,
        role_path="docs/roles/worker-dev.md",
        phase_path="docs/roles/worker-dev.md",
    )
    assert formatted.startswith("[Role Instructions]\n# Dev Worker")
    assert "[Phase Instructions]\n# Dev Worker" in formatted


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        "/etc/passwd",
        "../secret.md",
        "docs/../../secret.md",
        "docs/./worker.md",
        "docs\\roles\\worker.md",
        "-flag.md",
        "docs/roles//worker.md",
    ],
)
def test_load_safe_instruction_file_rejects_traversal_and_malformed_paths(
    tmp_path: Path, bad_path: str
) -> None:
    with pytest.raises(InvalidApplicationRequestError):
        load_safe_instruction_file(tmp_path, bad_path)


def test_load_safe_instruction_file_rejects_missing_and_empty_files(
    tmp_path: Path,
) -> None:
    with pytest.raises(InvalidApplicationRequestError, match="missing"):
        load_safe_instruction_file(tmp_path, "docs/missing.md")

    empty_doc = tmp_path / "docs" / "empty.md"
    empty_doc.parent.mkdir(parents=True)
    empty_doc.write_text("   \n\t ", encoding="utf-8")
    with pytest.raises(InvalidApplicationRequestError, match="empty"):
        load_safe_instruction_file(tmp_path, "docs/empty.md")


def test_load_safe_instruction_file_rejects_oversized_and_non_utf8(
    tmp_path: Path,
) -> None:
    big_doc = tmp_path / "docs" / "big.md"
    big_doc.parent.mkdir(parents=True)
    big_doc.write_text("x" * 128, encoding="utf-8")
    with pytest.raises(InvalidApplicationRequestError, match="byte limit"):
        load_safe_instruction_file(tmp_path, "docs/big.md", max_bytes=64)

    bin_doc = tmp_path / "docs" / "bin.md"
    bin_doc.write_bytes(b"\xff\xfe\x00\x80")
    with pytest.raises(InvalidApplicationRequestError, match="UTF-8"):
        load_safe_instruction_file(tmp_path, "docs/bin.md")


def test_load_safe_instruction_file_rejects_file_and_dir_symlinks(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("secret", encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)

    link_file = repo / "docs" / "link.md"
    _try_symlink(link_file, outside, is_dir=False)
    with pytest.raises(InvalidApplicationRequestError, match="symlink"):
        load_safe_instruction_file(repo, "docs/link.md")

    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (outside_dir / "role.md").write_text("secret", encoding="utf-8")
    link_dir = repo / "docs" / "linked_dir"
    _try_symlink(link_dir, outside_dir, is_dir=True)
    with pytest.raises(InvalidApplicationRequestError, match="symlink"):
        load_safe_instruction_file(repo, "docs/linked_dir/role.md")


# ---------------------------------------------------------------------------
# Dev & Reviewer instruction injection tests
# ---------------------------------------------------------------------------


def test_dev_agent_execution_injects_role_and_phase_instructions(
    tmp_path: Path,
) -> None:
    source_dir = tmp_path / "workspace"
    (source_dir / "docs" / "roles").mkdir(parents=True)
    (source_dir / "docs" / "conventions").mkdir(parents=True)
    (source_dir / "tests" / "policy").mkdir(parents=True)
    (source_dir / "tests" / "policy" / "test_architecture_boundary.py").write_text(
        "", encoding="utf-8"
    )
    (source_dir / "docs" / "roles" / "worker-dev.md").write_text(
        "DEV ROLE RULE", encoding="utf-8"
    )
    (source_dir / "docs" / "conventions" / "engineering-standards.md").write_text(
        "ENG STANDARD RULE", encoding="utf-8"
    )

    captured_prompts: list[str] = []
    digests = iter(["digest-before", "digest-after", "digest-after"])

    class FakeEngine:
        def require_leadership(self) -> None:
            return None

        def validate_image(self, image_id: str | None) -> None:
            return None

        def bind_engine(self, dispatch_id: str):
            from contextlib import nullcontext

            return nullcontext()

        def assert_engine(self, dispatch_id: str) -> None:
            return None

        def run_stage(
            self, claim, stage_or_source, stage_name: str, payload: str
        ) -> None:
            return None

        def run_code(
            self, claim, source, plan, request, prompt: str, approved_image_id
        ) -> tuple[str, str]:
            captured_prompts.append(prompt)
            return ("{}", "sha256:" + "2" * 64)

        def stop(self, dispatch_id: str) -> None:
            return None

        def release_engine(self, dispatch_id: str) -> None:
            return None

    class FakeWorkspace:
        def prepare_stage(self, claim, context):
            return (
                tmp_path / "stage",
                {"write_paths": ["src/a.py"], "handoff_path": ".handoff/T1.md"},
            )

        def source(self, stage) -> Path:
            return source_dir

        def source_digest(self, source) -> str:
            return next(digests)

        def check_source_digest(self, source, expected: str) -> None:
            return None

        def validated_result(self, stage, claim, context):
            return SimpleNamespace(
                head_sha="b" * 40, pr_url="https://github.com/o/r/pull/1"
            )

    class FakeRegistry:
        def plan(self, request):
            return RuntimePlan(command=("codex",))

        def approved_image_id(self, request):
            return "sha256:" + "2" * 64

        def result(self, request, output, *, observed_image_id=None):
            return SimpleNamespace(
                declared_runtime_version="0.161.0",
                observed_image_id=observed_image_id or "",
                telemetry={},
            )

    class FakeDispatch:
        def record_runtime_evidence(self, *args, **kwargs) -> None:
            return None

    class FakeHandoff:
        def __enter__(self):
            return self

        def __exit__(self, *args) -> None:
            return None

        def execute(self, req) -> None:
            return None

    task = ReviewTask(
        task_id="SH-04C-1",
        repository="builacviet/agent-workflow",
        branch="codex/sh-04c-1",
        base_sha="a" * 40,
        current_head_sha="a" * 40,
        status="IN_PROGRESS",
        completed_review_rounds=0,
        spec_json=json.dumps({"title": "Test"}),
        requested_effort="medium",
        require_verified_effort=False,
        max_review_rounds=2,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        context_paths=(),
    )
    details = CoderAssignmentOutput(
        context=GetReviewContextOutput(
            task=task,
            previous_reviews=(),
            rounds_remaining=2,
            previous_reviewed_sha=None,
            review_round=1,
            previous_verdict=None,
            events=(),
        ),
        unresolved_findings=(),
    )
    claim = DispatchClaim(
        dispatch_id="d" * 32,
        task_id="SH-04C-1",
        input_sha="a" * 40,
        identity=DispatchIdentity(1, 2, "coder-app", 3),
        deadline=time.time() + 60,
        round_number=1,
    )
    assignment = {
        "task_id": "SH-04C-1",
        "details": details,
        "status": "IN_PROGRESS",
        "completed_review_rounds": 0,
        "base_sha": "a" * 40,
        "current_head_sha": "a" * 40,
    }

    service = AgentExecutionService(
        adapter_factory=lambda _g: RuntimeAdapters(FakeEngine(), FakeWorkspace()),
        runtime_spec=lambda: RuntimeSpec("codex", "openai", "gpt-5.4", "medium"),
        registry=FakeRegistry(),
        assignment_payload=lambda _d: {
            "task_id": "SH-04C-1",
            "repository": "builacviet/agent-workflow",
            "branch": "codex/sh-04c-1",
            "base_sha": "a" * 40,
            "allowed_write_paths": ["src/a.py"],
        },
        dispatch=FakeDispatch(),
        handoff_provider=FakeHandoff,
        require_ci_tracking=False,
        dev_instruction_paths=(
            "docs/roles/worker-dev.md",
            "docs/conventions/engineering-standards.md",
        ),
    )
    service.execute(claim, assignment, lambda: None)

    assert len(captured_prompts) == 1
    prompt = captured_prompts[0]
    assert prompt.startswith(CODE_PROMPT_HEADER)
    role_idx = prompt.index("[Role Instructions]\nDEV ROLE RULE")
    phase_idx = prompt.index("[Phase Instructions]\nENG STANDARD RULE")
    json_idx = prompt.index('{"task_id":')
    assert role_idx < phase_idx < json_idx


def test_reviewer_use_case_and_docker_executor_inject_instructions(
    tmp_path: Path,
) -> None:
    (tmp_path / "docs" / "roles").mkdir(parents=True)
    (tmp_path / "docs" / "roles" / "worker-reviewer.md").write_text(
        "REVIEWER ROLE RULE", encoding="utf-8"
    )
    (tmp_path / "docs" / "conventions").mkdir()
    (tmp_path / "docs" / "conventions" / "engineering-standards.md").write_text(
        "ENG STANDARD RULE", encoding="utf-8"
    )

    bundle_file = tmp_path / "bundle.json"
    bundle_file.write_text("{}", encoding="utf-8")
    head_sha = "b" * 40

    task = ReviewTask(
        task_id="SH-04C-1",
        repository="builacviet/agent-workflow",
        branch="codex/sh-04c-1",
        base_sha="a" * 40,
        current_head_sha=head_sha,
        status=WorkflowStatus.READY_IN_REVIEW.value,
        completed_review_rounds=0,
        spec_json="{}",
        requested_effort="medium",
        require_verified_effort=False,
        max_review_rounds=2,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        context_paths=(),
    )
    ctx = GetReviewContextOutput(
        task=task,
        previous_reviews=(),
        rounds_remaining=2,
        previous_reviewed_sha=None,
        review_round=1,
        previous_verdict=None,
        events=(),
    )
    bundle = ReviewBundle(
        task=ReviewBundleTask(
            task_id="SH-04C-1",
            title="Test",
            repository="builacviet/agent-workflow",
            branch="codex/sh-04c-1",
            base_sha="a" * 40,
            current_head_sha=head_sha,
            acceptance_criteria=("AC-01",),
            definition_of_done="Done",
            allowed_write_paths=("src/",),
            review_round=1,
            rounds_remaining=2,
            previous_reviewed_sha=None,
            previous_reviews=(),
        ),
        deterministic_checks=DeterministicChecks((), (), ()),
        ci_digest=CiDigest("SUCCESS", head_sha),
        diff=ReviewBundleDiff("a" * 40, head_sha, False, "", False),
    )

    captured_requests: list[ReviewExecutionRequest] = []

    class FakeExecutor:
        def execute(self, request: ReviewExecutionRequest) -> ReviewVerdictPayload:
            captured_requests.append(request)
            return ReviewVerdictPayload(
                verdict="APPROVED",
                summary="Looks good",
                findings=[],
                prior_resolutions={},
            )

    use_case = RunReviewPassUseCase(
        list_queue=SimpleNamespace(execute=lambda _e=None: ()),  # type: ignore[arg-type]
        get_context=SimpleNamespace(execute=lambda _i: ctx),  # type: ignore[arg-type]
        claim_review=SimpleNamespace(
            execute=lambda _i: ClaimReviewOutput(
                "claim-1", "SH-04C-1", head_sha, 1, lease_expiration=time.time() + 60
            )
        ),  # type: ignore[arg-type]
        submit_review=SimpleNamespace(
            execute=lambda _i: SubmitReviewOutput(
                "rev-1", "SH-04C-1", head_sha, 1, WorkflowStatus.APPROVED
            )
        ),  # type: ignore[arg-type]
        bundle_builder=SimpleNamespace(
            build_and_stage=lambda **_kw: StagedReviewBundle(
                "claim-1", bundle_file, bundle
            )
        ),  # type: ignore[arg-type]
        executor=FakeExecutor(),
        resolve_runtime_spec=lambda _c: RuntimeSpec(
            "gemini", "google", "gemini-2.5-pro", None, agent_id="gem-rev"
        ),
        reviewer_instruction_paths=(
            "docs/roles/worker-reviewer.md",
            "docs/conventions/engineering-standards.md",
        ),
        repo_path=tmp_path,
    )

    out = use_case.execute(RunReviewPassInput(task_id="SH-04C-1"))
    assert out.reviewed is True
    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.instructions is not None
    assert "[Role Instructions]\nREVIEWER ROLE RULE" in req.instructions
    assert "[Phase Instructions]\nENG STANDARD RULE" in req.instructions

    # Verify EphemeralDockerReviewExecutor embeds instructions into wire_request.prompt
    captured_stdin: list[str] = []

    def fake_runner(cmd, **kwargs):
        captured_stdin.append(kwargs["input"])
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "verdict": "APPROVED",
                    "summary": "ok",
                    "findings": [],
                    "prior_resolutions": {},
                }
            ),
            stderr="",
        )

    docker_exec = EphemeralDockerReviewExecutor(
        agents=(
            AgentSettings(
                id="gem-rev",
                runtime="gemini",
                provider="google",
                model="gemini-2.5-pro",
                enabled=True,
                image="sha256:" + "3" * 64,
                credential="gem-auth",
            ),
        ),
        credentials=(
            CredentialSettings(
                id="gem-auth",
                kind="agent-auth",
                purpose="gemini-auth",
                env="GEMINI_API_KEY",
            ),
        ),
        runner=fake_runner,
        environ={"GEMINI_API_KEY": "synthetic"},
    )
    docker_exec.execute(req)
    wire_payload = json.loads(captured_stdin[0])
    expected_header = REVIEW_PROMPT_HEADER.format(bundle_path=CONTAINER_BUNDLE_PATH)
    assert wire_payload["prompt"].startswith(expected_header)
    assert "[Role Instructions]\nREVIEWER ROLE RULE" in wire_payload["prompt"]
    assert "[Phase Instructions]\nENG STANDARD RULE" in wire_payload["prompt"]


# ---------------------------------------------------------------------------
# YAML v2 role-appropriate defaults test
# ---------------------------------------------------------------------------


def test_yaml_v2_uses_valid_role_appropriate_defaults() -> None:
    yaml_text = """\
version: 2
sandbox_state_dir: /srv/agent-workflow/sandbox-state
system:
  scratch: /srv/agent-workflow/scratch
trusted_git:
  image: agent-workflow-trusted-git:latest
identities:
  controller:
    app_id: 1001
    installation_id: 2001
    app_slug: ctrl
    bot_id: 3001
    key_env: CTRL_KEY_FILE
  worker:
    app_id: 1002
    installation_id: 2002
    app_slug: worker
    bot_id: 3002
    key_env: WORKER_KEY_FILE
agents:
  coder:
    runtime: codex
    provider: openai
    model: gpt-5.4
    image: agent-workflow-codex:latest
    auth_volume: agent-workflow-codex-auth-example
  reviewer:
    runtime: gemini
    provider: google
    model: gemini-2.5-pro
    image: agent-workflow-gemini:latest
    auth_env: GEMINI_API_KEY
roles:
  - id: dev
    phase: code
    agent: coder
  - id: reviewer
    phase: review
    agent: reviewer
dispatch:
  worktrees_root: /srv/agent-workflow/worktrees
"""
    cfg = AppConfig.from_yaml(yaml_text, mode="dispatch")
    roles_by_id = {role.id: role for role in cfg.roles}
    assert roles_by_id["dev"].role_instructions == "docs/roles/worker-dev.md"
    assert (
        roles_by_id["dev"].phase_instructions
        == "docs/conventions/engineering-standards.md"
    )
    assert roles_by_id["reviewer"].role_instructions == "docs/roles/worker-reviewer.md"
    assert (
        roles_by_id["reviewer"].phase_instructions
        == "docs/conventions/engineering-standards.md"
    )


# ---------------------------------------------------------------------------
# Shared build_review_prompt across all 3 executors
# ---------------------------------------------------------------------------


def test_build_review_prompt_shared_across_codex_agy_and_gemini(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle_data = {"task": {"task_id": "SH-04C-1"}, "head_sha": "b" * 40}
    bundle_path = tmp_path / "bundle.json"
    bundle_path.write_text(json.dumps(bundle_data), encoding="utf-8")
    verdict_obj = {
        "verdict": "APPROVED",
        "summary": "All good",
        "findings": [],
        "prior_resolutions": {},
        "blocking_count": 0,
        "reviewed_head_sha": "b" * 40,
    }
    expected_prompt = build_review_prompt("Review header", bundle_data)
    assert REVIEW_VERDICT_CONTRACT in expected_prompt

    # 1. Codex
    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    (codex_home / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    codex_inputs: list[str] = []

    def fake_codex_run(cmd, **kwargs):
        codex_inputs.append(kwargs["input"])
        out_idx = cmd.index("--output-last-message") + 1
        Path(cmd[out_idx]).write_text(json.dumps(verdict_obj), encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(codex_executor.subprocess, "run", fake_codex_run)
    CodexCliExecutor().execute_review(
        ExecuteAgentRequest(
            version=WIRE_VERSION,
            dispatch_id="a" * 32,
            input_sha="b" * 40,
            spec=AgentSpec("codex", "openai", "gpt-5.4", "medium"),
            role="reviewer",
            prompt="Review header",
            deadline=time.time() + 60,
        ),
        bundle_path,
    )
    assert codex_inputs == [expected_prompt]

    # 2. Agy
    agy_home = tmp_path / "agy_home"
    (agy_home / ".gemini").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(agy_home))
    agy_cmds: list[list[str]] = []

    def fake_agy_run(cmd, **kwargs):
        agy_cmds.append(cmd)
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"structured_output": verdict_obj}),
            stderr="",
        )

    monkeypatch.setattr(agy_executor.subprocess, "run", fake_agy_run)
    AgyCliExecutor().execute_review(
        ExecuteAgentRequest(
            version=WIRE_VERSION,
            dispatch_id="a" * 32,
            input_sha="b" * 40,
            spec=AgentSpec("agy", "google", "gemini-3-pro", "medium"),
            role="reviewer",
            prompt="Review header",
            deadline=time.time() + 60,
        ),
        bundle_path,
    )
    assert agy_cmds[0][2] == expected_prompt

    # 3. Gemini
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-key")
    gemini_inputs: list[str] = []

    def fake_gemini_run(cmd, **kwargs):
        gemini_inputs.append(kwargs["input"])
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"response": json.dumps(verdict_obj)}),
            stderr="",
        )

    monkeypatch.setattr(gemini_executor.subprocess, "run", fake_gemini_run)
    GeminiCliExecutor().execute_review(
        ExecuteAgentRequest(
            version=WIRE_VERSION,
            dispatch_id="a" * 32,
            input_sha="b" * 40,
            spec=AgentSpec("gemini", "google", "gemini-2.5-pro", None),
            role="reviewer",
            prompt="Review header",
            deadline=time.time() + 60,
        ),
        bundle_path,
    )
    assert gemini_inputs == [expected_prompt]
