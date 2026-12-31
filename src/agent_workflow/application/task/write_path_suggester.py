"""Layer: Application
Responsibility: Suggest task write and context paths from repository references.
Dependencies: Python standard library.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
from typing import Iterable

from agent_workflow.domain.protected_paths import is_protected_path

_IGNORED_BARE_NAMES = frozenset({"__init__.py", "conftest.py"})


def _module_path(value: str) -> str:
    normalized = value.replace("\\", "/").strip("/")
    if normalized.endswith(".py") or "/" in normalized or "." not in normalized:
        return normalized
    if normalized.startswith("src/"):
        return normalized
    return normalized.replace(".", "/") + ".py"


def _add_target_path(path: str, paths: set[str], modules: set[str]) -> None:
    paths.add(path)
    if path.endswith(".py"):
        stem = path[:-3]
        if stem.startswith("src/"):
            stem = stem[len("src/") :]
        modules.add(stem.replace("/", "."))
        if stem.startswith("agent_workflow."):
            modules.add(stem)


def _targets(
    raw_targets: Iterable[str], *, root: Path | None = None
) -> tuple[set[str], set[str]]:
    paths: set[str] = set()
    modules: set[str] = set()
    for raw in raw_targets:
        path = _module_path(raw)
        _add_target_path(path, paths, modules)
        if (
            root is not None
            and not path.endswith(".py")
            and (path == "src" or path.startswith("src/"))
        ):
            candidate_dir = root / path
            if candidate_dir.is_dir():
                for child in sorted(candidate_dir.rglob("*.py")):
                    if child.name == "__init__.py":
                        continue
                    rel = child.relative_to(root).as_posix()
                    _add_target_path(rel, paths, modules)
    return paths, modules


def _strings(tree: ast.AST) -> list[str]:
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def _module_matches(imported_name: str, target_modules: set[str]) -> bool:
    return any(
        imported_name == module or imported_name.startswith(module + ".")
        for module in target_modules
    )


def _references(
    path: Path,
    rel: str,
    target_paths: set[str],
    target_modules: set[str],
    target_names: set[str],
) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    except (OSError, SyntaxError, UnicodeError):
        return set()
    hits: set[str] = set()
    string_values = _strings(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(_module_matches(alias.name, target_modules) for alias in node.names):
                hits.add("reverse_import")
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if _module_matches(node.module, target_modules) or any(
                _module_matches(f"{node.module}.{alias.name}", target_modules)
                for alias in node.names
                if alias.name != "*"
            ):
                hits.add("reverse_import")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            if isinstance(owner, ast.Name) and owner.id in {
                "monkeypatch",
                "mocker",
                "patch",
            }:
                if node.args and any(
                    isinstance(arg, ast.Constant)
                    and isinstance(arg.value, str)
                    and any(module in arg.value for module in target_modules)
                    for arg in node.args
                ):
                    hits.add("monkeypatch_or_patch_target")
                if node.func.attr in {"setattr", "patch"} and len(node.args) >= 2:
                    target = node.args[1]
                    if (
                        isinstance(target, ast.Constant)
                        and isinstance(target.value, str)
                        and any(module in target.value for module in target_modules)
                    ):
                        hits.add("monkeypatch_or_patch_target")
    for value in string_values:
        normalized = value.replace("\\", "/")
        basename = normalized.rsplit("/", 1)[-1]
        qualified_path_match = "/" in normalized and any(
            target and target in normalized for target in target_paths
        )
        bare_name_match = "/" not in normalized and basename in target_names
        if qualified_path_match or bare_name_match:
            hits.add("direct_path_or_filename")
    return hits


def _is_covered_by(path: str, prefixes: Iterable[str]) -> bool:
    clean = path.replace("\\", "/").lstrip("./")
    for raw in prefixes:
        prefix = raw.replace("\\", "/").strip().lstrip("./").rstrip("/")
        if not prefix:
            continue
        if clean == prefix or clean.startswith(prefix + "/"):
            return True
    return False


def _suggest(
    root: Path,
    raw_targets: Iterable[str],
    *,
    scan_source: bool = True,
    scan_tests: bool = True,
) -> dict[str, object]:
    target_paths, target_modules = _targets(raw_targets, root=root)
    target_names = {
        Path(target).name
        for target in target_paths
        if target
        and Path(target).name not in _IGNORED_BARE_NAMES
        and Path(target).suffix != ""
        and (
            not (target.startswith("src/") and target.endswith(".py"))
            or target.startswith(("tests/", "scripts/"))
        )
    }
    groups: dict[str, list[dict[str, object]]] = {"source": [], "tests": []}
    scan_groups = (("src", "source", scan_source), ("tests", "tests", scan_tests))
    for subdir, group, enabled in scan_groups:
        if not enabled:
            continue
        base = root / subdir
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            reasons = _references(path, rel, target_paths, target_modules, target_names)
            if reasons:
                groups[group].append(
                    {
                        "path": rel,
                        "reasons": sorted(reasons),
                        "protected": is_protected_path(rel),
                    }
                )
    primary = [
        {"path": item, "protected": is_protected_path(item)}
        for item in sorted(target_paths)
    ]
    # Direct patch targets and explicit path references are the most actionable
    # test context. Keep the complete scan, but cap indirect source suggestions.
    reason_rank = {
        "monkeypatch_or_patch_target": 0,
        "direct_path_or_filename": 1,
        "reverse_import": 2,
    }
    for group in groups.values():
        group.sort(
            key=lambda item: (
                min(reason_rank[reason] for reason in item["reasons"]),
                item["path"],
            )
        )
    wiring_candidates = [
        item
        for item in groups["source"]
        if (
            (
                item["path"].startswith("src/agent_workflow/composition/")
                and item["path"].endswith("_deps.py")
            )
            or item["path"].endswith("/server.py")
            or "/repositories/" in item["path"]
        )
    ]
    wiring_paths = {item["path"] for item in wiring_candidates}
    source_limit = 20
    groups["source"] = [
        item for item in groups["source"] if item["path"] not in wiring_paths
    ][:source_limit]
    source_paths = [item["path"] for item in groups["source"]]
    test_paths = [item["path"] for item in groups["tests"]]
    return {
        "targets": sorted(target_paths),
        "suggested_allowed_write_paths": primary,
        "suggested_context_paths": {"source": source_paths, "tests": test_paths},
        # Keep wiring files distinct from read-only context so a task author
        # can explicitly add the cross-layer files that an implementation may edit.
        "suggested_wiring_paths": [
            {"path": item["path"], "reasons": item["reasons"]}
            for item in wiring_candidates
        ],
        "references": groups,
        "protected_paths_touched": sorted(
            {
                item["path"]
                for item in primary
                + wiring_candidates
                + groups["source"]
                + groups["tests"]
                if item["protected"]
            }
        ),
    }


def suggest(root: Path, raw_targets: Iterable[str]) -> dict[str, object]:
    return _suggest(root, raw_targets)


def task_warnings(
    root: Path,
    allowed_write_paths: Iterable[str],
    context_paths: Iterable[str],
    *,
    reference_paths: Iterable[str] = (),
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    supplied = set(allowed_write_paths) | set(context_paths)
    result = suggest(root, supplied | set(reference_paths))
    missing_source = tuple(
        path
        for path in result["suggested_context_paths"]["source"]
        if not _is_covered_by(path, supplied)
    )
    missing_tests = tuple(
        path
        for path in result["suggested_context_paths"]["tests"]
        if not _is_covered_by(path, supplied)
    )
    protected = tuple(result["protected_paths_touched"])
    return missing_source, missing_tests, protected


def compute_scope_digest(paths: Iterable[str]) -> str:
    """Compute a short, stateless, deterministic digest for a set of repo paths."""
    normalized = sorted(
        {
            clean
            for raw in paths
            if (clean := raw.replace("\\", "/").strip().lstrip("./").rstrip("/"))
        }
    )
    payload = "\n".join(normalized).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def auto_merge_non_protected_tests(
    root: Path,
    allowed_write_paths: tuple[str, ...],
    context_paths: tuple[str, ...],
    *,
    reference_paths: Iterable[str] = (),
) -> tuple[
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
]:
    """Auto-merge uncovered, non-protected referencing test files into allowed_write_paths.

    Only runs when allowed_write_paths already includes a tests/ scope entry, and
    only merges non-protected tests directly referenced from allowed_write_paths
    (never tests referenced solely from context_paths). Excludes tests/e2e/ and
    tests/policy/ by default unless allowed_write_paths explicitly declares tests/e2e.
    """
    missing_source, missing_tests, protected = task_warnings(
        root,
        allowed_write_paths,
        context_paths,
        reference_paths=reference_paths,
    )
    has_test_scope = any(
        p == "tests" or p.startswith("tests/") for p in allowed_write_paths
    )
    if not has_test_scope or not missing_tests:
        return (
            allowed_write_paths,
            (),
            missing_source,
            missing_tests,
            protected,
        )
    write_targets = set(allowed_write_paths) | set(reference_paths)
    # Source suggestions are already available from task_warnings. The second
    # pass only needs writable-path test references to distinguish them from
    # context-only tests.
    write_suggestions = _suggest(root, write_targets, scan_source=False)
    write_referenced_tests = set(write_suggestions["suggested_context_paths"]["tests"])
    has_e2e_scope = any(
        p == "tests/e2e" or p.startswith("tests/e2e/") for p in allowed_write_paths
    )
    auto_added = tuple(
        path
        for path in missing_tests
        if path in write_referenced_tests
        and not is_protected_path(path)
        and (has_e2e_scope or not path.startswith("tests/e2e/"))
        and not _is_covered_by(path, allowed_write_paths)
    )
    if not auto_added:
        return (
            allowed_write_paths,
            (),
            missing_source,
            missing_tests,
            protected,
        )
    merged_allowed = tuple((*allowed_write_paths, *auto_added))
    remaining_tests = tuple(path for path in missing_tests if path not in auto_added)
    return (
        merged_allowed,
        auto_added,
        missing_source,
        remaining_tests,
        protected,
    )
