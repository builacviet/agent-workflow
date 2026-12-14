"""Layer: Infrastructure
Responsibility: Apply deterministic repository scope and protected-path checks.
Dependencies: Application evidence DTO and standard library.
"""

import fnmatch
from collections.abc import Sequence

from agent_workflow.application.review.deterministic_checks import DeterministicChecks

PROTECTED_EXACT_PATHS: frozenset[str] = frozenset(
    {
        "AGENTS.md",
        "architecture/policy.toml",
        "pyproject.toml",
        "docs/architecture.md",
        "docs/review-policy.md",
    }
)

PROTECTED_PREFIXES: tuple[str, ...] = (
    ".github/workflows/",
    "alembic/",
    "docs/roles/",
    "docs/conventions/",
)


def _normalize_repo_path(path: str) -> str:
    normalized = path.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def is_protected_path(path: str) -> bool:
    normalized = _normalize_repo_path(path)
    if normalized in PROTECTED_EXACT_PATHS:
        return True
    return any(normalized.startswith(prefix) for prefix in PROTECTED_PREFIXES)


def _matches_allowed_path(path: str, allowed_pattern: str) -> bool:
    normalized_path = _normalize_repo_path(path)
    pattern = _normalize_repo_path(allowed_pattern)
    if not pattern:
        return False
    if pattern.endswith("/**"):
        prefix = pattern[:-3].rstrip("/")
        return normalized_path == prefix or normalized_path.startswith(prefix + "/")
    if pattern.endswith("/"):
        return normalized_path.startswith(pattern)
    if any(token in pattern for token in ("*", "?", "[")):
        return fnmatch.fnmatch(normalized_path, pattern)
    return normalized_path == pattern or normalized_path.startswith(pattern + "/")


def compute_deterministic_checks(
    changed_files: Sequence[str],
    allowed_write_paths: Sequence[str],
) -> DeterministicChecks:
    """Compute changed files, scope violations, and protected paths deterministically."""
    normalized_changed = tuple(
        sorted({_normalize_repo_path(p) for p in changed_files if p.strip()})
    )
    violations = tuple(
        path
        for path in normalized_changed
        if not any(
            _matches_allowed_path(path, allowed) for allowed in allowed_write_paths
        )
    )
    protected = tuple(path for path in normalized_changed if is_protected_path(path))
    return DeterministicChecks(
        changed_files=normalized_changed,
        scope_violations=violations,
        protected_paths_touched=protected,
    )
