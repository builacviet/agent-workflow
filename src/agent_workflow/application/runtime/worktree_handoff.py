"""Layer: Application
Responsibility: Define worktree preparation DTOs, port, and deterministic PR handoff body builder.
Dependencies: Python standard library dataclasses, json, pathlib, re, and typing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol

PR_HANDOFF_FOOTER = "Awaiting Tech Lead exact-HEAD review; Owner alone merges."

_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,127}$")
_CHECKBOX_PREFIX_RE = re.compile(r"^(?:-\s*)?\[[ xX]\]\s*")
_TRUNCATION_MARKER = "\n...[truncated]"


def _validate_positive_int(value: int, name: str) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def _validate_non_empty_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _validate_hex_sha(value: object, name: str) -> str:
    if not isinstance(value, str) or not _HEX_SHA_RE.fullmatch(value.strip()):
        raise ValueError(f"{name} must be a 7..40 character hex SHA")
    return value.strip()


def _validate_safe_token(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    cleaned = value.strip()
    if (
        not cleaned
        or not _SAFE_TOKEN_RE.fullmatch(cleaned)
        or ".." in cleaned
        or cleaned.startswith("-")
        or cleaned.endswith(".")
    ):
        raise ValueError(f"{name} contains unsafe characters: {value!r}")
    return cleaned


def _validate_branch_name(value: object, name: str = "branch") -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    cleaned = value.strip()
    if (
        not cleaned
        or not _SAFE_BRANCH_RE.fullmatch(cleaned)
        or ".." in cleaned
        or "//" in cleaned
        or cleaned.startswith("-")
        or cleaned.endswith("/")
        or cleaned.endswith(".")
        or cleaned.endswith(".lock")
    ):
        raise ValueError(f"{name} is not a safe Git branch name: {value!r}")
    segments = cleaned.split("/")
    if any(
        not seg or seg.startswith(".") or seg.startswith("-") or seg.endswith(".lock")
        for seg in segments
    ):
        raise ValueError(f"{name} contains an unsafe path segment: {value!r}")
    return cleaned


def _validate_rel_path(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty relative path string")
    normalized = value.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if not normalized or ":" in normalized or "\x00" in normalized:
        raise ValueError(f"{name} is not a safe relative path: {value!r}")
    pure = PurePosixPath(normalized)
    if pure.is_absolute():
        raise ValueError(f"{name} must be a relative path: {value!r}")
    if any(part in {"", ".", ".."} for part in normalized.split("/")):
        raise ValueError(f"{name} contains unsafe path traversal: {value!r}")
    return pure.as_posix()


@dataclass(frozen=True)
class WorktreeRequest:
    """Validated input for preparing an isolated task worktree."""

    repo_root: Path
    worktrees_root: Path
    task_id: str
    branch: str
    base_sha: str
    slug: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.repo_root, Path) or not str(self.repo_root).strip():
            raise ValueError("repo_root must be a valid Path")
        if (
            not isinstance(self.worktrees_root, Path)
            or not str(self.worktrees_root).strip()
        ):
            raise ValueError("worktrees_root must be a valid Path")
        _validate_safe_token(self.task_id, "task_id")
        _validate_branch_name(self.branch, "branch")
        _validate_hex_sha(self.base_sha, "base_sha")
        if self.slug is not None:
            _validate_safe_token(self.slug, "slug")


@dataclass(frozen=True)
class WorktreeLease:
    """Deterministic result of preparing or reusing an isolated task worktree."""

    task_id: str
    branch: str
    base_sha: str
    worktree_path: Path
    created: bool

    def __post_init__(self) -> None:
        _validate_safe_token(self.task_id, "task_id")
        _validate_branch_name(self.branch, "branch")
        _validate_hex_sha(self.base_sha, "base_sha")
        if (
            not isinstance(self.worktree_path, Path)
            or not str(self.worktree_path).strip()
        ):
            raise ValueError("worktree_path must be a valid Path")
        if type(self.created) is not bool:
            raise ValueError("created must be a boolean")

    def to_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "branch": self.branch,
            "base_sha": self.base_sha,
            "worktree_path": str(self.worktree_path),
            "created": self.created,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)


class IWorktreeManager(Protocol):
    """Port for preparing and cleaning up isolated Git task worktrees."""

    def prepare(self, request: WorktreeRequest) -> WorktreeLease: ...

    def cleanup(
        self,
        repo_root: Path,
        worktree_path: Path,
        *,
        remove_branch: bool = False,
    ) -> bool: ...


@dataclass(frozen=True)
class PrHandoffRequest:
    """Validated input for building a deterministic PR handoff title and Markdown body."""

    task_id: str
    title: str
    branch: str
    base_sha: str
    head_sha: str
    changed_files: tuple[str, ...]
    diff_stat: str = ""
    acceptance_criteria: tuple[str, ...] = ()
    verify_passed: bool | None = None
    verify_summary: str = ""
    tests_run: tuple[str, ...] = ()
    max_body_chars: int = 6000

    def __post_init__(self) -> None:
        _validate_safe_token(self.task_id, "task_id")
        _validate_non_empty_str(self.title, "title")
        _validate_branch_name(self.branch, "branch")
        _validate_hex_sha(self.base_sha, "base_sha")
        _validate_hex_sha(self.head_sha, "head_sha")
        if type(self.changed_files) is not tuple:
            raise ValueError("changed_files must be a tuple of relative path strings")
        for rel_path in self.changed_files:
            _validate_rel_path(rel_path, "changed_files entry")
        if not isinstance(self.diff_stat, str):
            raise ValueError("diff_stat must be a string")
        if type(self.acceptance_criteria) is not tuple:
            raise ValueError("acceptance_criteria must be a tuple of strings")
        for item in self.acceptance_criteria:
            _validate_non_empty_str(item, "acceptance_criteria entry")
        if self.verify_passed is not None and type(self.verify_passed) is not bool:
            raise ValueError("verify_passed must be a boolean or None")
        if not isinstance(self.verify_summary, str):
            raise ValueError("verify_summary must be a string")
        if type(self.tests_run) is not tuple:
            raise ValueError("tests_run must be a tuple of strings")
        for test_item in self.tests_run:
            _validate_non_empty_str(test_item, "tests_run entry")
        _validate_positive_int(self.max_body_chars, "max_body_chars")


@dataclass(frozen=True)
class PrHandoffDraft:
    """Deterministic PR title and bounded Markdown body ready for Draft PR creation."""

    title: str
    body: str
    changed_files: tuple[str, ...]

    def __post_init__(self) -> None:
        _validate_non_empty_str(self.title, "title")
        if not isinstance(self.body, str):
            raise ValueError("body must be a string")
        if type(self.changed_files) is not tuple:
            raise ValueError("changed_files must be a tuple of strings")
        for rel_path in self.changed_files:
            _validate_rel_path(rel_path, "changed_files entry")

    def to_dict(self) -> dict[str, object]:
        return {
            "title": self.title,
            "body": self.body,
            "changed_files": list(self.changed_files),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)


def _format_pr_title(task_id: str, raw_title: str) -> str:
    clean_title = " ".join(raw_title.strip().split())
    lower_title = clean_title.casefold()
    lower_task = task_id.casefold()
    if (
        lower_title == lower_task
        or lower_title.startswith(f"{lower_task}:")
        or lower_title.startswith(f"{lower_task} ")
        or lower_title.startswith(f"{lower_task}—")
        or lower_title.startswith(f"{lower_task}-")
    ):
        return clean_title
    return f"{task_id}: {clean_title}"


def _group_changed_files(changed_files: tuple[str, ...]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {
        "src/": [],
        "tests/": [],
        "docs/": [],
        "other": [],
    }
    for rel_path in changed_files:
        if rel_path.startswith("src/"):
            groups["src/"].append(rel_path)
        elif rel_path.startswith("tests/"):
            groups["tests/"].append(rel_path)
        elif rel_path.startswith("docs/"):
            groups["docs/"].append(rel_path)
        else:
            groups["other"].append(rel_path)
    return groups


def _bound_body_with_footer(content: str, footer: str, max_chars: int) -> str:
    footer_block = f"\n\n---\n{footer}"
    full = f"{content.rstrip()}{footer_block}"
    if len(full) <= max_chars:
        return full

    suffix = f"{_TRUNCATION_MARKER}\n\n{footer}"
    if max_chars >= len(suffix):
        budget = max_chars - len(suffix)
        prefix = content[:budget].rstrip()
        candidate = f"{prefix}{suffix}" if prefix else suffix.lstrip("\n")
        return candidate[:max_chars]

    if max_chars >= len(footer):
        return footer[:max_chars]

    return full[:max_chars]


def build_pr_handoff_body(request: PrHandoffRequest) -> PrHandoffDraft:
    """Build a deterministic PR title and bounded Markdown handoff body."""
    normalized_files = tuple(
        sorted(
            {
                _validate_rel_path(path, "changed_files entry")
                for path in request.changed_files
            }
        )
    )
    pr_title = _format_pr_title(request.task_id, request.title)

    sections: list[str] = [
        "\n".join(
            [
                "## Metadata",
                f"- **Task**: `{request.task_id}`",
                f"- **Branch**: `{request.branch}`",
                f"- **Base SHA**: `{request.base_sha}`",
                f"- **Head SHA**: `{request.head_sha}`",
            ]
        )
    ]

    grouped = _group_changed_files(normalized_files)
    file_lines: list[str] = ["## Changed Files"]
    if not normalized_files:
        file_lines.append("- _None_")
    else:
        for group_name in ("src/", "tests/", "docs/", "other"):
            items = grouped[group_name]
            if not items:
                continue
            file_lines.append(f"### `{group_name}`")
            for item in items:
                file_lines.append(f"- `{item}`")
    sections.append("\n".join(file_lines))

    cleaned_diff_stat = request.diff_stat.strip()
    if cleaned_diff_stat:
        sections.append(f"## Diff Stat\n```text\n{cleaned_diff_stat}\n```")

    if request.verify_passed is True:
        verify_status = "PASS"
    elif request.verify_passed is False:
        verify_status = "FAIL"
    else:
        verify_status = "NOT RUN"

    verify_lines: list[str] = [
        "## Verification",
        f"- **Status**: `{verify_status}`",
    ]
    if request.tests_run:
        verify_lines.append("- **Tests Run**:")
        for test_name in request.tests_run:
            verify_lines.append(f"  - `{test_name.strip()}`")
    cleaned_summary = request.verify_summary.strip()
    if cleaned_summary:
        verify_lines.append(f"- **Summary**:\n```text\n{cleaned_summary}\n```")
    sections.append("\n".join(verify_lines))

    if request.acceptance_criteria:
        ac_lines: list[str] = ["## Acceptance Criteria"]
        for raw_item in request.acceptance_criteria:
            cleaned_item = _CHECKBOX_PREFIX_RE.sub("", raw_item.strip()).strip()
            if cleaned_item:
                ac_lines.append(f"- [ ] {cleaned_item}")
        if len(ac_lines) > 1:
            sections.append("\n".join(ac_lines))

    body_content = "\n\n".join(sections)
    bounded_body = _bound_body_with_footer(
        body_content,
        PR_HANDOFF_FOOTER,
        request.max_body_chars,
    )
    return PrHandoffDraft(
        title=pr_title,
        body=bounded_body,
        changed_files=normalized_files,
    )
