"""Gate test enforcing the organized tests/ directory layout."""

from __future__ import annotations

from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parents[1]
ALLOWED_ROOT_FILES = frozenset({"conftest.py"})


def test_tests_root_only_contains_conftest() -> None:
    """Keep tests/ root free of flat test_* or helper Python modules."""
    root_files = sorted(path.name for path in TESTS_ROOT.iterdir() if path.is_file())
    assert root_files == sorted(ALLOWED_ROOT_FILES), (
        f"Unexpected files at tests/ root: {root_files}; "
        "place tests under tests/unit/, tests/integration/, tests/e2e/, "
        "or tests/policy/, and shared fixtures under tests/fixtures/."
    )
