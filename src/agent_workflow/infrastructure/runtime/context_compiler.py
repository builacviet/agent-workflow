"""Layer: Infrastructure
Responsibility: Compile deterministic, bounded pre-dispatch worker context briefs via Python AST.
Dependencies: Application context brief contracts, review protected-path constants,
runtime symlink guards and Python standard library AST/filesystem APIs.
"""

from __future__ import annotations

import ast
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path, PurePosixPath

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.application.runtime.context_brief import (
    FileBrief,
    SymbolSignature,
    WorkerBrief,
)
from agent_workflow.application.runtime.isolated_test import matches_stem_boundary
from agent_workflow.infrastructure.review.bundle_builder import (
    PROTECTED_EXACT_PATHS,
    PROTECTED_PREFIXES,
)
from agent_workflow.infrastructure.runtime.worker_config import is_linked

DEFAULT_MAX_BRIEF_BYTES = 16_384
DEFAULT_MAX_SCAN_FILES = 500
DEFAULT_MAX_CALLERS_PER_FILE = 20
DEFAULT_MAX_TEST_PATHS = 30
DEFAULT_MAX_FILE_BYTES = 512 * 1024
MAX_SIGNATURE_CHARS = 160
WORKER_BRIEF_FILENAME = "worker_brief.json"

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

CANONICAL_PROTECTED_PATHS: tuple[str, ...] = tuple(
    sorted((*PROTECTED_EXACT_PATHS, *PROTECTED_PREFIXES))
)


def _validate_directory(path: Path, label: str) -> Path:
    if not isinstance(path, Path):
        raise RuntimeContractError(f"{label} must be a Path")
    if not path.exists() or is_linked(path) or not path.is_dir():
        raise RuntimeContractError(f"{label} missing, non-directory, or linked")
    return path.resolve(strict=True)


def _normalize_relative_path(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise RuntimeContractError("invalid empty context path")
    normalized = raw.replace("\\", "/").strip()
    while normalized.startswith("./"):
        normalized = normalized[2:]
    pure = PurePosixPath(normalized)
    if (
        not normalized
        or pure.is_absolute()
        or ":" in normalized
        or any(part in {"", ".", ".."} for part in normalized.split("/"))
    ):
        raise RuntimeContractError(f"unsafe context path: {raw!r}")
    return pure.as_posix()


def _resolve_contained_path(resolved_root: Path, rel_path: str) -> Path:
    candidate = resolved_root / rel_path
    current = resolved_root
    for part in PurePosixPath(rel_path).parts:
        current = current / part
        if current.exists() and is_linked(current):
            raise RuntimeContractError(f"linked path rejected: {rel_path}")
    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(resolved_root):
        raise RuntimeContractError(f"context path escapes source_root: {rel_path}")
    return candidate


def _truncate_text(text: str, limit: int = MAX_SIGNATURE_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def _format_arg(arg: ast.arg, has_default: bool) -> str:
    rendered = arg.arg
    if arg.annotation is not None:
        rendered += f": {ast.unparse(arg.annotation)}"
    if has_default:
        rendered += " = ..."
    return rendered


def _format_function_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = node.args
    parts: list[str] = []

    positional = list(args.posonlyargs) + list(args.args)
    default_offset = len(positional) - len(args.defaults)
    for index, arg in enumerate(positional):
        has_default = index >= default_offset
        parts.append(_format_arg(arg, has_default))
        if args.posonlyargs and index == len(args.posonlyargs) - 1:
            parts.append("/")

    if args.vararg is not None:
        parts.append("*" + _format_arg(args.vararg, False))
    elif args.kwonlyargs:
        parts.append("*")

    for kwarg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True):
        parts.append(_format_arg(kwarg, default is not None))

    if args.kwarg is not None:
        parts.append("**" + _format_arg(args.kwarg, False))

    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    signature = f"{prefix} {node.name}({', '.join(parts)})"
    if node.returns is not None:
        signature += f" -> {ast.unparse(node.returns)}"
    return _truncate_text(signature)


def _format_class_signature(node: ast.ClassDef) -> str:
    if node.bases:
        bases = ", ".join(ast.unparse(base) for base in node.bases)
        return _truncate_text(f"class {node.name}({bases})")
    return f"class {node.name}"


def _extract_python_symbols(
    path: Path, max_file_bytes: int
) -> tuple[SymbolSignature, ...]:
    try:
        if path.stat().st_size > max_file_bytes:
            return ()
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        return ()

    symbols: list[SymbolSignature] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            symbols.append(
                SymbolSignature(
                    kind="class",
                    name=node.name,
                    signature=_format_class_signature(node),
                    line=node.lineno,
                )
            )
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbols.append(
                        SymbolSignature(
                            kind="method",
                            name=f"{node.name}.{item.name}",
                            signature=_format_function_signature(item),
                            line=item.lineno,
                        )
                    )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(
                SymbolSignature(
                    kind="function",
                    name=node.name,
                    signature=_format_function_signature(node),
                    line=node.lineno,
                )
            )
    return tuple(symbols)


def _module_name_for_path(rel_path: str) -> str | None:
    pure = PurePosixPath(rel_path)
    if pure.suffix != ".py":
        return None
    parts = list(pure.with_suffix("").parts)
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts) if parts else None


def _extract_imported_modules(
    path: Path, rel_path: str, max_file_bytes: int
) -> set[str]:
    try:
        if path.stat().st_size > max_file_bytes:
            return set()
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
        return set()

    current_module = _module_name_for_path(rel_path) or ""
    is_package_init = PurePosixPath(rel_path).name == "__init__.py"
    package_parts = (
        current_module.split(".")
        if is_package_init and current_module
        else current_module.split(".")[:-1]
    )

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name:
                    imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level > 0:
                up = node.level - 1
                if up <= len(package_parts):
                    prefix = package_parts[: len(package_parts) - up]
                    base = ".".join([*prefix, *([base] if base else [])])
                else:
                    base = ""
            if base:
                imported.add(base)
            for alias in node.names:
                if alias.name and alias.name != "*":
                    imported.add(f"{base}.{alias.name}" if base else alias.name)
    return imported


def _iter_bounded_python_files(
    resolved_root: Path,
    subdirs: Sequence[str],
    max_scan_files: int,
) -> list[tuple[str, Path]]:
    collected: list[tuple[str, Path]] = []
    for subdir in subdirs:
        base = resolved_root / subdir
        if not base.exists() or is_linked(base) or not base.is_dir():
            continue
        for current_dir, dirs, files in os.walk(base, followlinks=False):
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
                if not filename.endswith(".py"):
                    continue
                file_path = Path(current_dir) / filename
                if is_linked(file_path):
                    continue
                rel_path = file_path.relative_to(resolved_root).as_posix()
                collected.append((rel_path, file_path))
                if len(collected) >= max_scan_files:
                    return collected
    return collected


def _str_tuple(value: object) -> tuple[str, ...]:
    if isinstance(value, (list, tuple)):
        return tuple(
            str(item) for item in value if isinstance(item, str) and item.strip()
        )
    return ()


def _findings_tuple(value: object) -> tuple[dict[str, object], ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    findings: list[dict[str, object]] = []
    for item in value:
        if isinstance(item, Mapping):
            findings.append({str(k): v for k, v in item.items()})
    return tuple(findings)


def _brief_byte_size(brief: WorkerBrief) -> int:
    return len(brief.to_json().encode("utf-8"))


def _enforce_size_bound(brief: WorkerBrief, max_brief_bytes: int) -> WorkerBrief:
    if _brief_byte_size(brief) <= max_brief_bytes:
        return brief

    current = replace(brief, truncated=True)

    # Phase 1: progressively trim direct_callers on each FileBrief.
    max_callers = max(
        (len(item.direct_callers) for item in current.context_files), default=0
    )
    while max_callers > 0 and _brief_byte_size(current) > max_brief_bytes:
        next_limit = max_callers // 2
        current = replace(
            current,
            context_files=tuple(
                replace(item, direct_callers=item.direct_callers[:next_limit])
                for item in current.context_files
            ),
        )
        max_callers = next_limit

    if _brief_byte_size(current) <= max_brief_bytes:
        return current

    # Phase 2: progressively trim symbols on each FileBrief.
    max_symbols = max((len(item.symbols) for item in current.context_files), default=0)
    while max_symbols > 0 and _brief_byte_size(current) > max_brief_bytes:
        next_limit = max_symbols // 2
        current = replace(
            current,
            context_files=tuple(
                replace(item, symbols=item.symbols[:next_limit])
                for item in current.context_files
            ),
        )
        max_symbols = next_limit

    if _brief_byte_size(current) <= max_brief_bytes:
        return current

    # Phase 3: trim context_files from the tail while preserving all contract fields.
    remaining = list(current.context_files)
    while remaining and _brief_byte_size(current) > max_brief_bytes:
        remaining.pop()
        current = replace(current, context_files=tuple(remaining))

    return current


def _atomic_write_json(resolved_stage: Path, filename: str, payload: str) -> Path:
    target = resolved_stage / filename
    if target.exists() and is_linked(target):
        raise RuntimeContractError(f"linked target rejected: {filename}")
    if not target.resolve(strict=False).is_relative_to(resolved_stage):
        raise RuntimeContractError(f"target escapes stage_dir: {filename}")

    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=resolved_stage,
            prefix=f".{filename}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return target


class AstWorkerContextCompiler:
    """Pure-Python AST pre-dispatch context compiler (zero LLM tokens)."""

    def __init__(
        self,
        *,
        max_brief_bytes: int = DEFAULT_MAX_BRIEF_BYTES,
        max_scan_files: int = DEFAULT_MAX_SCAN_FILES,
        max_callers_per_file: int = DEFAULT_MAX_CALLERS_PER_FILE,
        max_test_paths: int = DEFAULT_MAX_TEST_PATHS,
        max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    ) -> None:
        if max_brief_bytes <= 0 or max_scan_files <= 0 or max_file_bytes <= 0:
            raise ValueError("context compiler bounds must be positive integers")
        self._max_brief_bytes = max_brief_bytes
        self._max_scan_files = max_scan_files
        self._max_callers_per_file = max(0, max_callers_per_file)
        self._max_test_paths = max(0, max_test_paths)
        self._max_file_bytes = max_file_bytes

    def compile_and_stage(
        self,
        source_root: Path,
        stage_dir: Path,
        assignment: Mapping[str, object],
        write_paths: Sequence[str],
    ) -> tuple[Path, WorkerBrief]:
        if not isinstance(assignment, Mapping):
            raise RuntimeContractError("assignment must be a mapping")
        resolved_source = _validate_directory(source_root, "source_root")
        resolved_stage = _validate_directory(stage_dir, "stage_dir")

        raw_context_paths = assignment.get("context_paths", ())
        normalized_context_paths: list[str] = []
        seen_context: set[str] = set()
        if isinstance(raw_context_paths, (list, tuple)):
            for raw_path in raw_context_paths:
                norm = _normalize_relative_path(str(raw_path))
                if norm not in seen_context:
                    seen_context.add(norm)
                    normalized_context_paths.append(norm)

        target_modules: dict[str, str] = {}
        context_stems: set[str] = set()
        for rel_path in normalized_context_paths:
            mod_name = _module_name_for_path(rel_path)
            if mod_name:
                target_modules[rel_path] = mod_name
            pure = PurePosixPath(rel_path)
            if pure.suffix == ".py" and pure.stem and pure.stem != "__init__":
                context_stems.add(pure.stem.casefold())

        callers_by_context: dict[str, list[str]] = {
            rel_path: [] for rel_path in normalized_context_paths
        }
        mapped_tests: set[str] = set()

        if normalized_context_paths:
            scanned_files = _iter_bounded_python_files(
                resolved_source, ("src", "tests"), self._max_scan_files
            )
            for scanned_rel, scanned_path in scanned_files:
                is_test_file = scanned_rel.startswith("tests/")
                if is_test_file and context_stems:
                    filename_lower = PurePosixPath(scanned_rel).name.casefold()
                    if any(
                        matches_stem_boundary(filename_lower, stem)
                        for stem in context_stems
                    ):
                        mapped_tests.add(scanned_rel)

                if not target_modules:
                    continue
                imported = _extract_imported_modules(
                    scanned_path, scanned_rel, self._max_file_bytes
                )
                if not imported:
                    continue
                for context_rel, target_mod in target_modules.items():
                    if scanned_rel == context_rel:
                        continue
                    if any(
                        mod == target_mod or mod.startswith(target_mod + ".")
                        for mod in imported
                    ):
                        if (
                            len(callers_by_context[context_rel])
                            < self._max_callers_per_file
                        ):
                            callers_by_context[context_rel].append(scanned_rel)
                        if is_test_file:
                            mapped_tests.add(scanned_rel)

        context_briefs: list[FileBrief] = []
        for rel_path in normalized_context_paths:
            candidate = _resolve_contained_path(resolved_source, rel_path)
            exists = candidate.exists()
            symbols: tuple[SymbolSignature, ...] = ()
            if exists and candidate.is_file() and candidate.suffix == ".py":
                symbols = _extract_python_symbols(candidate, self._max_file_bytes)
            context_briefs.append(
                FileBrief(
                    path=rel_path,
                    exists=exists,
                    symbols=symbols,
                    direct_callers=tuple(sorted(callers_by_context[rel_path])),
                )
            )

        raw_round = assignment.get("review_round", 1)
        review_round = raw_round if isinstance(raw_round, int) else 1
        normalized_write_paths = tuple(
            str(path).replace("\\", "/").strip()
            for path in write_paths
            if isinstance(path, str) and path.strip()
        )

        brief = WorkerBrief(
            task_id=str(assignment.get("task_id", "")),
            title=str(assignment.get("title", "")),
            repository=str(assignment.get("repository", "")),
            branch=str(assignment.get("branch", "")),
            base_sha=str(assignment.get("base_sha", "")),
            review_round=review_round,
            acceptance_criteria=_str_tuple(assignment.get("acceptance_criteria")),
            definition_of_done=_str_tuple(assignment.get("definition_of_done")),
            allowed_write_paths=normalized_write_paths,
            protected_paths=CANONICAL_PROTECTED_PATHS,
            context_files=tuple(context_briefs),
            mapped_test_paths=tuple(sorted(mapped_tests)[: self._max_test_paths]),
            unresolved_findings=_findings_tuple(assignment.get("unresolved_findings")),
            truncated=False,
        )
        bounded_brief = _enforce_size_bound(brief, self._max_brief_bytes)
        staged_path = _atomic_write_json(
            resolved_stage, WORKER_BRIEF_FILENAME, bounded_brief.to_json()
        )
        return staged_path, bounded_brief
