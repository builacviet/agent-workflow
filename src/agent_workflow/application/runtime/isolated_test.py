"""Layer: Application
Responsibility: Define isolated test harness DTOs, port, traceback compactor, and error loop breaker.
Dependencies: Python standard library dataclasses, hashlib, json, pathlib, re, and typing.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

VerificationStage = Literal["scope", "lint", "test", "loop_breaker"]

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_TIMING_RE = re.compile(r"\bin\s+\d+(?:\.\d+)?s\b")
_CLOCK_RE = re.compile(r"\(\d+:\d+:\d+(?:\.\d+)?\)")
_HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]{4,}")
_WIN_DRIVE_PATH_RE = re.compile(r"[A-Za-z]:[/\\][^\s:'\"()]+")
_POSIX_ABS_PATH_RE = re.compile(
    r"(?:^|(?<=[\s'\"(]))/(?:tmp|var|home|Users|private|mnt|opt|srv|root|workspace|app)/[^\s:'\"()]+"
)
_PYTEST_TMP_SEGMENT_RE = re.compile(r"pytest-\d+/[^/\s]+")
_FAILED_SUMMARY_RE = re.compile(r"^(?:FAILED|ERROR)\s+\S+")
_SECTION_HEADER_RE = re.compile(r"^_{3,}\s+(.+?)\s+_{3,}$")
_FILE_LINE_RE = re.compile(r"^([^\s:]+\.py):(\d+)(?::(\d+))?:")
_TRACEBACK_FILE_RE = re.compile(r'^\s*File "([^"]+)", line (\d+)')
_PYTEST_FOOTER_RE = re.compile(
    r"^\s*=*\s*\d+\s+(?:failed|error|errors|passed)\b.*=*\s*$"
)
_NOISY_FRAME_TOKENS = (
    "site-packages/",
    "site-packages\\",
    "/_pytest/",
    "\\_pytest\\",
    "/pluggy/",
    "\\pluggy\\",
)
_WARNING_LINE_TOKENS = (
    "DeprecationWarning",
    "PendingDeprecationWarning",
    "UserWarning",
    "PytestWarning",
    "PytestUnknownMarkWarning",
    "PytestCollectionWarning",
    "-- Docs: https://docs.pytest.org/",
)


def _validate_positive_int(value: int, name: str) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def matches_stem_boundary(filename_lower: str, stem: str) -> bool:
    """Match ``test_<stem>.py`` and ``test_<stem>_*.py`` filenames."""
    return filename_lower == f"test_{stem}.py" or (
        filename_lower.startswith(f"test_{stem}_") and filename_lower.endswith(".py")
    )


@dataclass(frozen=True)
class VerificationProfile:
    """Stack-agnostic configuration for scoped isolated verification."""

    name: str = "python"
    auto_fix_lint: bool = True
    architecture_test_path: str | None = "tests/policy/test_architecture_policy.py"
    max_test_files: int = 15
    max_output_chars: int = 3000
    max_failures: int = 10
    timeout_seconds: int = 120

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("name must be a non-empty string")
        _validate_positive_int(self.max_test_files, "max_test_files")
        _validate_positive_int(self.max_output_chars, "max_output_chars")
        _validate_positive_int(self.max_failures, "max_failures")
        _validate_positive_int(self.timeout_seconds, "timeout_seconds")


@dataclass(frozen=True)
class VerificationRequest:
    """Bounded verification input for an isolated test harness run."""

    source_root: Path
    changed_files: tuple[str, ...]
    allowed_write_paths: tuple[str, ...] = ()
    requested_tests: tuple[str, ...] = ()
    allow_protected: bool = False
    profile: VerificationProfile = VerificationProfile()


@dataclass(frozen=True)
class VerificationResult:
    """Compact deterministic result returned by an isolated test harness."""

    passed: bool
    stage_failed: VerificationStage | None
    exit_code: int
    compact_output: str
    error_fingerprint: str | None
    tests_run: tuple[str, ...]
    scope_violations: tuple[str, ...]
    protected_paths_touched: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {
            "passed": self.passed,
            "stage_failed": self.stage_failed,
            "exit_code": self.exit_code,
            "compact_output": self.compact_output,
            "error_fingerprint": self.error_fingerprint,
            "tests_run": list(self.tests_run),
            "scope_violations": list(self.scope_violations),
            "protected_paths_touched": list(self.protected_paths_touched),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)


class IIsolatedTestRunner(Protocol):
    """Port for running scoped verification against a source workspace."""

    def run(self, request: VerificationRequest) -> VerificationResult: ...


def _truncate_to_limit(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    marker = "\n...[truncated]"
    if max_chars <= len(marker):
        return text[:max_chars]
    return text[: max_chars - len(marker)].rstrip() + marker


def _is_noisy_frame(line: str) -> bool:
    return any(token in line for token in _NOISY_FRAME_TOKENS)


def _is_warning_line(line: str) -> bool:
    return any(token in line for token in _WARNING_LINE_TOKENS)


def compact_traceback(
    raw_output: str,
    *,
    max_chars: int = 3000,
    max_failures: int = 10,
) -> str:
    """Extract a concise failure summary while preserving all failing test names."""
    _validate_positive_int(max_chars, "max_chars")
    _validate_positive_int(max_failures, "max_failures")

    cleaned = _ANSI_RE.sub("", raw_output or "")
    raw_lines = [line.rstrip() for line in cleaned.splitlines()]

    # Drop pytest warnings summary section completely.
    filtered_lines: list[str] = []
    in_warnings_section = False
    for line in raw_lines:
        stripped = line.strip()
        if "warnings summary" in stripped.lower() and stripped.startswith("="):
            in_warnings_section = True
            continue
        if in_warnings_section:
            if stripped.startswith("=") and stripped.endswith("="):
                in_warnings_section = False
            else:
                continue
        if _is_warning_line(line):
            continue
        filtered_lines.append(line)

    summary_nodes: list[str] = []
    failure_blocks: list[list[str]] = []
    current_block: list[str] | None = None
    footer_line: str | None = None
    skip_next_code_line = False

    for line in filtered_lines:
        stripped = line.strip()
        if not stripped:
            continue

        if _FAILED_SUMMARY_RE.match(stripped):
            summary_nodes.append(stripped)
            continue

        if _PYTEST_FOOTER_RE.match(stripped):
            footer_line = stripped.strip("= ").strip()
            continue

        header_match = _SECTION_HEADER_RE.match(stripped)
        if header_match:
            if len(failure_blocks) < max_failures:
                current_block = [f"FAIL {header_match.group(1).strip()}"]
                failure_blocks.append(current_block)
            else:
                current_block = None
            skip_next_code_line = False
            continue

        if stripped.startswith("=") and stripped.endswith("="):
            current_block = None
            skip_next_code_line = False
            continue

        if current_block is not None:
            if _is_noisy_frame(line):
                skip_next_code_line = True
                continue
            if skip_next_code_line and line.startswith("    "):
                skip_next_code_line = False
                continue
            skip_next_code_line = False

            if (
                _FILE_LINE_RE.match(stripped)
                or stripped.startswith("E   ")
                or stripped.startswith("E ")
                or stripped.startswith("> ")
                or "Error:" in stripped
                or "AssertionError" in stripped
            ):
                if len(current_block) < 12:
                    current_block.append(stripped)

    detail_lines: list[str] = []
    for block in failure_blocks:
        detail_lines.extend(block)

    if not summary_nodes and not detail_lines:
        # Fallback for ruff output, standard Python tracebacks, or generic errors.
        fallback: list[str] = []
        skip_frame_source = False
        for line in filtered_lines:
            stripped = line.strip()
            if not stripped:
                continue
            if _is_noisy_frame(line):
                skip_frame_source = True
                continue
            if skip_frame_source and (
                line.startswith("    ") and not _TRACEBACK_FILE_RE.match(line)
            ):
                skip_frame_source = False
                continue
            skip_frame_source = False

            tb_match = _TRACEBACK_FILE_RE.match(line)
            if tb_match:
                fallback.append(f"{tb_match.group(1)}:{tb_match.group(2)}")
                continue
            fallback.append(stripped)
            if len(fallback) >= max_failures * 12:
                break
        detail_lines = fallback

    if summary_nodes:
        summary_text = "\n".join(summary_nodes).strip()
        detail_text = "\n".join(detail_lines).strip()
        footer_suffix = (
            f"\n{footer_line}"
            if footer_line and footer_line not in summary_nodes
            else ""
        )
        combined_parts = [part for part in (summary_text, detail_text) if part]
        full_result = "\n".join(combined_parts).strip() + footer_suffix
        if len(full_result) <= max_chars:
            return full_result
        if not detail_text:
            return (
                summary_text + footer_suffix
                if len(summary_text) + len(footer_suffix) <= max_chars
                else summary_text
            )
        remaining = max_chars - len(summary_text) - 1 - len(footer_suffix)
        if remaining > 0:
            truncated_detail = _truncate_to_limit(detail_text, remaining)
            return f"{summary_text}\n{truncated_detail}{footer_suffix}"
        marker = "\n...[truncated]"
        if (
            footer_suffix
            and len(summary_text) + len(marker) + len(footer_suffix) <= max_chars
        ):
            return f"{summary_text}{marker}{footer_suffix}"
        return f"{summary_text}{footer_suffix}" if footer_suffix else summary_text

    if footer_line and footer_line not in detail_lines:
        detail_lines.append(footer_line)

    result = "\n".join(detail_lines).strip()
    return _truncate_to_limit(result, max_chars)


def _normalize_path_for_fingerprint(match: re.Match[str]) -> str:
    raw = match.group(0).replace("\\", "/")
    raw = _PYTEST_TMP_SEGMENT_RE.sub("pytest-TMP", raw)
    for anchor in ("/src/", "/tests/"):
        idx = raw.find(anchor)
        if idx != -1:
            return raw[idx + 1 :]
    parts = [part for part in raw.split("/") if part]
    if len(parts) >= 2:
        return "/".join(parts[-2:])
    return parts[-1] if parts else "<path>"


def compute_error_fingerprint(stage_failed: str, compact_output: str) -> str:
    """Return a stable 64-char SHA-256 hex digest for normalized failure output."""
    normalized = _ANSI_RE.sub("", compact_output or "")
    normalized = normalized.replace("\\", "/")
    normalized = _WIN_DRIVE_PATH_RE.sub(_normalize_path_for_fingerprint, normalized)
    normalized = _POSIX_ABS_PATH_RE.sub(_normalize_path_for_fingerprint, normalized)
    normalized = _PYTEST_TMP_SEGMENT_RE.sub("pytest-TMP", normalized)
    normalized = _TIMING_RE.sub("in <time>", normalized)
    normalized = _CLOCK_RE.sub("(<time>)", normalized)
    normalized = _HEX_ADDR_RE.sub("0xADDR", normalized)
    normalized_lines = [
        " ".join(line.split()) for line in normalized.splitlines() if line.strip()
    ]
    payload = f"{stage_failed.strip().lower()}\n" + "\n".join(normalized_lines)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ErrorLoopBreaker:
    """Fail-fast detector for consecutive identical error fingerprints."""

    def __init__(self, max_repeats: int = 2) -> None:
        _validate_positive_int(max_repeats, "max_repeats")
        self._max_repeats = max_repeats
        self._last_fingerprint: str | None = None
        self._repeat_count = 0

    @property
    def max_repeats(self) -> int:
        return self._max_repeats

    @property
    def repeat_count(self) -> int:
        return self._repeat_count

    @property
    def last_fingerprint(self) -> str | None:
        return self._last_fingerprint

    def reset(self) -> None:
        self._last_fingerprint = None
        self._repeat_count = 0

    def record(self, fingerprint: str) -> bool:
        """Record an error fingerprint; return True when max_repeats is reached."""
        if not isinstance(fingerprint, str) or not fingerprint.strip():
            raise ValueError("fingerprint must be a non-empty string")
        if fingerprint == self._last_fingerprint:
            self._repeat_count += 1
        else:
            self._last_fingerprint = fingerprint
            self._repeat_count = 1
        return self._repeat_count >= self._max_repeats


_SAFE_NODE_SEGMENT_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\[[A-Za-z0-9_.,:+\-=/]+\])?$"
)


def is_valid_test_target_relpath(path: str) -> bool:
    """Return True if path is a safe relative pytest target under tests/."""
    if not isinstance(path, str):
        return False
    parts = path.split("/")
    name = parts[-1]
    return (
        len(parts) >= 2
        and parts[0] == "tests"
        and not any(part in {"", ".", ".."} for part in parts)
        and name.endswith(".py")
        and (name.startswith("test_") or name.endswith("_test.py"))
        and not any(c in path for c in "\\:*?[")
        and not any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in path)
        and not path.startswith("-")
    )


def is_valid_test_node_id(node_id: str) -> bool:
    """Return True if node_id is a safe pytest node ID under tests/.

    Accepts ``tests/.../test_*.py::test_name`` and
    ``tests/.../test_*.py::ClassName::test_name`` (including safe parametrized
    suffixes) while rejecting shell metacharacters, control chars, traversal,
    leading dashes, invalid file prefixes, or empty node segments.
    """
    if not isinstance(node_id, str) or not node_id or node_id.startswith("-"):
        return False
    if "\\" in node_id or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in node_id):
        return False
    parts = node_id.split("::")
    if len(parts) < 2:
        return False
    file_path = parts[0]
    if not is_valid_test_target_relpath(file_path):
        return False
    for segment in parts[1:]:
        if not segment or ".." in segment or not _SAFE_NODE_SEGMENT_RE.match(segment):
            return False
    return True


def is_valid_test_target(target: str) -> bool:
    """Return True if target is a safe relative pytest file path or node ID."""
    if not isinstance(target, str):
        return False
    if "::" in target:
        return is_valid_test_node_id(target)
    return is_valid_test_target_relpath(target)
