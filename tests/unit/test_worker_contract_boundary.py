"""AST boundary checks ensuring workers depend only on shared contracts."""

import ast
from pathlib import Path

from agent_workflow.contracts import (
    DispatchStatus as PackageDispatchStatus,
)
from agent_workflow.contracts import (
    WorkflowStatus as PackageWorkflowStatus,
)
from agent_workflow.contracts.workflow_states import DispatchStatus, WorkflowStatus
from agent_workflow.domain.states import (
    DispatchStatus as DomainDispatchStatus,
)
from agent_workflow.domain.states import (
    WorkflowStatus as DomainWorkflowStatus,
)

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "agent_workflow"


def test_domain_states_reexports_contract_enums() -> None:
    assert DomainWorkflowStatus is WorkflowStatus
    assert DomainDispatchStatus is DispatchStatus
    assert PackageWorkflowStatus is WorkflowStatus
    assert PackageDispatchStatus is DispatchStatus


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


def _status_magic_string_violations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    enum_values = {
        "DRAFT",
        "QUEUED",
        "READY",
        "IN_PROGRESS",
        "BLOCKED",
        "READY_IN_REVIEW",
        "IN_REVIEW",
        "CHANGES_REQUESTED",
        "APPROVED",
        "ESCALATED",
        "MERGED",
        "CANCELLED",
        "ACTIVE",
        "PRE_PUBLISH_BLOCKED",
        "DONE",
        "ACKNOWLEDGED",
    }
    violations: list[str] = []

    def is_status(node: ast.expr) -> bool:
        return (isinstance(node, ast.Name) and node.id == "status") or (
            isinstance(node, ast.Attribute) and node.attr == "status"
        )

    def is_magic(node: ast.expr) -> bool:
        if isinstance(node, ast.Constant):
            return isinstance(node.value, str) and node.value in enum_values
        if isinstance(node, (ast.Set, ast.Tuple, ast.List)):
            return any(is_magic(item) for item in node.elts)
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            if any(is_status(item) for item in operands) and any(
                is_magic(item) for item in operands
            ):
                violations.append(
                    f"line {node.lineno}: status comparison uses a magic string"
                )
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value
            if any(is_status(item) for item in targets) and is_magic(value):
                violations.append(
                    f"line {node.lineno}: status assignment uses a magic string"
                )
    return violations


def test_workers_do_not_compare_or_assign_status_magic_strings() -> None:
    workers_dir = SRC_ROOT / "workers"
    violations = [
        f"{path.relative_to(SRC_ROOT)}: {violation}"
        for path in sorted(workers_dir.rglob("*.py"))
        for violation in _status_magic_string_violations(path)
    ]
    assert violations == []
