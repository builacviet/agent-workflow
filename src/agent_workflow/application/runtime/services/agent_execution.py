"""Layer: Application
Responsibility: Coordinate claim-scoped agent execution, evidence and terminal cleanup.
Dependencies: Runtime operation ports, typed assignments, handoff and dispatch budget.
"""

import ast
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from agent_workflow.application.ci.use_cases.request_ci_repair import (
    MAX_CI_REPAIR_ROUNDS,
)
from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    RuntimeContractError,
)
from agent_workflow.application.review.dtos import ReviewTask
from agent_workflow.application.review.use_cases.get_review_context import (
    GetReviewContextOutput,
)
from agent_workflow.application.runtime.context_brief import IWorkerContextCompiler
from agent_workflow.application.runtime.corrective_comment import (
    CorrectiveCommentKind,
    CorrectiveCommentRequest,
    ICorrectivePrCommenter,
)
from agent_workflow.application.runtime.dtos import (
    RuntimePlan,
    RuntimeRequest,
    RuntimeSpec,
)
from agent_workflow.application.runtime.isolated_test import (
    is_valid_test_target,
    is_valid_test_target_relpath,
)
from agent_workflow.application.runtime.phase_telemetry import (
    PhaseTelemetryPayload,
    classify_phase_outcome,
    emit_phase_completed,
    emit_phase_started,
    emit_phase_substeps,
    measure_workspace_diff,
    parse_stage_timings,
    parse_telemetry_from_stderr,
    snapshot_workspace_files,
)
from agent_workflow.application.runtime.ports import (
    ICiTracking,
    IDispatchEvidence,
    IRuntimeEngine,
    IRuntimeRegistry,
    IRuntimeWorkspace,
    RuntimeAdapterFactory,
    RuntimeAdapters,
)
from agent_workflow.application.runtime.prompts import (
    CODE_PROMPT_HEADER,
    load_and_format_instructions,
)
from agent_workflow.application.runtime.services.test_retry import (
    MAX_LOCAL_TEST_RETRIES,
    build_test_retry_prompt,
    extract_failed_test_node_ids,
    extract_failed_test_nodes,
    extract_failed_test_paths,
    is_repeated_failing_node_set,
    is_retryable_test_failure,
    sanitize_test_failure_summary,
    test_failure_fingerprint,
)
from agent_workflow.application.runtime.services.transient_retry import (
    is_transient_infra_error,
    run_with_transient_retry,
)
from agent_workflow.application.task.use_cases.get_coder_assignment import (
    CoderAssignmentOutput,
    DispatchAssignment,
)
from agent_workflow.application.task.use_cases.register_task_handoff import (
    HandoffUseCaseProvider,
)
from agent_workflow.budget import check_deadline
from agent_workflow.contracts.error_codes import WorkflowErrorCode
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.handoff import HandoffRequest
from agent_workflow.observability.redaction import sanitize_log_text

logger = logging.getLogger(__name__)
_CURRENT_ASSIGNMENT_DETAILS: ContextVar[CoderAssignmentOutput | None] = ContextVar(
    "_CURRENT_ASSIGNMENT_DETAILS", default=None
)

_TEST_PASS_RECEIPT = ".host-test-pass.json"


def _write_test_pass_receipt(
    stage: Path,
    *,
    task_id: str,
    input_sha: str,
    tested_digest: str,
    test_summary: str,
) -> None:
    """Persist host-observed test success beside the preserved dispatch source."""
    if not isinstance(stage, Path) or not stage.is_dir():
        return
    receipt = stage / _TEST_PASS_RECEIPT
    if receipt.is_symlink():
        raise RuntimeContractError("dispatch test-pass receipt must not be a symlink")
    temporary = stage / f"{_TEST_PASS_RECEIPT}.tmp"
    payload = json.dumps(
        {
            "task_id": task_id,
            "input_sha": input_sha,
            "tested_digest": tested_digest,
            "test_summary": test_summary,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, receipt)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _find_pre_push_retry_stage(
    stage: Path,
    *,
    task_id: str,
    input_sha: str,
    workspace: IRuntimeWorkspace,
) -> tuple[Path, str]:
    """Find the unique prior dispatch with host test evidence and intact source."""
    candidates: list[tuple[Path, str]] = []
    root = stage.parent
    try:
        entries = tuple(root.iterdir())
    except OSError:
        entries = ()
    for candidate in entries:
        if (
            candidate == stage
            or not re.fullmatch(r"[0-9a-f]{32}", candidate.name)
            or candidate.is_symlink()
            or not candidate.is_dir()
        ):
            continue
        receipt = candidate / _TEST_PASS_RECEIPT
        if receipt.is_symlink() or not receipt.is_file():
            continue
        try:
            evidence = json.loads(receipt.read_text(encoding="utf-8"))
            source = workspace.source(candidate)
            digest = workspace.source_digest(source)
        except (OSError, ValueError, RuntimeContractError):
            continue
        if (
            isinstance(evidence, dict)
            and evidence.get("task_id") == task_id
            and evidence.get("input_sha") == input_sha
            and isinstance(evidence.get("tested_digest"), str)
            and evidence["tested_digest"] == digest
            and isinstance(evidence.get("test_summary"), str)
            and evidence["test_summary"].strip()
        ):
            candidates.append((candidate, evidence["test_summary"]))
    if len(candidates) != 1:
        raise RuntimeContractError(
            "pre-push publish retry unavailable: preserved source with verified "
            "test-pass evidence is missing or ambiguous; reopen the task to rerun code and tests"
        )
    return candidates[0]


_is_valid_test_target_relpath = is_valid_test_target_relpath


# Tests excluded from the credential-free, network-disabled local `--test` container
# (covered by hosted `pull_request` CI on ext4 / with Docker / live Postgres):
# - `tests/e2e/`: requires Docker/host fixtures unavailable inside `--network=none` container
# - `*_live.py`: requires live Postgres unavailable inside `--network=none` container
# - `test_universal_sandbox.py`, `*sandbox_state_paths*`: `/tmp` is `tmpfs` inside container
_EXCLUDED_CONTAINER_TEST_PREFIXES: tuple[str, ...] = ("tests/e2e/",)
_EXCLUDED_CONTAINER_TEST_NAMES: frozenset[str] = frozenset(
    {"test_universal_sandbox.py"}
)
_EXCLUDED_CONTAINER_TEST_SUBSTRINGS: tuple[str, ...] = (
    "sandbox_state_paths",
    "_e2e.py",
    "_live.py",
)


def _is_excluded_container_test(path: str) -> bool:
    file_path = path.split("::", 1)[0]
    name = file_path.rsplit("/", 1)[-1]
    return (
        file_path.startswith(_EXCLUDED_CONTAINER_TEST_PREFIXES)
        or name in _EXCLUDED_CONTAINER_TEST_NAMES
        or any(sub in file_path for sub in _EXCLUDED_CONTAINER_TEST_SUBSTRINGS)
    )


def _is_safe_regular_file(source_dir: Path, source_root: Path, rel_path: str) -> bool:
    parts = rel_path.split("/")
    current = source_dir
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink() or not current.is_dir():
            return False
        if not current.resolve().is_relative_to(source_root):
            return False
    candidate = current / parts[-1]
    return (
        candidate.is_file()
        and not candidate.is_symlink()
        and candidate.resolve().is_relative_to(source_root)
    )


_FALLBACK_TEST_TARGET = "tests/policy/test_architecture_boundary.py"
_MAX_SCOPED_TEST_TARGETS = 50
_MAX_TEST_SCAN_FILES = 5000
_MAX_TEST_SCAN_BYTES = 512 * 1024


def _normalize_candidate_relpath(raw_path: object) -> str | None:
    if not isinstance(raw_path, str):
        return None
    path = raw_path.rstrip("/")
    if not path or path.startswith("-"):
        return None
    if any(c in path for c in "\\:*?[") or any(
        ord(c) < 32 or 127 <= ord(c) <= 159 for c in path
    ):
        return None
    parts = path.split("/")
    if parts[0] != "tests" or any(part in {"", ".", ".."} for part in parts):
        return None
    return path


def _add_if_valid_test_target(
    targets: set[str],
    source_dir: Path | None,
    source_root: Path | None,
    path: str,
) -> None:
    if not _is_valid_test_target_relpath(path):
        return
    if source_dir is not None and source_root is not None:
        if not _is_safe_regular_file(source_dir, source_root, path):
            return
    if not _is_excluded_container_test(path):
        targets.add(path)


def _iter_safe_tests_under_dir(
    source_dir: Path,
    source_root: Path,
    rel_parts: Sequence[str],
) -> Iterator[str]:
    candidate_dir = source_dir.joinpath(*rel_parts)
    if (
        not candidate_dir.is_dir()
        or candidate_dir.is_symlink()
        or not candidate_dir.resolve().is_relative_to(source_root)
    ):
        return
    scanned = 0
    for file_path in candidate_dir.rglob("*.py"):
        if scanned >= _MAX_TEST_SCAN_FILES:
            break
        if file_path.is_symlink() or not file_path.is_file():
            continue
        scanned += 1
        resolved = file_path.resolve()
        if not resolved.is_relative_to(source_root):
            continue
        rel = resolved.relative_to(source_root).as_posix()
        if (
            _is_valid_test_target_relpath(rel)
            and not _is_excluded_container_test(rel)
            and _is_safe_regular_file(source_dir, source_root, rel)
        ):
            yield rel


def _extract_imported_modules(file_path: Path) -> set[str]:
    try:
        if file_path.stat().st_size > _MAX_TEST_SCAN_BYTES:
            return set()
        source_text = file_path.read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source_text)
    except (OSError, SyntaxError):
        return set()
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            imported.add(node.module)
            for alias in node.names:
                if alias.name != "*":
                    imported.add(f"{node.module}.{alias.name}")
    return imported


def _matches_stem_boundary(filename_lower: str, stem: str) -> bool:
    return filename_lower == f"test_{stem}.py" or (
        filename_lower.startswith(f"test_{stem}_") and filename_lower.endswith(".py")
    )


def _map_changed_sources_to_tests(
    source_dir: Path,
    source_root: Path,
    changed_paths: Sequence[str],
) -> set[str]:
    stems: set[str] = set()
    target_modules: set[str] = set()
    for raw_path in changed_paths:
        if not isinstance(raw_path, str) or not raw_path.endswith(".py"):
            continue
        pure = PurePosixPath(raw_path)
        if pure.parts and pure.parts[0] == "tests":
            continue
        if pure.stem != "__init__" and len(pure.stem) >= 3:
            stems.add(pure.stem.casefold())
        if raw_path.startswith("src/"):
            mod = raw_path[4:-3].replace("/", ".")
            if mod.endswith(".__init__"):
                mod = mod[:-9]
            if mod:
                target_modules.add(mod)

    if not stems and not target_modules:
        return set()

    mapped: set[str] = set()
    for test_rel in _iter_safe_tests_under_dir(source_dir, source_root, ("tests",)):
        if target_modules:
            imported = _extract_imported_modules(source_dir / test_rel)
            if any(
                mod == target_mod or mod.startswith(target_mod + ".")
                for mod in imported
                for target_mod in target_modules
            ):
                mapped.add(test_rel)
                continue
        filename_lower = PurePosixPath(test_rel).name.casefold()
        if stems and any(
            _matches_stem_boundary(filename_lower, stem) for stem in stems
        ):
            mapped.add(test_rel)
    return mapped


def _is_handoff_only_path(raw_path: str, task_id: str) -> bool:
    normalized = raw_path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized == f".handoff/{task_id}.md":
        return True
    return normalized.startswith(".handoff/") and normalized.endswith(".md")


def _handoff_excerpt(source: object, task_id: str) -> str:
    if not isinstance(source, Path) or not source.is_dir():
        return ""
    path = source / ".handoff" / f"{task_id}.md"
    try:
        if path.is_symlink() or not path.resolve().is_relative_to(source.resolve()):
            return ""
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    cleaned = sanitize_log_text(" ".join(raw.split()), max_length=200)
    return cleaned[:200]


def _handoff_only_diagnosis(current_head_sha: str | None) -> str:
    return (
        "no_code_changes_in_corrective_round"
        if current_head_sha is not None
        else "handoff_only_output"
    )


def _compute_changed_paths(
    initial_snapshot: dict[str, bytes] | None,
    source: object,
) -> tuple[str, ...]:
    if initial_snapshot is None:
        return ()
    current_snapshot = snapshot_workspace_files(source)
    if current_snapshot is None:
        return ()
    return tuple(
        sorted(
            rel_path
            for rel_path, content in current_snapshot.items()
            if initial_snapshot.get(rel_path) != content
        )
    )


def _filter_fast_retry_targets(
    raw_targets: Sequence[str],
    source_dir: Path | None,
    source_root: Path | None,
) -> tuple[str, ...]:
    targets: set[str] = set()
    for raw in raw_targets:
        if not is_valid_test_target(raw):
            continue
        file_path = raw.split("::", 1)[0]
        if source_dir is not None and source_root is not None:
            if not _is_safe_regular_file(source_dir, source_root, file_path):
                continue
        if not _is_excluded_container_test(raw):
            targets.add(raw)
    return tuple(sorted(targets)[:_MAX_SCOPED_TEST_TARGETS])


def _merge_scoped_test_targets(
    existing: Sequence[str],
    refreshed: Sequence[str],
) -> tuple[str, ...]:
    merged: set[str] = set(existing)
    merged.update(refreshed)
    return tuple(sorted(merged)[:_MAX_SCOPED_TEST_TARGETS])


def _select_scoped_test_targets(
    source: object,
    write_paths: Sequence[str],
    context_paths: Sequence[str],
    mapped_test_paths: Sequence[str],
    *,
    changed_paths: Sequence[str] = (),
    failed_test_paths: Sequence[str] = (),
) -> tuple[str, ...]:
    targets: set[str] = set()
    source_dir = source if isinstance(source, Path) and source.is_dir() else None
    source_root = source_dir.resolve() if source_dir is not None else None

    if failed_test_paths:
        for raw_path in (*failed_test_paths, *changed_paths):
            path = _normalize_candidate_relpath(raw_path)
            if path is not None:
                _add_if_valid_test_target(targets, source_dir, source_root, path)
        if targets:
            return tuple(sorted(targets)[:_MAX_SCOPED_TEST_TARGETS])

    if changed_paths:
        for raw_path in (*changed_paths, *mapped_test_paths):
            path = _normalize_candidate_relpath(raw_path)
            if path is not None:
                _add_if_valid_test_target(targets, source_dir, source_root, path)
        if source_dir is not None and source_root is not None:
            targets.update(
                _map_changed_sources_to_tests(source_dir, source_root, changed_paths)
            )
        if not targets:
            for raw_path in (*write_paths, *context_paths):
                path = _normalize_candidate_relpath(raw_path)
                if path is not None and _is_valid_test_target_relpath(path):
                    _add_if_valid_test_target(targets, source_dir, source_root, path)
    else:
        for raw_path in (*write_paths, *context_paths, *mapped_test_paths):
            path = _normalize_candidate_relpath(raw_path)
            if path is None:
                continue
            if _is_valid_test_target_relpath(path):
                _add_if_valid_test_target(targets, source_dir, source_root, path)
                continue
            if source_dir is not None and source_root is not None:
                targets.update(
                    _iter_safe_tests_under_dir(source_dir, source_root, path.split("/"))
                )

    if not targets:
        if source_dir is None or (
            source_root is not None
            and _is_safe_regular_file(source_dir, source_root, _FALLBACK_TEST_TARGET)
        ):
            targets.add(_FALLBACK_TEST_TARGET)

    return tuple(sorted(targets)[:_MAX_SCOPED_TEST_TARGETS])


@dataclass(frozen=True)
class AgentExecutionResult:
    dispatch_id: str
    head_sha: str
    engine: IRuntimeEngine


def _resolve_duration_ms(exc: BaseException, started: float) -> float:
    raw = getattr(exc, "container_duration_ms", None)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return round(float(raw), 1)
    return round((time.monotonic() - started) * 1000, 1)


@contextmanager
def _phase(engine: IRuntimeEngine, dispatch_id: str) -> Iterator[None]:
    engine.require_leadership()
    try:
        yield
    finally:
        # An admitted phase may have launched even when it raises.
        engine.stop(dispatch_id)


@contextmanager
def _track_phase_telemetry(
    *,
    claim: DispatchClaim,
    phase: str,
    round_num: int,
    request: RuntimeRequest,
    prompt_chars: int | None = None,
    bundle_chars: int | None = None,
    diff_chars: int | None = None,
    files_changed_count: int | None = None,
) -> Iterator[dict[str, int | None]]:
    metrics: dict[str, int | None] = {
        "diff_chars": diff_chars,
        "files_changed_count": files_changed_count,
    }
    emit_phase_started(
        logger,
        PhaseTelemetryPayload(
            task_id=claim.task_id,
            dispatch_id=claim.dispatch_id,
            phase=phase,
            round=round_num,
            runtime=request.spec.runtime,
            model=request.spec.model,
            effort=request.spec.effort,
            prompt_chars=prompt_chars,
            bundle_chars=bundle_chars,
            diff_chars=diff_chars,
            files_changed_count=files_changed_count,
        ),
    )
    started = time.monotonic()
    exc_seen: BaseException | None = None
    try:
        yield metrics
    except BaseException as exc:
        exc_seen = exc
        raise
    finally:
        duration_ms = round((time.monotonic() - started) * 1000, 1)
        emit_phase_completed(
            logger,
            PhaseTelemetryPayload(
                task_id=claim.task_id,
                dispatch_id=claim.dispatch_id,
                phase=phase,
                round=round_num,
                runtime=request.spec.runtime,
                model=request.spec.model,
                effort=request.spec.effort,
                duration_ms=duration_ms,
                outcome=classify_phase_outcome(exc_seen),
                prompt_chars=prompt_chars,
                bundle_chars=bundle_chars,
                diff_chars=metrics["diff_chars"],
                files_changed_count=metrics["files_changed_count"],
                input_tokens=metrics.get("input_tokens"),
                output_tokens=metrics.get("output_tokens"),
                cached_tokens=metrics.get("cached_tokens"),
                total_tokens=metrics.get("total_tokens"),
                turns_count=metrics.get("turns_count"),
                tool_calls_count=metrics.get("tool_calls_count"),
                tool_error_count=metrics.get("tool_error_count"),
            ),
        )


def _emit_stage_substep_telemetry(
    *,
    claim: DispatchClaim,
    round_num: int,
    raw_output: object,
) -> None:
    timings = parse_stage_timings(raw_output)
    if timings is None:
        return
    emit_phase_substeps(
        logger,
        task_id=claim.task_id,
        dispatch_id=claim.dispatch_id,
        round_num=round_num,
        timings=timings,
    )


class AgentExecutionService:
    def __init__(
        self,
        *,
        adapter_factory: RuntimeAdapterFactory,
        runtime_spec: Callable[[], RuntimeSpec],
        registry: IRuntimeRegistry,
        assignment_payload: Callable[[CoderAssignmentOutput], dict],
        dispatch: IDispatchEvidence,
        handoff_provider: HandoffUseCaseProvider,
        require_ci_tracking: bool,
        ci: ICiTracking | None = None,
        task_runtime_spec: Callable[[CoderAssignmentOutput], RuntimeSpec] | None = None,
        context_compiler: IWorkerContextCompiler | None = None,
        dev_instruction_paths: tuple[str, str] | None = None,
        repo_root: Path | None = None,
        corrective_commenter: ICorrectivePrCommenter | None = None,
        max_test_retries: int = MAX_LOCAL_TEST_RETRIES,
    ) -> None:
        if type(require_ci_tracking) is not bool:
            raise InvalidApplicationRequestError("explicit boolean CI policy required")
        if type(max_test_retries) is not int or max_test_retries < 0:
            raise InvalidApplicationRequestError(
                "max_test_retries must be a non-negative integer"
            )
        if dev_instruction_paths is not None and (
            not isinstance(dev_instruction_paths, tuple)
            or len(dev_instruction_paths) != 2
            or not all(isinstance(p, str) and p.strip() for p in dev_instruction_paths)
        ):
            raise InvalidApplicationRequestError(
                "dev_instruction_paths must be a 2-tuple of non-blank paths"
            )
        if (
            not callable(adapter_factory)
            or not callable(runtime_spec)
            or (task_runtime_spec is not None and not callable(task_runtime_spec))
            or not callable(getattr(registry, "plan", None))
            or not callable(getattr(registry, "approved_image_id", None))
            or not callable(getattr(registry, "result", None))
            or not callable(assignment_payload)
            or not callable(getattr(dispatch, "record_runtime_evidence", None))
            or not callable(handoff_provider)
            or (ci is not None and not callable(getattr(ci, "execute", None)))
            or (
                context_compiler is not None
                and not callable(getattr(context_compiler, "compile_and_stage", None))
            )
            or (
                corrective_commenter is not None
                and not callable(getattr(corrective_commenter, "post_comment", None))
            )
        ):
            raise TypeError(
                "Worker requires injected runtime, workflow and evidence operations"
            )
        self._adapter_factory = adapter_factory
        self._runtime_spec = runtime_spec
        self._task_runtime_spec = task_runtime_spec
        self._registry = registry
        self._assignment_payload = assignment_payload
        self._dispatch = dispatch
        self._handoff_provider = handoff_provider
        self._require_ci_tracking = require_ci_tracking
        self._ci = ci
        self._context_compiler = context_compiler
        self._dev_instruction_paths = dev_instruction_paths
        self._repo_root = repo_root
        self._corrective_commenter = corrective_commenter
        self._max_test_retries = max_test_retries

    def execute(
        self,
        claim: DispatchClaim,
        assignment: DispatchAssignment,
        guard: Callable[[], None],
    ) -> AgentExecutionResult:
        if not (
            isinstance(claim, DispatchClaim)
            and type(claim.identity) is DispatchIdentity
            and isinstance(assignment, dict)
            and isinstance(claim.task_id, str)
            and claim.task_id.strip()
            and claim.task_id == claim.task_id.strip()
            and claim.task_id == assignment.get("task_id")
            and isinstance(details := assignment.get("details"), CoderAssignmentOutput)
            and isinstance(details.context, GetReviewContextOutput)
            and isinstance(task := details.context.task, ReviewTask)
            and claim.task_id == task.task_id
            and "status" in assignment
            and assignment["status"] == task.status
            and "completed_review_rounds" in assignment
            and assignment["completed_review_rounds"] == task.completed_review_rounds
            and "base_sha" in assignment
            and assignment["base_sha"] == task.base_sha
            and "current_head_sha" in assignment
            and assignment["current_head_sha"] == task.current_head_sha
            and callable(guard)
        ):
            raise InvalidApplicationRequestError("invalid agent execution input")
        if self._require_ci_tracking and self._ci is None:
            raise RuntimeContractError("CI tracking required but not configured")
        guard()
        check_deadline()
        spec = (
            self._task_runtime_spec(details)
            if self._task_runtime_spec is not None
            else self._runtime_spec()
        )
        request = RuntimeRequest(
            spec=spec,
            role="dev",
            phase="code",
            dispatch_id=claim.dispatch_id,
            input_sha=claim.input_sha,
            required_capabilities=frozenset({"workspace-write"}),
        )
        adapters = self._adapter_factory(guard)
        engine = adapters.engine
        engine.require_leadership()
        context = self._assignment_payload(details)
        plan = self._registry.plan(request)
        if not isinstance(plan, RuntimePlan):
            raise InvalidApplicationRequestError("invalid agent execution input")
        approved_image_id = self._registry.approved_image_id(request)
        engine.validate_image(approved_image_id)
        token = _CURRENT_ASSIGNMENT_DETAILS.set(details)
        try:
            with engine.bind_engine(claim.dispatch_id):
                head_sha = self._execute_phases(
                    adapters,
                    claim,
                    context,
                    request,
                    plan,
                    approved_image_id,
                )
        finally:
            _CURRENT_ASSIGNMENT_DETAILS.reset(token)
        return AgentExecutionResult(claim.dispatch_id, head_sha, engine)

    def _execute_phases(
        self,
        adapters: RuntimeAdapters,
        claim: DispatchClaim,
        context: dict,
        request: RuntimeRequest,
        plan: RuntimePlan,
        approved_image_id: str | None,
    ) -> str:
        phase_name = "prepare"
        try:
            engine, workspace = adapters.engine, adapters.workspace
            dispatch_id = claim.dispatch_id
            details = _CURRENT_ASSIGNMENT_DETAILS.get()
            review_round = details.context.review_round if details is not None else 1
            engine.require_leadership()
            stage, envelope = workspace.prepare_stage(claim, context)
            if (
                claim.resume_mode == "retry_publish"
                and context.get("current_head_sha") is None
            ):
                stage, test_summary = _find_pre_push_retry_stage(
                    stage,
                    task_id=claim.task_id,
                    input_sha=claim.input_sha,
                    workspace=workspace,
                )
                envelope["test_summary"] = test_summary
            prepare_input = json.dumps(envelope)
            if claim.resume_mode == "retry_publish":
                phase_name = "publish"
                with _track_phase_telemetry(
                    claim=claim,
                    phase="publish",
                    round_num=review_round,
                    request=request,
                ):
                    with _phase(engine, dispatch_id):
                        engine.run_stage(claim, stage, "publish", prepare_input)
                result = workspace.validated_result(stage, claim, context)
                # This evidence operation requires a prior published HEAD; the
                # pre-push path instead relies on its host test-pass receipt.
                if context.get("current_head_sha") is not None:
                    self._dispatch.record_publish_retry_evidence(
                        dispatch_id,
                        claim.task_id,
                        claim.input_sha,
                        result.head_sha,
                    )
                return result.head_sha
            with _track_phase_telemetry(
                claim=claim,
                phase="prepare",
                round_num=review_round,
                request=request,
            ):

                def _run_prepare_attempt():
                    with _phase(engine, dispatch_id):
                        return engine.run_stage(claim, stage, "prepare", prepare_input)

                try:
                    prepare_output = run_with_transient_retry(
                        _run_prepare_attempt,
                        phase="prepare",
                        delays_s=(5, 15),
                        require_leadership=engine.require_leadership,
                        check_budget=check_deadline,
                    )
                except BaseException as exc:
                    _emit_stage_substep_telemetry(
                        claim=claim,
                        round_num=review_round,
                        raw_output=getattr(exc, "container_raw_tail", None),
                    )
                    raise
                _emit_stage_substep_telemetry(
                    claim=claim,
                    round_num=review_round,
                    raw_output=prepare_output,
                )
            source = workspace.source(stage)
            brief_note = ""
            write_paths = (
                envelope.get("write_paths") or context.get("allowed_write_paths") or ()
            )
            mapped_test_paths: Sequence[str] = ()
            if (
                self._context_compiler is not None
                and isinstance(source, Path)
                and isinstance(stage, Path)
                and source.is_dir()
                and stage.is_dir()
            ):
                _brief_path, brief = self._context_compiler.compile_and_stage(
                    source, stage, context, write_paths
                )
                mapped_test_paths = brief.mapped_test_paths
                compiled_context = {
                    "context_files": [
                        item.to_dict() if hasattr(item, "to_dict") else item
                        for item in brief.context_files
                    ],
                    "mapped_test_paths": list(brief.mapped_test_paths),
                    "truncated": brief.truncated,
                }
                brief_note = " Pre-compiled AST context: " + json.dumps(
                    compiled_context, ensure_ascii=False, sort_keys=True
                )
            instructions_block = ""
            if self._dev_instruction_paths is not None:
                instruction_root = (
                    source if isinstance(source, Path) else self._repo_root
                )
                if instruction_root is None:
                    raise InvalidApplicationRequestError(
                        "instruction root directory is required when dev_instruction_paths is configured"
                    )
                instructions_block = load_and_format_instructions(
                    instruction_root,
                    role_path=self._dev_instruction_paths[0],
                    phase_path=self._dev_instruction_paths[1],
                )
            prompt_prefix = (
                f"{CODE_PROMPT_HEADER}\n\n{instructions_block}"
                if instructions_block
                else CODE_PROMPT_HEADER
            )
            retry_base_prompt = prompt_prefix + "\n" + json.dumps(context)
            prompt = prompt_prefix + brief_note + "\n" + json.dumps(context)
            retry_round = 0
            max_retries = self._max_test_retries
            current_prompt = prompt
            previous_fingerprint: str | None = None
            previous_failed_nodes: frozenset[str] = frozenset()

            last_diff_chars: int | None = None
            last_files_changed_count: int | None = None
            bundle_chars = len(brief_note) if brief_note else 0
            initial_snapshot: dict[str, bytes] | None = None
            fast_retry_targets: tuple[str, ...] = ()
            full_scoped_targets: tuple[str, ...] = ()

            while True:
                phase_name = "code"
                engine.require_leadership()
                engine.assert_engine(dispatch_id)
                engine.require_leadership()
                with _track_phase_telemetry(
                    claim=claim,
                    phase="code",
                    round_num=review_round,
                    request=request,
                    prompt_chars=len(current_prompt),
                    bundle_chars=bundle_chars,
                ) as code_metrics:
                    before_digest = workspace.source_digest(source)
                    before_snapshot = snapshot_workspace_files(source)
                    if initial_snapshot is None:
                        initial_snapshot = before_snapshot

                    def run_code_attempt():
                        with _phase(engine, dispatch_id):
                            output, observed_image_id = engine.run_code(
                                claim,
                                source,
                                plan,
                                request,
                                current_prompt,
                                approved_image_id,
                            )
                        runtime_result = self._registry.result(
                            request, output, observed_image_id=observed_image_id
                        )
                        return output, observed_image_id, runtime_result

                    def retry_code_error(exc: BaseException) -> bool:
                        # A failed CLI receipt is retryable only when the attempt
                        # produced no source changes. Retrying after a diff exists
                        # could overwrite valid work or rerun a completed phase.
                        if not is_transient_infra_error(exc):
                            return False
                        if isinstance(exc, TimeoutError):
                            try:
                                engine.require_leadership()
                            except Exception:
                                # A timeout concurrent with lock loss is a
                                # terminal attempt failure, not a retry signal.
                                return False
                        if "invalid codex receipt: expecting value" in str(exc).lower():
                            return workspace.source_digest(source) == before_digest
                        return True

                    output, observed_image_id, runtime_result = (
                        run_with_transient_retry(
                            run_code_attempt,
                            phase="code",
                            delays_s=(5,),
                            require_leadership=engine.require_leadership,
                            check_budget=check_deadline,
                            retryable=retry_code_error,
                        )
                    )
                    if isinstance(output, bytes):
                        usage = parse_telemetry_from_stderr(
                            output.decode("utf-8", errors="replace")
                        )
                        for key, val in usage.items():
                            code_metrics[key] = val
                    last_diff_chars, last_files_changed_count = measure_workspace_diff(
                        before_snapshot, source
                    )
                    code_metrics["diff_chars"] = last_diff_chars
                    code_metrics["files_changed_count"] = last_files_changed_count
                tested_digest = workspace.source_digest(source)
                if tested_digest == before_digest:
                    raise RuntimeContractError("coder completed without source changes")

                phase_name = "test"
                changed_paths = _compute_changed_paths(initial_snapshot, source)
                if changed_paths and all(
                    _is_handoff_only_path(path, claim.task_id) for path in changed_paths
                ):
                    details = _CURRENT_ASSIGNMENT_DETAILS.get()
                    has_prior_head = (
                        details is not None
                        and details.context.task.current_head_sha is not None
                    )
                    excerpt = _handoff_excerpt(source, claim.task_id)
                    diagnosis = _handoff_only_diagnosis(
                        "present" if has_prior_head else None
                    )
                    detail = diagnosis + ": coder modified only ".join(
                        ("", ", ".join(changed_paths[:3]))
                    )
                    if excerpt:
                        detail += "; handoff: " + excerpt
                    exc = RuntimeContractError(
                        "handoff-only coder output; refusing to publish empty PR "
                        "(possible missing allowed_write_paths)"
                    )
                    setattr(exc, "handoff_only_escalation", True)
                    setattr(
                        exc,
                        "handoff_only_reason",
                        detail,
                    )
                    setattr(
                        exc,
                        "error_code",
                        (
                            WorkflowErrorCode.NO_CODE_CHANGES_IN_CORRECTIVE_ROUND.value
                            if has_prior_head
                            else WorkflowErrorCode.HANDOFF_ONLY_OUTPUT.value
                        ),
                    )
                    raise exc
                full_targets = _select_scoped_test_targets(
                    source,
                    write_paths,
                    context.get("context_paths") or (),
                    mapped_test_paths,
                    changed_paths=changed_paths,
                )
                if not full_targets:
                    raise RuntimeContractError(
                        "no scoped test targets resolved for dispatch"
                    )
                full_scoped_targets = _merge_scoped_test_targets(
                    full_scoped_targets, full_targets
                )

                test_phases: list[tuple[str, tuple[str, ...]]] = []
                if fast_retry_targets:
                    test_phases.append(("fast_retry", fast_retry_targets))
                test_phases.append(("full_confirm", full_scoped_targets))

                retry_needed = False
                test_targets: tuple[str, ...] = full_scoped_targets
                test_started = time.monotonic()
                for test_mode, phase_targets in test_phases:
                    test_targets = phase_targets
                    test_payload = json.dumps(
                        {"targets": list(test_targets)}, ensure_ascii=True
                    )
                    test_started = time.monotonic()
                    try:
                        with (
                            _track_phase_telemetry(
                                claim=claim,
                                phase="test",
                                round_num=review_round,
                                request=request,
                                diff_chars=last_diff_chars,
                                files_changed_count=last_files_changed_count,
                            ),
                            _phase(engine, dispatch_id),
                        ):
                            engine.run_stage(claim, source, "test", test_payload)
                    except Exception as exc:
                        if not is_retryable_test_failure(exc):
                            raise
                        returncode = int(getattr(exc, "container_returncode"))
                        duration_ms = _resolve_duration_ms(exc, test_started)
                        summary = sanitize_test_failure_summary(
                            exc, returncode=returncode
                        )
                        fingerprint = test_failure_fingerprint(returncode, summary)
                        current_failed_nodes = extract_failed_test_nodes(summary)
                        current_failed_node_set = frozenset(current_failed_nodes)
                        if (
                            previous_fingerprint is not None
                            and fingerprint == previous_fingerprint
                        ):
                            self._log_test_retry_event(
                                level=logging.ERROR,
                                event="local_test_retry_same_error",
                                claim=claim,
                                retry_round=retry_round,
                                returncode=returncode,
                                duration_ms=duration_ms,
                                runtime=request.spec.runtime,
                            )
                            raise
                        if is_repeated_failing_node_set(
                            previous_failed_nodes, current_failed_node_set
                        ):
                            self._log_test_retry_event(
                                level=logging.ERROR,
                                event="local_test_retry_same_nodes",
                                claim=claim,
                                retry_round=retry_round,
                                returncode=returncode,
                                duration_ms=duration_ms,
                                runtime=request.spec.runtime,
                            )
                            raise
                        if retry_round >= max_retries:
                            self._log_test_retry_event(
                                level=logging.ERROR,
                                event="local_test_retry_exhausted",
                                claim=claim,
                                retry_round=retry_round,
                                returncode=returncode,
                                duration_ms=duration_ms,
                                runtime=request.spec.runtime,
                            )
                            setattr(exc, "local_test_retry_exhausted", True)
                            setattr(
                                exc,
                                "local_test_failure_summary",
                                sanitize_test_failure_summary(
                                    exc, returncode=returncode
                                ),
                            )
                            setattr(
                                exc,
                                "error_code",
                                WorkflowErrorCode.LOCAL_TEST_RETRY_EXHAUSTED.value,
                            )
                            raise
                        previous_fingerprint = fingerprint
                        failed_test_paths = extract_failed_test_paths(
                            exc, summary=summary
                        )
                        raw_fast_targets = extract_failed_test_node_ids(
                            exc, summary=summary
                        )
                        source_dir = (
                            source
                            if isinstance(source, Path) and source.is_dir()
                            else None
                        )
                        source_root = (
                            source_dir.resolve() if source_dir is not None else None
                        )
                        fast_retry_targets = _filter_fast_retry_targets(
                            raw_fast_targets or failed_test_paths,
                            source_dir,
                            source_root,
                        )
                        repeated_failing_tests = tuple(
                            sorted(
                                previous_failed_nodes.intersection(
                                    current_failed_node_set
                                )
                            )
                        )
                        previous_failed_nodes = current_failed_node_set
                        retry_round += 1
                        engine.require_leadership()
                        check_deadline()
                        self._log_test_retry_event(
                            level=logging.WARNING,
                            event="local_test_retry",
                            claim=claim,
                            retry_round=retry_round,
                            returncode=returncode,
                            duration_ms=duration_ms,
                            runtime=request.spec.runtime,
                        )
                        bundle_chars = 0
                        current_prompt = build_test_retry_prompt(
                            base_prompt=retry_base_prompt,
                            retry_round=retry_round,
                            max_retries=max_retries,
                            returncode=returncode,
                            test_targets=test_targets,
                            write_paths=write_paths,
                            failure_summary=summary,
                            previous_edited_files=changed_paths,
                            repeated_failing_tests=repeated_failing_tests,
                        )
                        retry_needed = True
                        break

                    workspace.check_source_digest(source, tested_digest)
                    if test_mode == "fast_retry":
                        engine.require_leadership()
                        check_deadline()
                        self._log_test_retry_event(
                            level=logging.INFO,
                            event="local_test_fast_retry_passed",
                            claim=claim,
                            retry_round=retry_round,
                            returncode=0,
                            duration_ms=round(
                                (time.monotonic() - test_started) * 1000, 1
                            ),
                            runtime=request.spec.runtime,
                        )
                        continue

                if retry_needed:
                    continue

                if retry_round > 0:
                    self._log_test_retry_event(
                        level=logging.INFO,
                        event="local_test_retry_passed",
                        claim=claim,
                        retry_round=retry_round,
                        returncode=0,
                        duration_ms=round((time.monotonic() - test_started) * 1000, 1),
                        runtime=request.spec.runtime,
                    )
                break
            test_summary = (
                f"python -m pytest -q -- {' '.join(test_targets)}: "
                "exit 0 in credential-free network-disabled test container"
            )
            envelope["test_summary"] = test_summary
            _write_test_pass_receipt(
                stage,
                task_id=claim.task_id,
                input_sha=claim.input_sha,
                tested_digest=tested_digest,
                test_summary=test_summary,
            )
            phase_name = "publish"
            publish_input = json.dumps(envelope)
            with _track_phase_telemetry(
                claim=claim,
                phase="publish",
                round_num=review_round,
                request=request,
                diff_chars=last_diff_chars,
                files_changed_count=last_files_changed_count,
            ):

                def _run_publish_attempt():
                    with _phase(engine, dispatch_id):
                        return engine.run_stage(claim, stage, "publish", publish_input)

                try:
                    publish_output = run_with_transient_retry(
                        _run_publish_attempt,
                        phase="publish",
                        delays_s=(5, 15),
                        require_leadership=engine.require_leadership,
                        check_budget=check_deadline,
                    )
                except BaseException as exc:
                    _emit_stage_substep_telemetry(
                        claim=claim,
                        round_num=review_round,
                        raw_output=getattr(exc, "container_raw_tail", None),
                    )
                    raise
                _emit_stage_substep_telemetry(
                    claim=claim,
                    round_num=review_round,
                    raw_output=publish_output,
                )
            phase_name = "finalize"
            result = workspace.validated_result(stage, claim, context)
            check_deadline()
            engine.require_leadership()
            self._dispatch.record_runtime_evidence(
                dispatch_id,
                claim.task_id,
                claim.input_sha,
                request.spec.runtime,
                runtime_result.declared_runtime_version,
                runtime_result.observed_image_id,
                runtime_result.telemetry,
                tested_digest,
                result.head_sha,
            )
            engine.require_leadership()
            handoff_request = HandoffRequest(
                claim.task_id,
                context["repository"],
                context["branch"],
                context["base_sha"],
                result.head_sha,
                envelope["handoff_path"],
                test_summary + "; worker PR: " + result.pr_url,
            )
            with self._handoff_provider() as handoff:
                handoff.execute(handoff_request)
            # CI remains BLOCKED until the separate Controller re-verifies HEAD.
            if self._require_ci_tracking and self._ci is not None:
                engine.require_leadership()
                self._ci.execute(
                    claim.task_id,
                    int(result.pr_url.rsplit("/", 1)[1]),
                    result.head_sha,
                )
            engine.require_leadership()
            details = _CURRENT_ASSIGNMENT_DETAILS.get()
            if (
                self._corrective_commenter is not None
                and details is not None
                and (
                    details.context.task.status == WorkflowStatus.CHANGES_REQUESTED
                    or (
                        details.context.task.status == WorkflowStatus.IN_PROGRESS
                        and details.context.task.current_head_sha is not None
                    )
                )
            ):
                self._post_corrective_comment_fail_safe(
                    details=details,
                    head_sha=result.head_sha,
                    pr_url=result.pr_url,
                    test_summary=test_summary,
                )
            return result.head_sha
        except Exception as exc:
            try:
                if not hasattr(exc, "dispatch_stage"):
                    setattr(exc, "dispatch_stage", phase_name)
            except (AttributeError, TypeError):
                pass
            raise

    @staticmethod
    def _resolve_corrective_comment_kind(
        details: CoderAssignmentOutput,
    ) -> tuple[CorrectiveCommentKind, int | None]:
        events = details.context.events
        latest_changes = next(
            (
                event
                for event in reversed(events)
                if event.next_status == WorkflowStatus.CHANGES_REQUESTED
            ),
            None,
        )
        if (
            latest_changes is not None
            and latest_changes.action == "CI_FAILURE_REPAIR_REQUESTED"
        ):
            attempt: int | None = None
            try:
                parsed = json.loads(latest_changes.metadata)
                if isinstance(parsed, dict):
                    raw_round = parsed.get("repair_round")
                    if type(raw_round) is int and raw_round > 0:
                        attempt = raw_round
            except (ValueError, TypeError):
                attempt = None
            if attempt is None:
                attempt = max(
                    1,
                    sum(
                        1
                        for event in events
                        if event.action == "CI_FAILURE_REPAIR_REQUESTED"
                    ),
                )
            return "ci_repair", attempt
        if (
            latest_changes is None
            and details.context.task.completed_review_rounds == 0
            and details.context.previous_verdict is None
            and not details.unresolved_findings
        ):
            return "ci_repair", 1
        return "review", None

    def _post_corrective_comment_fail_safe(
        self,
        *,
        details: CoderAssignmentOutput,
        head_sha: str,
        pr_url: str,
        test_summary: str,
    ) -> None:
        task = details.context.task
        comment_kind, ci_repair_attempt = self._resolve_corrective_comment_kind(details)
        try:
            pr_number = int(pr_url.rsplit("/", 1)[1])
            request = CorrectiveCommentRequest(
                task_id=task.task_id,
                repository=task.repository,
                pr_number=pr_number,
                review_round=details.context.review_round,
                head_sha=head_sha,
                previous_reviewed_sha=details.context.previous_reviewed_sha,
                branch=task.branch,
                unresolved_findings_count=len(details.unresolved_findings),
                test_summary=test_summary,
                comment_kind=comment_kind,
                ci_repair_attempt=ci_repair_attempt,
                max_ci_repair_attempts=MAX_CI_REPAIR_ROUNDS,
            )
            self._corrective_commenter.post_comment(request)
        except Exception as exc:
            logger.warning(
                "Corrective PR conversation comment failed for task %s (round %s, head %s): %s",
                task.task_id,
                details.context.review_round,
                head_sha,
                exc,
            )

    def _log_test_retry_event(
        self,
        *,
        level: int,
        event: str,
        claim: DispatchClaim,
        retry_round: int,
        returncode: int,
        duration_ms: float,
        runtime: str,
    ) -> None:
        logger.log(
            level,
            "%s task_id=%s dispatch_id=%s phase=%s retry_round=%s returncode=%s duration_ms=%s",
            event,
            claim.task_id,
            claim.dispatch_id,
            "test",
            retry_round,
            returncode,
            duration_ms,
            extra={
                "event": event,
                "phase": "test",
                "task_id": claim.task_id,
                "dispatch_id": claim.dispatch_id,
                "round": retry_round,
                "retry_round": retry_round,
                "returncode": returncode,
                "duration_ms": duration_ms,
                "runtime": runtime,
            },
        )

    def release_engine(self, dispatch_id: str, execution: AgentExecutionResult) -> None:
        """Clear only the pin for this successful, now terminal dispatch."""
        if execution.dispatch_id != dispatch_id:
            raise RuntimeContractError("terminal dispatch differs from admitted Worker")
        execution.engine.release_engine(dispatch_id)
