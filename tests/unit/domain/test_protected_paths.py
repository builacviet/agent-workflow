"""Unit tests for the single source of truth for protected paths."""

from __future__ import annotations

import pytest

from agent_workflow.application.task import write_path_suggester
from agent_workflow.domain.protected_paths import (
    PROTECTED_EXACT_PATHS,
    PROTECTED_PREFIXES,
    find_protected_paths,
    is_protected_path,
)
from agent_workflow.infrastructure.review import bundle_builder


@pytest.mark.parametrize(
    "path",
    [
        "AGENTS.md",
        "./AGENTS.md",
        "architecture/policy.toml",
        "docs/architecture.md",
        "docs/tech-lead-review-policy.md",
        "pyproject.toml",
        "tests/conftest.py",
        ".github/workflows",
        ".github/workflows/v1-ci.yml",
        "alembic",
        "alembic/versions/001.py",
        "docs/roles/coder.md",
        "docs/conventions/engineering-standards.md",
        "tests/policy",
        "tests/policy/test_architecture_policy.py",
        "docker",
        "docker/agent-runtime.Dockerfile",
        "nginx/default.conf",
        "scripts/verify_local.py",
        "src/agent_workflow/workers/trusted_git/publish.py",
        "src/agent_workflow/contracts/payload.py",
        "compose.yaml",
        "compose.override.yaml",
        "compose.prod.yaml",
        "docs\\roles\\tech-lead.md",
    ],
)
def test_is_protected_path_matches_all_canonical_paths(path: str) -> None:
    assert is_protected_path(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "",
        "   ",
        "README.md",
        "src/agent_workflow/domain/states.py",
        "src/agent_workflow/application/task/write_path_suggester.py",
        "tests/unit/domain/test_protected_paths.py",
        "tests/unit/test_security_boundary.py",
        "tests/e2e/test_pg_controller_once_e2e.py",
        "docs/guides/local-worktrees.md",
        "src/compose.yaml",
    ],
)
def test_is_protected_path_allows_non_protected_paths(path: str) -> None:
    assert is_protected_path(path) is False


def test_find_protected_paths_returns_sorted_unique_matches() -> None:
    result = find_protected_paths(
        [
            "src/agent_workflow/domain/states.py",
            "pyproject.toml",
            "AGENTS.md",
            "pyproject.toml",
            "tests/policy/test_test_layout.py",
        ]
    )
    assert result == (
        "AGENTS.md",
        "pyproject.toml",
        "tests/policy/test_test_layout.py",
    )


def test_suggester_and_bundle_builder_share_single_source_of_truth() -> None:
    assert write_path_suggester.is_protected_path is is_protected_path
    assert bundle_builder.is_protected_path is is_protected_path
    assert bundle_builder.PROTECTED_EXACT_PATHS is PROTECTED_EXACT_PATHS
    assert bundle_builder.PROTECTED_PREFIXES is PROTECTED_PREFIXES
