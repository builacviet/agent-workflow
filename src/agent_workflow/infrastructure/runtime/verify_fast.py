"""Layer: Infrastructure
Responsibility: Run scoped isolated lint and pytest verification with scope/protected-path gates.
Dependencies: Application isolated test contracts, review deterministic checks, runtime symlink
guards, and Python standard library subprocess/filesystem APIs.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath

from agent_workflow.application.runtime.isolated_test import (
    ErrorLoopBreaker,
    VerificationRequest,
    VerificationResult,
    VerificationStage,
    compact_traceback,
    compute_error_fingerprint,
)
from agent_workflow.infrastructure.review.deterministic_checks import (
    compute_deterministic_checks,
)
from agent_workflow.infrastructure.runtime.path_check import is_linked

SubprocessRunner = Callable[..., subprocess.CompletedProcess[str]]

_SKIP_DIRS = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".git",
        ".venv",
        "venv",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
    }
)
_WILDCARD_TOKENS = ("*", "?", "[")


def _bound_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    marker = "\n...[truncated]"
    if max_chars <= len(marker):
        return text[:max_chars]
    return text[: max_chars - len(marker)].rstrip() + marker


def _normalize_safe_rel_path(raw: str) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    normalized = raw.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized or ":" in normalized:
        return None
    pure = PurePosixPath(normalized)
    if pure.is_absolute():
        return None
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    return pure.as_posix()


def _resolve_contained_file(resolved_root: Path, rel_path: str) -> Path | None:
    candidate = resolved_root / rel_path
    current = resolved_root
    for part in PurePosixPath(rel_path).parts:
        current = current / part
        if current.exists() and is_linked(current):
            return None
    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(resolved_root):
        return None
    if not candidate.exists() or not candidate.is_file() or is_linked(candidate):
        return None
    return candidate


def _is_valid_test_rel_path(rel_path: str) -> bool:
    pure = PurePosixPath(rel_path)
    if not pure.parts or pure.parts[0] != "tests":
        return False
    if pure.suffix != ".py":
        return False
    name = pure.name
    return name.startswith("test_") or name.endswith("_test.py")


def _validate_test_target(resolved_root: Path, raw_target: str) -> str | None:
    if not isinstance(raw_target, str):
        return None
    stripped = raw_target.strip()
    if not stripped or stripped.startswith("-"):
        return None
    if any(token in stripped for token in _WILDCARD_TOKENS):
        return None
    if stripped in {".", "tests", "tests/", "./tests", "./tests/"}:
        return None
    norm = _normalize_safe_rel_path(stripped)
    if norm is None or not _is_valid_test_rel_path(norm):
        return None
    if _resolve_contained_file(resolved_root, norm) is None:
        return None
    return norm


def _find_mapped_tests(
    resolved_root: Path,
    changed_src_stems: set[str],
) -> set[str]:
    if not changed_src_stems:
        return set()
    tests_dir = resolved_root / "tests"
    if not tests_dir.exists() or is_linked(tests_dir) or not tests_dir.is_dir():
        return set()

    matched: set[str] = set()
    for current_dir, dirs, files in os.walk(tests_dir, followlinks=False):
        dirs.sort()
        kept_dirs: list[str] = []
        for dirname in dirs:
            if dirname in _SKIP_DIRS:
                continue
            dir_path = Path(current_dir) / dirname
            if not is_linked(dir_path):
                kept_dirs.append(dirname)
        dirs[:] = kept_dirs

        for filename in sorted(files):
            if not (filename.startswith("test_") and filename.endswith(".py")) and not (
                filename.endswith("_test.py")
            ):
                continue
            file_path = Path(current_dir) / filename
            if is_linked(file_path):
                continue
            stem_lower = Path(filename).stem.casefold()
            if any(stem in stem_lower for stem in changed_src_stems):
                rel_path = file_path.relative_to(resolved_root).as_posix()
                matched.add(rel_path)
    return matched


def detect_git_changed_files(
    source_root: Path,
    *,
    runner: SubprocessRunner = subprocess.run,
) -> tuple[str, ...]:
    """Detect modified tracked files vs HEAD plus untracked files in source_root."""
    resolved_root = source_root.resolve(strict=True)
    detected: set[str] = set()
    for args in (
        ["git", "diff", "--name-only", "HEAD"],
        ["git", "ls-files", "--others", "--exclude-standard"],
    ):
        completed = runner(
            args,
            cwd=resolved_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            continue
        for line in (completed.stdout or "").splitlines():
            norm = _normalize_safe_rel_path(line)
            if norm is not None:
                detected.add(norm)
    return tuple(sorted(detected))


class PythonVerifyFastRunner:
    """Scoped isolated verifier for Python repositories (scope -> ruff -> pytest)."""

    def __init__(
        self,
        *,
        runner: SubprocessRunner = subprocess.run,
        python_executable: str = sys.executable,
        loop_breaker: ErrorLoopBreaker | None = None,
    ) -> None:
        self._runner = runner
        self._python_executable = python_executable
        self._loop_breaker = loop_breaker

    def _finalize_failure(
        self,
        *,
        stage: VerificationStage,
        exit_code: int,
        compact_output: str,
        max_output_chars: int,
        tests_run: tuple[str, ...],
        scope_violations: tuple[str, ...],
        protected_paths_touched: tuple[str, ...],
    ) -> VerificationResult:
        bounded = _bound_text(compact_output, max_output_chars)
        fingerprint = compute_error_fingerprint(stage, bounded)
        final_stage: VerificationStage = stage
        if self._loop_breaker is not None and self._loop_breaker.record(fingerprint):
            final_stage = "loop_breaker"
            bounded = _bound_text(
                f"BLOCKED / REPEAT_ERROR ({fingerprint[:12]})\n{bounded}",
                max_output_chars,
            )
        return VerificationResult(
            passed=False,
            stage_failed=final_stage,
            exit_code=exit_code,
            compact_output=bounded,
            error_fingerprint=fingerprint,
            tests_run=tests_run,
            scope_violations=scope_violations,
            protected_paths_touched=protected_paths_touched,
        )

    def _run_subprocess(
        self,
        cmd: Sequence[str],
        *,
        cwd: Path,
        timeout: int,
        env: dict[str, str] | None = None,
    ) -> tuple[subprocess.CompletedProcess[str] | None, str | None, int]:
        try:
            completed = self._runner(
                list(cmd),
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            return completed, None, completed.returncode
        except subprocess.TimeoutExpired:
            return (
                None,
                f"Command timed out after {timeout}s: {' '.join(cmd[:4])}",
                124,
            )
        except OSError as exc:
            return None, f"Command execution failed: {exc}", 1

    def run(self, request: VerificationRequest) -> VerificationResult:
        profile = request.profile

        # Stage 1: Validate source_root and enforce scope / protected-path gates.
        source_root = request.source_root
        if (
            not isinstance(source_root, Path)
            or not source_root.exists()
            or is_linked(source_root)
            or not source_root.is_dir()
        ):
            return self._finalize_failure(
                stage="scope",
                exit_code=1,
                compact_output=(
                    f"SCOPE FAILED: invalid source_root (missing, non-directory, or symlink): "
                    f"{source_root}"
                ),
                max_output_chars=profile.max_output_chars,
                tests_run=(),
                scope_violations=(),
                protected_paths_touched=(),
            )
        resolved_root = source_root.resolve(strict=True)

        safe_changed: list[str] = []
        unsafe_changed: list[str] = []
        for raw in request.changed_files:
            norm = _normalize_safe_rel_path(raw)
            if norm is None:
                if isinstance(raw, str) and raw.strip():
                    unsafe_changed.append(raw.strip())
            else:
                safe_changed.append(norm)

        checks = compute_deterministic_checks(
            safe_changed,
            request.allowed_write_paths,
        )
        scope_violations = tuple(
            sorted(
                {
                    *unsafe_changed,
                    *(checks.scope_violations if request.allowed_write_paths else ()),
                }
            )
        )
        protected_touched = checks.protected_paths_touched
        unauthorized_protected = () if request.allow_protected else protected_touched

        if scope_violations or unauthorized_protected:
            reasons: list[str] = ["SCOPE FAILED:"]
            if scope_violations:
                reasons.append(f"scope_violations: {', '.join(scope_violations)}")
            if unauthorized_protected:
                reasons.append(
                    f"protected_paths_touched: {', '.join(unauthorized_protected)}"
                )
            return self._finalize_failure(
                stage="scope",
                exit_code=1,
                compact_output="\n".join(reasons),
                max_output_chars=profile.max_output_chars,
                tests_run=(),
                scope_violations=scope_violations,
                protected_paths_touched=protected_touched,
            )

        # Stage 2: Lint changed Python without creating source-side caches.
        lint_env = dict(os.environ)
        if profile.require_scoped_tests:
            lint_env["RUFF_NO_CACHE"] = "true"
            lint_env["PYTHONDONTWRITEBYTECODE"] = "1"
        changed_py_files = [
            rel_path
            for rel_path in checks.changed_files
            if rel_path.endswith(".py")
            and _resolve_contained_file(resolved_root, rel_path) is not None
        ]
        if changed_py_files:
            if profile.auto_fix_lint:
                for ruff_cmd in (
                    [
                        self._python_executable,
                        "-m",
                        "ruff",
                        "check",
                        "--fix",
                        *changed_py_files,
                    ],
                    [
                        self._python_executable,
                        "-m",
                        "ruff",
                        "format",
                        *changed_py_files,
                    ],
                ):
                    completed, err_msg, err_code = self._run_subprocess(
                        ruff_cmd,
                        cwd=resolved_root,
                        timeout=profile.timeout_seconds,
                        env=lint_env,
                    )
                    if err_msg is not None:
                        return self._finalize_failure(
                            stage="lint",
                            exit_code=err_code,
                            compact_output=err_msg,
                            max_output_chars=profile.max_output_chars,
                            tests_run=(),
                            scope_violations=(),
                            protected_paths_touched=protected_touched,
                        )

            completed, err_msg, err_code = self._run_subprocess(
                [self._python_executable, "-m", "ruff", "check", *changed_py_files],
                cwd=resolved_root,
                timeout=profile.timeout_seconds,
                env=lint_env,
            )
            if err_msg is not None:
                return self._finalize_failure(
                    stage="lint",
                    exit_code=err_code,
                    compact_output=err_msg,
                    max_output_chars=profile.max_output_chars,
                    tests_run=(),
                    scope_violations=(),
                    protected_paths_touched=protected_touched,
                )
            assert completed is not None
            if completed.returncode != 0:
                combined = "\n".join(
                    part for part in (completed.stdout, completed.stderr) if part
                )
                compact = compact_traceback(
                    combined
                    or f"ruff check failed with exit code {completed.returncode}",
                    max_chars=profile.max_output_chars,
                    max_failures=profile.max_failures,
                )
                return self._finalize_failure(
                    stage="lint",
                    exit_code=completed.returncode,
                    compact_output=compact,
                    max_output_chars=profile.max_output_chars,
                    tests_run=(),
                    scope_violations=(),
                    protected_paths_touched=protected_touched,
                )

        # Stage 3: Scoped pytest selector (hard-block full suite).
        rejected_targets: list[str] = []
        selected_candidates: set[str] = set()

        for raw_target in request.requested_tests:
            valid = _validate_test_target(resolved_root, raw_target)
            if valid is None:
                rejected_targets.append(str(raw_target))
            else:
                selected_candidates.add(valid)

        if rejected_targets:
            return self._finalize_failure(
                stage="scope",
                exit_code=1,
                compact_output=(
                    "SCOPE FAILED: full-suite or invalid test target(s) rejected: "
                    + ", ".join(rejected_targets)
                ),
                max_output_chars=profile.max_output_chars,
                tests_run=(),
                scope_violations=tuple(sorted(rejected_targets)),
                protected_paths_touched=protected_touched,
            )

        if profile.architecture_test_path:
            arch_test = _validate_test_target(
                resolved_root, profile.architecture_test_path
            )
            if arch_test is not None:
                selected_candidates.add(arch_test)
            elif profile.require_scoped_tests:
                return self._finalize_failure(
                    stage="scope",
                    exit_code=1,
                    compact_output="SCOPE FAILED: required architecture test missing",
                    max_output_chars=profile.max_output_chars,
                    tests_run=(),
                    scope_violations=(),
                    protected_paths_touched=protected_touched,
                )

        changed_src_stems: set[str] = set()
        for rel_path in checks.changed_files:
            valid_changed_test = _validate_test_target(resolved_root, rel_path)
            if (
                profile.require_scoped_tests
                and _is_valid_test_rel_path(rel_path)
                and valid_changed_test is None
            ):
                return self._finalize_failure(
                    stage="scope",
                    exit_code=1,
                    compact_output="SCOPE FAILED: changed test target missing: "
                    + rel_path,
                    max_output_chars=profile.max_output_chars,
                    tests_run=(),
                    scope_violations=(rel_path,),
                    protected_paths_touched=protected_touched,
                )
            if valid_changed_test is not None:
                selected_candidates.add(valid_changed_test)
                continue
            pure = PurePosixPath(rel_path)
            if (
                pure.parts
                and pure.parts[0] == "src"
                and pure.suffix == ".py"
                and pure.stem
                and pure.stem != "__init__"
            ):
                changed_src_stems.add(pure.stem.casefold())

        selected_candidates.update(_find_mapped_tests(resolved_root, changed_src_stems))

        task_candidates = selected_candidates - (
            {arch_test}
            if profile.architecture_test_path
            and arch_test
            and arch_test not in request.requested_tests
            else set()
        )
        if profile.require_scoped_tests and (
            not task_candidates or len(selected_candidates) > profile.max_test_files
        ):
            return self._finalize_failure(
                stage="scope",
                exit_code=1,
                compact_output="SCOPE FAILED: missing or excessive scoped test targets",
                max_output_chars=profile.max_output_chars,
                tests_run=(),
                scope_violations=(),
                protected_paths_touched=protected_touched,
            )
        selected_tests = tuple(sorted(selected_candidates)[: profile.max_test_files])
        if not selected_tests:
            return VerificationResult(
                passed=True,
                stage_failed=None,
                exit_code=0,
                compact_output="PASS: 0 scoped tests selected (no matching test files).",
                error_fingerprint=None,
                tests_run=(),
                scope_violations=(),
                protected_paths_touched=protected_touched,
            )

        pytest_env = dict(os.environ)
        pytest_env["PYTHONPATH"] = "src"
        if profile.require_scoped_tests:
            pytest_env["PYTHONDONTWRITEBYTECODE"] = "1"
        pytest_cmd = [
            self._python_executable,
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            f"--maxfail={profile.max_failures}",
            *(["-p", "no:cacheprovider"] if profile.require_scoped_tests else []),
            *selected_tests,
        ]
        completed, err_msg, err_code = self._run_subprocess(
            pytest_cmd,
            cwd=resolved_root,
            env=pytest_env,
            timeout=profile.timeout_seconds,
        )
        if err_msg is not None:
            return self._finalize_failure(
                stage="test",
                exit_code=err_code,
                compact_output=err_msg,
                max_output_chars=profile.max_output_chars,
                tests_run=selected_tests,
                scope_violations=(),
                protected_paths_touched=protected_touched,
            )
        assert completed is not None
        combined = "\n".join(
            part for part in (completed.stdout, completed.stderr) if part
        )

        if completed.returncode == 0:
            non_empty = [line.strip() for line in combined.splitlines() if line.strip()]
            summary_line = non_empty[-1] if non_empty else "all selected tests passed"
            compact_pass = _bound_text(
                f"PASS ({len(selected_tests)} test file(s)): {summary_line}",
                profile.max_output_chars,
            )
            return VerificationResult(
                passed=True,
                stage_failed=None,
                exit_code=0,
                compact_output=compact_pass,
                error_fingerprint=None,
                tests_run=selected_tests,
                scope_violations=(),
                protected_paths_touched=protected_touched,
            )

        compact_fail = compact_traceback(
            combined or f"pytest failed with exit code {completed.returncode}",
            max_chars=profile.max_output_chars,
            max_failures=profile.max_failures,
        )
        return self._finalize_failure(
            stage="test",
            exit_code=completed.returncode,
            compact_output=compact_fail,
            max_output_chars=profile.max_output_chars,
            tests_run=selected_tests,
            scope_violations=(),
            protected_paths_touched=protected_touched,
        )
