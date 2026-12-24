"""AST boundary checks ensuring workers depend only on shared contracts."""

import ast
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "agent_workflow"


def _internal_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "agent_workflow" or alias.name.startswith(
                    "agent_workflow."
                ):
                    imports.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "agent_workflow" or node.module.startswith(
                "agent_workflow."
            ):
                imports.append(node.module)
    return imports


def _is_allowed(module: str, worker_prefix: str) -> bool:
    return (
        module == "agent_workflow.contracts"
        or module.startswith("agent_workflow.contracts.")
        or module == worker_prefix
        or module.startswith(f"{worker_prefix}.")
    )


def test_agent_runtime_imports_only_contracts_and_self() -> None:
    worker_dir = SRC_ROOT / "workers" / "agent_runtime"
    prefix = "agent_workflow.workers.agent_runtime"
    violations = [
        f"{path.relative_to(SRC_ROOT)}: {mod}"
        for path in sorted(worker_dir.rglob("*.py"))
        for mod in _internal_imports(path)
        if not _is_allowed(mod, prefix)
    ]
    assert violations == []


def test_trusted_git_imports_only_contracts_and_self() -> None:
    worker_dir = SRC_ROOT / "workers" / "trusted_git"
    prefix = "agent_workflow.workers.trusted_git"
    violations = [
        f"{path.relative_to(SRC_ROOT)}: {mod}"
        for path in sorted(worker_dir.rglob("*.py"))
        for mod in _internal_imports(path)
        if not _is_allowed(mod, prefix)
    ]
    assert violations == []


def test_contracts_do_not_import_host_layers() -> None:
    contracts_dir = SRC_ROOT / "contracts"
    violations = [
        f"{path.relative_to(SRC_ROOT)}: {mod}"
        for path in sorted(contracts_dir.rglob("*.py"))
        for mod in _internal_imports(path)
        if not (
            mod == "agent_workflow.contracts"
            or mod.startswith("agent_workflow.contracts.")
        )
    ]
    assert violations == []
