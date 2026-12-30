"""Unit tests for domain task backlog validation and DAG cycle checks."""

import pytest

from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.task.backlog import (
    validate_authorization_contract,
    validate_branch,
    validate_depends_on,
    validate_no_dependency_cycle,
    validate_no_parent_cycle,
    validate_optional_base_sha,
    validate_parent_task_id,
    validate_phase_assignments,
    validate_priority,
    validate_repo_relative_paths,
)

REPO = "builacviet/agent-workflow"
BASE_SHA = "19acc287ffd3b98f3f8f040870750ddc30ae0ffa"


def test_repo_relative_paths_accept_valid_and_reject_traversal_or_absolute():
    assert validate_repo_relative_paths(
        ["src/agent_workflow/domain/states.py", "tests/test_a.py"],
        "allowed_write_paths",
    ) == ("src/agent_workflow/domain/states.py", "tests/test_a.py")

    for bad in (
        ["/etc/passwd"],
        ["\\windows\\system32"],
        ["../outside.py"],
        ["src/../../outside.py"],
        ["C:\\repo\\file.py"],
        [""],
    ):
        with pytest.raises(BusinessRuleError, match="repository-relative"):
            validate_repo_relative_paths(bad, "allowed_write_paths")

    with pytest.raises(BusinessRuleError, match="NUL"):
        validate_repo_relative_paths(["src/file\0.py"], "allowed_write_paths")


def test_repo_relative_paths_strip_trailing_slashes_and_deduplicate():
    assert validate_repo_relative_paths(
        [
            "src/agent_workflow/application/runtime/",
            "tests/unit/",
            "tests/unit",
        ],
        "allowed_write_paths",
    ) == ("src/agent_workflow/application/runtime", "tests/unit")

    with pytest.raises(BusinessRuleError, match="repository-relative"):
        validate_repo_relative_paths(["/"], "allowed_write_paths")


def test_allowed_write_paths_accept_bounded_prefixes_and_reject_broad_patterns():
    assert validate_repo_relative_paths(
        ["src/agent_workflow/interfaces/web_api/", "src/agent_workflow/composition"],
        "allowed_write_paths",
    ) == (
        "src/agent_workflow/interfaces/web_api",
        "src/agent_workflow/composition",
    )
    for broad in (".", "src", "*", "src/**", "src/agent_workflow/*"):
        with pytest.raises(BusinessRuleError):
            validate_repo_relative_paths([broad], "allowed_write_paths")


def test_priority_rejects_bool_and_non_int():
    assert validate_priority(10) == 10
    with pytest.raises(BusinessRuleError, match="integer"):
        validate_priority(True)  # type: ignore[arg-type]
    with pytest.raises(BusinessRuleError, match="integer"):
        validate_priority("100")  # type: ignore[arg-type]


def test_optional_branch_and_base_sha():
    assert validate_branch(None) is None
    assert validate_optional_base_sha(None) is None
    assert validate_branch("codex/sh-01") == "codex/sh-01"
    assert validate_optional_base_sha(BASE_SHA) == BASE_SHA

    with pytest.raises(BusinessRuleError):
        validate_branch("bad branch")
    with pytest.raises(BusinessRuleError):
        validate_optional_base_sha("NOT-A-VALID-SHA")


def test_self_parent_and_self_dependency_rejected():
    with pytest.raises(BusinessRuleError, match="own parent"):
        validate_parent_task_id("SH-01", "SH-01")
    with pytest.raises(BusinessRuleError, match="depend on itself"):
        validate_depends_on("SH-01", ["SH-01"])
    assert validate_depends_on("SH-02", ["SH-01", "SH-01"]) == ("SH-01",)


def test_parent_dag_cycle_detection():
    links = {"A": None, "B": "A", "C": "B"}
    validate_no_parent_cycle("D", "C", links)
    with pytest.raises(BusinessRuleError, match="cycle"):
        validate_no_parent_cycle("A", "C", links)


def test_dependency_dag_cycle_detection():
    edges = {"B": ("A",), "C": ("B",)}
    validate_no_dependency_cycle("D", ("C",), edges)
    with pytest.raises(BusinessRuleError, match="cycle"):
        validate_no_dependency_cycle("A", ("C",), edges)


def test_authorization_contract_requires_branch_base_sha_ac_dod_context_paths():
    spec = validate_authorization_contract(
        task_id="SH-01",
        title="Backlog",
        description="Desc",
        acceptance_criteria=("AC-01",),
        definition_of_done="All checks pass",
        repository=REPO,
        branch="codex/sh-01",
        base_sha=BASE_SHA,
        requested_effort="medium",
        risk_level="medium",
        require_verified_effort=True,
        context_paths=("src/agent_workflow/domain/states.py",),
    )
    assert spec.task_id == "SH-01"

    with pytest.raises(BusinessRuleError, match="branch and base_sha"):
        validate_authorization_contract(
            task_id="SH-01",
            title="Backlog",
            description="Desc",
            acceptance_criteria=("AC-01",),
            definition_of_done="All checks pass",
            repository=REPO,
            branch=None,
            base_sha=BASE_SHA,
            requested_effort="medium",
            risk_level="medium",
            require_verified_effort=True,
            context_paths=("src/agent_workflow/domain/states.py",),
        )


def test_phase_key_enforces_strict_name_dot_name():
    valid = validate_phase_assignments(
        {"dev.code": {"agent": "codex-dev"}, "dev-1.code-2": {"agent": "codex-dev"}}
    )
    assert set(valid) == {"dev.code", "dev-1.code-2"}

    for bad_key in ("dev-.code", "dev.code-", "dev--1.code", "dev.code--2", "dev"):
        with pytest.raises(BusinessRuleError, match="phase_assignments key"):
            validate_phase_assignments({bad_key: {"agent": "codex-dev"}})
