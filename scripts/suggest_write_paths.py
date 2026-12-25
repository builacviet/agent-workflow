"""Suggest task paths by finding Python references across source and tests.

Layer: Interfaces/CLI
Responsibility: Scan repository Python ASTs for reverse dependencies and path references.
Dependencies: Python standard library.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
from typing import Iterable

PROTECTED_PARTS = {
    "AGENTS.md",
    "architecture/policy.toml",
    "docs/architecture.md",
    "docs/tech-lead-review-policy.md",
    "pyproject.toml",
    ".github/workflows",
    "alembic",
}
PROTECTED_PREFIXES = ("docs/roles/", "docs/conventions/")


def _module_path(value: str) -> str:
    normalized = value.replace("\\", "/").strip("/")
    if normalized.endswith(".py") or "/" in normalized or "." not in normalized:
        return normalized
    if normalized.startswith("src/"):
        return normalized
    return normalized.replace(".", "/") + ".py"


def _targets(raw_targets: Iterable[str]) -> tuple[set[str], set[str]]:
    paths: set[str] = set()
    modules: set[str] = set()
    for raw in raw_targets:
        path = _module_path(raw)
        paths.add(path)
        if path.endswith(".py"):
            stem = path[:-3]
            for prefix in ("src/",):
                if stem.startswith(prefix):
                    stem = stem[len(prefix) :]
            modules.add(stem.replace("/", "."))
            if stem.startswith("agent_workflow."):
                modules.add(stem)
    return paths, modules


def _strings(tree: ast.AST) -> list[str]:
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def _references(
    path: Path, rel: str, target_paths: set[str], target_modules: set[str]
) -> set[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    except (OSError, SyntaxError, UnicodeError):
        return set()
    hits: set[str] = set()
    string_values = _strings(tree)
    for node in ast.walk(tree):
        imported: str | None = None
        if isinstance(node, ast.Import):
            imported = " ".join(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported = node.module or ""
            if node.level:
                imported = "." * node.level + imported
        if imported and any(
            module in imported or imported in module for module in target_modules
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
        if any(
            target
            and (target in normalized or Path(target).name == Path(normalized).name)
            for target in target_paths
        ):
            hits.add("direct_path_or_filename")
    return hits


def _is_protected(path: str) -> bool:
    clean = path.lstrip("./")
    return (
        clean in PROTECTED_PARTS
        or any(clean.startswith(prefix) for prefix in PROTECTED_PREFIXES)
        or any(clean.startswith(prefix + "/") for prefix in PROTECTED_PARTS)
    )


def suggest(root: Path, raw_targets: list[str]) -> dict[str, object]:
    target_paths, target_modules = _targets(raw_targets)
    groups: dict[str, list[dict[str, object]]] = {"source": [], "tests": []}
    for subdir, group in (("src", "source"), ("tests", "tests")):
        base = root / subdir
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            reasons = _references(path, rel, target_paths, target_modules)
            if reasons:
                groups[group].append(
                    {
                        "path": rel,
                        "reasons": sorted(reasons),
                        "protected": _is_protected(rel),
                    }
                )
    primary = [
        {"path": item, "protected": _is_protected(item)}
        for item in sorted(target_paths)
    ]
    source_paths = [item["path"] for item in groups["source"]]
    test_paths = [item["path"] for item in groups["tests"]]
    return {
        "targets": sorted(target_paths),
        "suggested_allowed_write_paths": primary,
        "suggested_context_paths": {"source": source_paths, "tests": test_paths},
        "references": groups,
        "protected_paths_touched": sorted(
            {
                item["path"]
                for item in primary + groups["source"] + groups["tests"]
                if item["protected"]
            }
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "targets", nargs="+", help="Repository-relative path or dotted Python module"
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="Repository root (default: current directory)",
    )
    parser.add_argument("--format", choices=("json", "text"), default="json")
    args = parser.parse_args()
    root = args.root.resolve()
    result = suggest(root, args.targets)
    if args.format == "json":
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print("Suggested allowed_write_paths:")
        for item in result["suggested_allowed_write_paths"]:
            print(f"  {item['path']}" + (" [PROTECTED]" if item["protected"] else ""))
        print("Suggested context paths (source):")
        for item in result["suggested_context_paths"]["source"]:
            print(f"  {item}")
        print("Suggested context paths (tests):")
        for item in result["suggested_context_paths"]["tests"]:
            print(f"  {item}")
        if result["protected_paths_touched"]:
            print(
                "Protected paths touched: "
                + ", ".join(result["protected_paths_touched"])
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
