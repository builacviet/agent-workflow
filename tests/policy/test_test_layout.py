"""Gate test enforcing the organized tests/ directory layout."""

from __future__ import annotations

import re
from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parents[1]
ALLOWED_ROOT_FILES = frozenset({"conftest.py"})
ALLOWED_TOP_DIRS = frozenset({"policy", "unit", "integration", "e2e", "fixtures"})
ALLOWED_UNIT_LAYERS = frozenset(
    {
        "domain",
        "application",
        "infrastructure",
        "composition",
        "interfaces",
        "workers",
        "contracts",
        "notifications",
        "observability",
        "scripts",
    }
)
TASK_ID_FILENAME_RE = re.compile(r"^test_(?:sh|r1_)", re.IGNORECASE)


def test_tests_root_only_contains_conftest() -> None:
    """Keep tests/ root free of flat test_* or helper Python modules."""
    root_files = sorted(path.name for path in TESTS_ROOT.iterdir() if path.is_file())
    assert root_files == sorted(ALLOWED_ROOT_FILES), (
        f"Unexpected files at tests/ root: {root_files}; "
        "place tests under tests/unit/<layer>/, tests/integration/, tests/e2e/, "
        "or tests/policy/, and shared fixtures under tests/fixtures/."
    )


def test_tests_top_level_directories_are_bounded() -> None:
    """Only allow approved top-level directories under tests/."""
    top_dirs = sorted(
        path.name
        for path in TESTS_ROOT.iterdir()
        if path.is_dir() and path.name != "__pycache__"
    )
    unexpected = [name for name in top_dirs if name not in ALLOWED_TOP_DIRS]
    assert not unexpected, (
        f"Unexpected top-level directories under tests/: {unexpected}; "
        f"allowed directories are {sorted(ALLOWED_TOP_DIRS)}."
    )


def test_no_flat_tests_under_tests_unit() -> None:
    """Require all unit tests to live under a valid layer subdirectory."""
    unit_dir = TESTS_ROOT / "unit"
    flat_files = sorted(
        path.name
        for path in unit_dir.iterdir()
        if path.is_file() and path.name != "__init__.py"
    )
    assert not flat_files, (
        f"Flat files are not allowed directly under tests/unit/: {flat_files}; "
        f"move them into a layer subdir under {sorted(ALLOWED_UNIT_LAYERS)}."
    )
    unit_subdirs = sorted(
        path.name
        for path in unit_dir.iterdir()
        if path.is_dir() and path.name != "__pycache__"
    )
    invalid_layers = [name for name in unit_subdirs if name not in ALLOWED_UNIT_LAYERS]
    assert not invalid_layers, (
        f"Invalid layer subdirectories under tests/unit/: {invalid_layers}; "
        f"allowed layers are {sorted(ALLOWED_UNIT_LAYERS)}."
    )


def test_no_task_id_test_filenames() -> None:
    """Ban task-ID prefixes (test_sh*, test_r1_*) in test filenames."""
    offending = sorted(
        path.relative_to(TESTS_ROOT).as_posix()
        for path in TESTS_ROOT.rglob("*.py")
        if TASK_ID_FILENAME_RE.match(path.name)
    )
    assert not offending, (
        f"Task-ID test filenames are banned: {offending}; "
        "use behavior- or module-based filenames instead."
    )
