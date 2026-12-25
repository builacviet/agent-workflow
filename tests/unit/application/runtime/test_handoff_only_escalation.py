"""Unit tests for SH-04E-12 handoff-only escalation guard."""

from agent_workflow.application.runtime.services.agent_execution import (
    _is_handoff_only_path,
)


def test_is_handoff_only_path_matches_handoff_markdown() -> None:
    assert _is_handoff_only_path(".handoff/SH-04E-12.md", "SH-04E-12") is True
    assert _is_handoff_only_path("./.handoff/OTHER.md", "SH-04E-12") is True
    assert _is_handoff_only_path(r".handoff\SH-04E-12.md", "SH-04E-12") is True


def test_is_handoff_only_path_allows_real_code_or_tests() -> None:
    assert _is_handoff_only_path("src/agent_workflow/app.py", "SH-04E-12") is False
    assert _is_handoff_only_path("tests/unit/test_a.py", "SH-04E-12") is False
    assert _is_handoff_only_path("docs/README.md", "SH-04E-12") is False
    assert _is_handoff_only_path(".handoff/notes.txt", "SH-04E-12") is False
