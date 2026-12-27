"""Layer: Domain
Responsibility: Define the single source of truth for repository protected paths.
Dependencies: Python standard library only.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable

PROTECTED_EXACT_PATHS: frozenset[str] = frozenset(
    {
        "AGENTS.md",
        "architecture/policy.toml",
        "docs/architecture.md",
        "docs/tech-lead-review-policy.md",
        "pyproject.toml",
        "tests/conftest.py",
    }
)

PROTECTED_PREFIXES: tuple[str, ...] = (
    ".github/workflows/",
    "alembic/",
    "docs/roles/",
    "docs/conventions/",
    "tests/policy/",
    "docker/",
    "nginx/",
    "scripts/",
    "src/agent_workflow/workers/trusted_git/",
    "src/agent_workflow/contracts/",
)

PROTECTED_GLOB_PATTERNS: tuple[str, ...] = ("compose*.yaml",)


def normalize_repo_path(path: str) -> str:
    """Normalize a repository-relative path for deterministic matching."""
    normalized = path.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.rstrip("/")


def is_protected_path(path: str) -> bool:
    """Return True when path matches any protected exact path, prefix, or glob."""
    normalized = normalize_repo_path(path)
    if not normalized:
        return False
    if normalized in PROTECTED_EXACT_PATHS:
        return True
    for prefix in PROTECTED_PREFIXES:
        bare_prefix = prefix.rstrip("/")
        if normalized == bare_prefix or normalized.startswith(prefix):
            return True
    return any(
        fnmatch.fnmatchcase(normalized, pattern) for pattern in PROTECTED_GLOB_PATTERNS
    )


def find_protected_paths(paths: Iterable[str]) -> tuple[str, ...]:
    """Return sorted unique protected paths from the given iterable."""
    return tuple(sorted({path for path in paths if is_protected_path(path)}))
