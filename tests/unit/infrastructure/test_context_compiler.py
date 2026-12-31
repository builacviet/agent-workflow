"""Unit tests for SH-03-1 pre-dispatch Python AST context compiler and wiring."""

from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.context_brief import (
    FileBrief,
    SymbolSignature,
    WorkerBrief,
)
from agent_workflow.application.runtime.dtos import (
    RuntimePlan,
    RuntimeSpec,
    WorkerResult,
)
from agent_workflow.application.runtime.ports import (
    PublishedResult,
    RuntimeAdapters,
    WorkerEnvelope,
)
from agent_workflow.application.runtime.services.agent_execution import (
    AgentExecutionService,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
)
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.infrastructure.review.bundle_builder import (
    PROTECTED_EXACT_PATHS,
    PROTECTED_PREFIXES,
)
from agent_workflow.infrastructure.runtime.context_compiler import (
    AstWorkerContextCompiler,
)

BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40


def _sample_assignment(
    context_paths: list[str], *, round_num: int = 1
) -> dict[str, object]:
    return {
        "task_id": "SH-03-1",
        "title": "Pre-Dispatch Python Context Compiler",
        "repository": "builacviet/agent-workflow",
        "branch": "codex/sh-03-1-context-compiler",
        "base_sha": BASE_SHA,
        "review_round": round_num,
        "acceptance_criteria": [
            "AC-01: Immutable DTOs and port",
            "AC-02: Pure-Python AST context compiler",
        ],
        "definition_of_done": ["Ruff and pytest green"],
        "context_paths": context_paths,
        "unresolved_findings": (
            [
                {
                    "finding_id": "F-1",
                    "severity": "major",
                    "message": "Preserve contract fields on truncation",
                    "resolution_status": "OPEN",
                }
            ]
            if round_num > 1
            else []
        ),
    }


def test_context_brief_dtos_are_immutable_and_serializable() -> None:
    sym = SymbolSignature(
        kind="function",
        name="run",
        signature="def run(x: int) -> str",
        line=10,
    )
    file_brief = FileBrief(
        path="src/pkg/mod.py",
        exists=True,
        symbols=(sym,),
        direct_callers=("src/pkg/caller.py",),
    )
    brief = WorkerBrief(
        task_id="T-1",
        title="Demo",
        repository="builacviet/agent-workflow",
        branch="codex/demo",
        base_sha=BASE_SHA,
        review_round=1,
        acceptance_criteria=("AC-1",),
        definition_of_done=("DoD-1",),
        allowed_write_paths=("src/pkg/**",),
        protected_paths=("AGENTS.md",),
        context_files=(file_brief,),
        mapped_test_paths=("tests/test_mod.py",),
        unresolved_findings=(),
    )

    with pytest.raises(FrozenInstanceError):
        brief.truncated = True  # type: ignore[misc]

    parsed = json.loads(brief.to_json())
    assert parsed == brief.to_dict()
    assert parsed["task_id"] == "T-1"
    assert parsed["truncated"] is False
    assert parsed["context_files"][0]["symbols"][0]["kind"] == "function"


def test_ast_compiler_extracts_symbols_callers_tests_and_stages_atomically(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "source"
    stage_dir = tmp_path / "stage"
    (source_root / "src" / "demo_pkg").mkdir(parents=True)
    (source_root / "tests" / "unit").mkdir(parents=True)
    stage_dir.mkdir()

    (source_root / "src" / "demo_pkg" / "__init__.py").write_text("", encoding="utf-8")
    (source_root / "src" / "demo_pkg" / "engine.py").write_text(
        """
class WorkerEngine:
    def start(self, count: int = 1) -> bool:
        return count > 0

    async def stop(self) -> None:
        return None


def helper(name: str, *, strict: bool = False) -> str:
    return name
""".lstrip(),
        encoding="utf-8",
    )
    (source_root / "src" / "demo_pkg" / "caller.py").write_text(
        "from demo_pkg.engine import WorkerEngine\n",
        encoding="utf-8",
    )
    (source_root / "tests" / "unit" / "test_engine_flow.py").write_text(
        "from demo_pkg.engine import helper\n",
        encoding="utf-8",
    )
    (source_root / "tests" / "test_other_engine.py").write_text(
        "def test_placeholder():\n    assert True\n",
        encoding="utf-8",
    )
    (source_root / "README.md").write_text("# Demo\n", encoding="utf-8")

    assignment = _sample_assignment(
        [
            "src/demo_pkg/engine.py",
            "README.md",
            "src/demo_pkg/missing.py",
        ],
        round_num=2,
    )
    compiler = AstWorkerContextCompiler()
    staged_path, brief = compiler.compile_and_stage(
        source_root,
        stage_dir,
        assignment,
        write_paths=["src/demo_pkg/**"],
    )

    assert staged_path == stage_dir / "worker_brief.json"
    assert staged_path.is_file()
    assert not list(stage_dir.glob("*.tmp"))

    payload = json.loads(staged_path.read_text(encoding="utf-8"))
    assert payload == brief.to_dict()
    assert brief.truncated is False
    assert brief.review_round == 2
    assert brief.allowed_write_paths == ("src/demo_pkg/**",)
    assert set(brief.protected_paths) == set(PROTECTED_EXACT_PATHS) | set(
        PROTECTED_PREFIXES
    )
    assert len(brief.unresolved_findings) == 1
    assert brief.unresolved_findings[0]["finding_id"] == "F-1"

    engine_brief, readme_brief, missing_brief = brief.context_files
    assert engine_brief.path == "src/demo_pkg/engine.py"
    assert engine_brief.exists is True
    assert [(s.kind, s.name, s.line) for s in engine_brief.symbols] == [
        ("class", "WorkerEngine", 1),
        ("method", "WorkerEngine.start", 2),
        ("method", "WorkerEngine.stop", 5),
        ("function", "helper", 9),
    ]
    assert (
        "def start(self, count: int = ...) -> bool" in engine_brief.symbols[1].signature
    )
    assert "async def stop(self) -> None" in engine_brief.symbols[2].signature
    assert "src/demo_pkg/caller.py" in engine_brief.direct_callers
    assert "tests/unit/test_engine_flow.py" in engine_brief.direct_callers

    assert readme_brief.path == "README.md"
    assert readme_brief.exists is True
    assert readme_brief.symbols == ()

    assert missing_brief.path == "src/demo_pkg/missing.py"
    assert missing_brief.exists is False
    assert missing_brief.symbols == ()

    assert "tests/unit/test_engine_flow.py" in brief.mapped_test_paths
    assert "tests/test_other_engine.py" not in brief.mapped_test_paths


def test_ast_compiler_matches_test_stems_at_boundaries_and_keeps_ast_mapping(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "source"
    stage_dir = tmp_path / "stage"
    (source_root / "src" / "demo_pkg").mkdir(parents=True)
    (source_root / "tests").mkdir()
    stage_dir.mkdir()
    for name in ("models", "wrap"):
        (source_root / "src" / "demo_pkg" / f"{name}.py").write_text(
            "VALUE = 1\n", encoding="utf-8"
        )
    (source_root / "tests" / "test_model.py").write_text(
        "assert True\n", encoding="utf-8"
    )
    (source_root / "tests" / "test_wrapper.py").write_text(
        "assert True\n", encoding="utf-8"
    )
    (source_root / "tests" / "test_models.py").write_text(
        "assert True\n", encoding="utf-8"
    )
    (source_root / "tests" / "test_wrap_unit.py").write_text(
        "assert True\n", encoding="utf-8"
    )
    (source_root / "tests" / "test_models_import.py").write_text(
        "from demo_pkg.models import VALUE\n", encoding="utf-8"
    )

    _, brief = AstWorkerContextCompiler().compile_and_stage(
        source_root,
        stage_dir,
        _sample_assignment(["src/demo_pkg/models.py", "src/demo_pkg/wrap.py"]),
        write_paths=["src/demo_pkg/**"],
    )

    mapped = set(brief.mapped_test_paths)
    assert "tests/test_model.py" not in mapped
    assert "tests/test_wrapper.py" not in mapped
    assert "tests/test_models.py" in mapped
    assert "tests/test_wrap_unit.py" in mapped
    assert "tests/test_models_import.py" in mapped


def test_ast_compiler_enforces_size_bound_and_preserves_contract(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "source"
    stage_dir = tmp_path / "stage"
    (source_root / "src" / "big").mkdir(parents=True)
    (source_root / "tests").mkdir(parents=True)
    stage_dir.mkdir()

    funcs = "\n".join(
        f"def func_{i}(alpha: int = 0, beta: str = 'x') -> int:\n    return {i}\n"
        for i in range(120)
    )
    (source_root / "src" / "big" / "module.py").write_text(funcs, encoding="utf-8")
    (source_root / "tests" / "test_module.py").write_text(
        "from big.module import func_0\n", encoding="utf-8"
    )

    assignment = _sample_assignment(["src/big/module.py"], round_num=2)
    compiler = AstWorkerContextCompiler(max_brief_bytes=1_500)
    staged_path, brief = compiler.compile_and_stage(
        source_root,
        stage_dir,
        assignment,
        write_paths=["src/big/**"],
    )

    raw_bytes = staged_path.read_bytes()
    assert len(raw_bytes) <= 1_500
    assert brief.truncated is True
    assert brief.task_id == "SH-03-1"
    assert brief.acceptance_criteria == tuple(assignment["acceptance_criteria"])  # type: ignore[arg-type]
    assert brief.definition_of_done == tuple(assignment["definition_of_done"])  # type: ignore[arg-type]
    assert brief.allowed_write_paths == ("src/big/**",)
    assert "AGENTS.md" in brief.protected_paths
    assert len(brief.unresolved_findings) == 1
    assert brief.mapped_test_paths == ("tests/test_module.py",)


def test_ast_compiler_rejects_path_traversal_fail_closed(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    stage_dir = tmp_path / "stage"
    source_root.mkdir()
    stage_dir.mkdir()

    compiler = AstWorkerContextCompiler()
    with pytest.raises(RuntimeContractError):
        compiler.compile_and_stage(
            source_root,
            stage_dir,
            _sample_assignment(["../outside.py"]),
            write_paths=["src/**"],
        )


def test_ast_compiler_rejects_symlinks_fail_closed(tmp_path: Path) -> None:
    source_root = tmp_path / "source"
    source_root.mkdir()
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    link_stage = tmp_path / "stage_link"
    try:
        link_stage.symlink_to(outside_dir, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks require elevated privileges on this Windows host")

    compiler = AstWorkerContextCompiler()
    with pytest.raises(RuntimeContractError):
        compiler.compile_and_stage(
            source_root,
            link_stage,
            _sample_assignment([]),
            write_paths=["src/**"],
        )


def test_agent_execution_service_optional_context_compiler_wiring(
    tmp_path: Path,
) -> None:
    stage_dir = tmp_path / "stage"
    source_dir = stage_dir / "source"
    (source_dir / "src" / "pkg").mkdir(parents=True)
    (source_dir / "src" / "pkg" / "mod.py").write_text(
        "def ping() -> str:\n    return 'ok'\n", encoding="utf-8"
    )

    (source_dir / "tests").mkdir()
    (source_dir / "tests/test_mod.py").touch()

    events: list[str] = []
    captured_prompts: list[str] = []

    class FakeEngine:
        def require_leadership(self) -> None:
            pass

        def validate_image(self, approved_image_id: str | None) -> None:
            pass

        def bind_engine(self, dispatch_id: str):
            return nullcontext()

        def assert_engine(self, dispatch_id: str) -> None:
            pass

        def run_stage(
            self, claim: DispatchClaim, stage: Path, mode: str, prompt: str = ""
        ) -> bytes:
            events.append(f"stage:{mode}")
            return b"ok"

        def run_code(
            self,
            claim: DispatchClaim,
            source: Path,
            plan: RuntimePlan,
            request,
            prompt: str,
            approved_image_id: str | None,
        ) -> tuple[bytes, str | None]:
            events.append("code")
            captured_prompts.append(prompt)
            return b"ok", approved_image_id

        def stop(self, dispatch_id: str) -> None:
            pass

        def release_engine(self, dispatch_id: str) -> None:
            pass

    class FakeWorkspace:
        def prepare_stage(
            self, claim: DispatchClaim, context: dict
        ) -> tuple[Path, WorkerEnvelope]:
            envelope: WorkerEnvelope = {
                "context": context,
                "input_sha": claim.input_sha,
                "deadline": claim.deadline,
                "write_paths": ["src/pkg/**"],
                "handoff_path": ".runtime/handoff.json",
                "app_id": claim.identity.app_id,
                "installation_id": claim.identity.installation_id,
                "app_slug": claim.identity.app_slug,
                "bot_id": claim.identity.bot_id,
            }
            return stage_dir, envelope

        def source(self, stage: Path) -> Path:
            return source_dir

        def source_digest(self, source: Path) -> str:
            return "d" * 64 if "code" in events else "b" * 64

        def check_source_digest(self, source: Path, expected: str) -> None:
            pass

        def validated_result(
            self, stage: Path, claim: DispatchClaim, context: dict
        ) -> PublishedResult:
            return PublishedResult(
                HEAD_SHA, "https://github.com/builacviet/agent-workflow/pull/99"
            )

    class FakeRegistry:
        def plan(self, request) -> RuntimePlan:
            return RuntimePlan(command=("codex",), env=())

        def approved_image_id(self, request) -> str | None:
            return "sha256:" + "c" * 64

        def result(
            self, request, output: bytes, *, observed_image_id: str | None = None
        ):
            return WorkerResult(
                request=request,
                declared_runtime_version="1.0.0",
                observed_image_id=observed_image_id,
                telemetry="VERIFIED",
            )

    class FakeDispatch:
        def record_runtime_evidence(self, *args, **kwargs) -> None:
            pass

    class FakeHandoff:
        def execute(self, request) -> None:
            pass

    identity = DispatchIdentity(1, 2, "bot-app", 3)
    claim = DispatchClaim(
        dispatch_id="f" * 32,
        task_id="SH-03-1",
        round_number=1,
        input_sha="e" * 40,
        deadline=9999999999.0,
        identity=identity,
    )
    task = ReviewTask(
        task_id="SH-03-1",
        repository="builacviet/agent-workflow",
        branch="codex/sh-03-1-context-compiler",
        base_sha=BASE_SHA,
        current_head_sha=None,
        requested_effort="medium",
        require_verified_effort=0,
        max_review_rounds=2,
        completed_review_rounds=0,
        status=WorkflowStatus.READY,
        created_at=1000.0,
        updated_at=1000.0,
        context_paths=("src/pkg/mod.py",),
        spec_json="{}",
    )
    details = CoderAssignmentOutput(
        context=GetReviewContextOutput(
            task=task,
            review_round=1,
            rounds_remaining=2,
            previous_reviews=(),
            previous_reviewed_sha=None,
            previous_verdict=None,
            events=(),
        ),
        unresolved_findings=(),
    )
    assignment_input = {
        "task_id": "SH-03-1",
        "status": WorkflowStatus.READY,
        "completed_review_rounds": 0,
        "base_sha": BASE_SHA,
        "current_head_sha": None,
        "details": details,
    }

    def make_service(compiler):
        return AgentExecutionService(
            adapter_factory=lambda guard: RuntimeAdapters(
                FakeEngine(), FakeWorkspace()
            ),
            runtime_spec=lambda: RuntimeSpec(
                runtime="codex", provider="openai", model="gpt-5.4"
            ),
            registry=FakeRegistry(),
            assignment_payload=lambda _: _sample_assignment(
                ["src/pkg/mod.py", "tests/test_mod.py"]
            ),
            dispatch=FakeDispatch(),
            handoff_provider=lambda: nullcontext(FakeHandoff()),
            require_ci_tracking=False,
            context_compiler=compiler,
        )

    # 1. Default None keeps prompt without compiled AST context and writes no worker_brief.json.
    events.clear()
    make_service(None).execute(claim, assignment_input, lambda: None)
    assert not (stage_dir / "worker_brief.json").exists()
    none_header, none_payload = captured_prompts[-1].split("\n", 1)
    assert "isolated worker container without .git" in none_header
    assert "allowed_write_paths" in none_header
    assert "Pre-compiled AST context" not in none_header
    assert none_payload.startswith("{")

    # 2. Provided compiler runs after prepare and before code, embedding AST fields directly.
    events.clear()

    class RecordingCompiler:
        def __init__(self) -> None:
            self._inner = AstWorkerContextCompiler()

        def compile_and_stage(self, src, stg, ctx, wp):
            events.append("compile_brief")
            return self._inner.compile_and_stage(src, stg, ctx, wp)

    make_service(RecordingCompiler()).execute(claim, assignment_input, lambda: None)
    assert events[:3] == ["stage:prepare", "compile_brief", "code"]
    assert (stage_dir / "worker_brief.json").is_file()
    header, json_payload = captured_prompts[-1].split("\n", 1)
    assert "worker_brief.json" not in header
    assert "Pre-compiled AST context: " in header
    assert "\n" not in header
    compiled_context = json.loads(header.split("Pre-compiled AST context: ", 1)[1])
    assert set(compiled_context) == {"context_files", "mapped_test_paths", "truncated"}
    assert compiled_context["mapped_test_paths"] == ["tests/test_mod.py"]
    assert compiled_context["truncated"] is False
    assert len(compiled_context["context_files"]) >= 1
    assert compiled_context["context_files"][0]["path"] == "src/pkg/mod.py"
    assert compiled_context["context_files"][0]["symbols"][0]["name"] == "ping"
    assert json.loads(json_payload)["task_id"] == "SH-03-1"

    # 2b. Minimal fake envelope without write_paths falls back safely without KeyError.
    events.clear()

    class MinimalEnvelopeWorkspace(FakeWorkspace):
        def prepare_stage(self, claim: DispatchClaim, context: dict):
            return stage_dir, {"handoff_path": ".runtime/handoff.json"}  # type: ignore[return-value]

    minimal_service = AgentExecutionService(
        adapter_factory=lambda guard: RuntimeAdapters(
            FakeEngine(), MinimalEnvelopeWorkspace()
        ),
        runtime_spec=lambda: RuntimeSpec(
            runtime="codex", provider="openai", model="gpt-5.4"
        ),
        registry=FakeRegistry(),
        assignment_payload=lambda _: _sample_assignment(
            ["src/pkg/mod.py", "tests/test_mod.py"]
        ),
        dispatch=FakeDispatch(),
        handoff_provider=lambda: nullcontext(FakeHandoff()),
        require_ci_tracking=False,
        context_compiler=RecordingCompiler(),
    )
    minimal_service.execute(claim, assignment_input, lambda: None)

    # 2c. Synthetic non-existent Path stage/source skips context compilation safely.
    class SyntheticPathWorkspace(FakeWorkspace):
        def prepare_stage(self, claim: DispatchClaim, context: dict):
            return tmp_path / "nonexistent-stage", {
                "handoff_path": ".runtime/handoff.json"
            }  # type: ignore[return-value]

        def source(self, stage: Path) -> Path:
            return stage / "source"

    synthetic_service = AgentExecutionService(
        adapter_factory=lambda guard: RuntimeAdapters(
            FakeEngine(), SyntheticPathWorkspace()
        ),
        runtime_spec=lambda: RuntimeSpec(
            runtime="codex", provider="openai", model="gpt-5.4"
        ),
        registry=FakeRegistry(),
        assignment_payload=lambda _: _sample_assignment(
            ["src/pkg/mod.py", "tests/test_mod.py"]
        ),
        dispatch=FakeDispatch(),
        handoff_provider=lambda: nullcontext(FakeHandoff()),
        require_ci_tracking=False,
        context_compiler=RecordingCompiler(),
    )
    events.clear()
    synthetic_service.execute(claim, assignment_input, lambda: None)
    assert "compile_brief" not in events
    assert events[:2] == ["stage:prepare", "code"]

    # 3. Invalid compiler object fails fast with TypeError.
    with pytest.raises(TypeError):
        make_service(object())
