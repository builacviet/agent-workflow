"""Unit tests for Application isolated_test DTOs, compactor, fingerprint, and loop breaker."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_workflow.application.runtime.isolated_test import (
    ErrorLoopBreaker,
    VerificationProfile,
    VerificationRequest,
    VerificationResult,
    compact_traceback,
    compute_error_fingerprint,
    is_valid_test_node_id,
    is_valid_test_target,
    is_valid_test_target_relpath,
)


def test_verification_profile_defaults_and_validation() -> None:
    profile = VerificationProfile()
    assert profile.name == "python"
    assert profile.auto_fix_lint is True
    assert profile.architecture_test_path == "tests/policy/test_architecture_policy.py"
    assert profile.max_test_files == 15
    assert profile.max_output_chars == 3000
    assert profile.max_failures == 10
    assert profile.timeout_seconds == 120

    with pytest.raises(ValueError):
        VerificationProfile(name="  ")
    with pytest.raises(ValueError):
        VerificationProfile(max_test_files=0)
    with pytest.raises(ValueError):
        VerificationProfile(max_output_chars=-1)
    with pytest.raises(ValueError):
        VerificationProfile(max_failures=True)  # type: ignore[arg-type]


def test_verification_result_serialization() -> None:
    req = VerificationRequest(
        source_root=Path("."),
        changed_files=("src/agent_workflow/a.py",),
    )
    assert req.allow_protected is False
    assert req.profile == VerificationProfile()

    res = VerificationResult(
        passed=False,
        stage_failed="test",
        exit_code=1,
        compact_output="FAILED tests/test_a.py::test_one",
        error_fingerprint="a" * 64,
        tests_run=("tests/test_a.py",),
        scope_violations=(),
        protected_paths_touched=(),
    )
    payload = json.loads(res.to_json())
    assert payload["passed"] is False
    assert payload["stage_failed"] == "test"
    assert payload["tests_run"] == ["tests/test_a.py"]


def test_compact_traceback_strips_warnings_and_site_packages_and_caps_failures() -> (
    None
):
    raw = """
================================== FAILURES ===================================
_______________________________ test_failure_1 ________________________________
tests/test_sample.py:10: in test_failure_1
    assert compute(1) == 2
/usr/lib/python3.12/site-packages/pluggy/_callers.py:103: in _multicall
    res = hook_impl.function(*args)
src/agent_workflow/sample.py:22: AssertionError
E   AssertionError: assert 1 == 2
_______________________________ test_failure_2 ________________________________
tests/test_sample.py:20: in test_failure_2
    assert compute(2) == 4
E   AssertionError: assert 3 == 4
_______________________________ test_failure_3 ________________________________
tests/test_sample.py:30: in test_failure_3
    assert compute(3) == 6
E   AssertionError: assert 5 == 6
============================== warnings summary ===============================
tests/test_sample.py:1
  /venv/lib/site-packages/foo.py:12: DeprecationWarning: noisy warning
-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
=========================== short test summary info ===========================
FAILED tests/test_sample.py::test_failure_1 - AssertionError: assert 1 == 2
FAILED tests/test_sample.py::test_failure_2 - AssertionError: assert 3 == 4
FAILED tests/test_sample.py::test_failure_3 - AssertionError: assert 5 == 6
======================== 3 failed, 1 warning in 0.42s =========================
"""
    compacted = compact_traceback(raw, max_chars=3000, max_failures=2)
    assert len(compacted) <= 3000
    assert "FAILED tests/test_sample.py::test_failure_1" in compacted
    assert "FAILED tests/test_sample.py::test_failure_2" in compacted
    assert "FAILED tests/test_sample.py::test_failure_3" in compacted
    assert "FAIL test_failure_3" not in compacted
    assert "site-packages" not in compacted
    assert "DeprecationWarning" not in compacted
    assert "warnings summary" not in compacted
    assert "src/agent_workflow/sample.py:22: AssertionError" in compacted
    assert "E   AssertionError: assert 1 == 2" in compacted


def test_compact_traceback_preserves_all_failing_names_over_max_failures_and_truncation() -> (
    None
):
    failure_count = 14
    blocks = "\n".join(
        f"______________________________ test_fail_{idx:02d} _______________________________\n"
        f"tests/unit/test_many.py:{idx * 10}: in test_fail_{idx:02d}\n"
        f"E   AssertionError: {'x' * 220}\n"
        for idx in range(1, failure_count + 1)
    )
    summary_lines = "\n".join(
        f"FAILED tests/unit/test_many.py::test_fail_{idx:02d} - AssertionError: boom_{idx:02d}"
        for idx in range(1, failure_count + 1)
    )
    raw = (
        "================================== FAILURES ===================================\n"
        f"{blocks}"
        "=========================== short test summary info ===========================\n"
        f"{summary_lines}\n"
        f"======================== {failure_count} failed in 1.23s ========================\n"
    )

    compacted = compact_traceback(raw, max_chars=1800)
    assert len(compacted) <= 1800
    assert "...[truncated]" in compacted
    for idx in range(1, failure_count + 1):
        assert f"FAILED tests/unit/test_many.py::test_fail_{idx:02d}" in compacted
    # Detailed traceback blocks are still capped at default max_failures=10.
    assert "FAIL test_fail_11" not in compacted

    # Even when summary lines alone exceed max_chars, keep every failing test name.
    tiny_summary = compact_traceback(raw, max_chars=300)
    for idx in range(1, failure_count + 1):
        assert f"FAILED tests/unit/test_many.py::test_fail_{idx:02d}" in tiny_summary


def test_compact_traceback_enforces_strict_max_chars_bound() -> None:
    huge = "\n".join(
        f"src/agent_workflow/mod.py:{idx}: AssertionError: " + ("x" * 200)
        for idx in range(1, 200)
    )
    compacted = compact_traceback(huge, max_chars=250, max_failures=3)
    assert len(compacted) <= 250
    assert compacted.endswith("...[truncated]")

    tiny = compact_traceback(huge, max_chars=10, max_failures=3)
    assert len(tiny) <= 10


def test_compute_error_fingerprint_normalizes_volatile_paths_and_timings() -> None:
    out_win = (
        "FAILED tests/test_a.py::test_x\n"
        "D:\\WORK\\Project\\agent-workflow\\src\\agent_workflow\\a.py:12: AssertionError\n"
        "<Obj at 0x7f9a1234bcde>\n"
        "1 failed in 0.42s"
    )
    out_posix = (
        "FAILED tests/test_a.py::test_x\n"
        "/tmp/pytest-of-ci/pytest-0/test_run0/src/agent_workflow/a.py:12: AssertionError\n"
        "<Obj at 0x00001234aaaa>\n"
        "1 failed in 12.89s"
    )
    fp1 = compute_error_fingerprint("test", out_win)
    fp2 = compute_error_fingerprint("test", out_posix)
    fp_other_stage = compute_error_fingerprint("lint", out_posix)

    assert len(fp1) == 64
    assert all(ch in "0123456789abcdef" for ch in fp1)
    assert fp1 == fp2
    assert fp1 != fp_other_stage


def test_error_loop_breaker_triggers_on_consecutive_repeats_and_resets_on_change() -> (
    None
):
    breaker = ErrorLoopBreaker(max_repeats=2)
    assert breaker.record("fp-a") is False
    assert breaker.repeat_count == 1
    assert breaker.record("fp-a") is True
    assert breaker.repeat_count == 2

    # Switching to a new error resets consecutive streak.
    assert breaker.record("fp-b") is False
    assert breaker.repeat_count == 1
    assert breaker.record("fp-b") is True

    breaker.reset()
    assert breaker.repeat_count == 0
    assert breaker.last_fingerprint is None

    with pytest.raises(ValueError):
        ErrorLoopBreaker(max_repeats=0)
    with pytest.raises(ValueError):
        breaker.record("   ")


@pytest.mark.parametrize(
    "target",
    [
        "tests/unit/test_alpha.py",
        "tests/unit/sub/alpha_test.py",
        "tests/unit/test_alpha.py::test_ok",
        "tests/unit/test_alpha.py::TestSuite::test_ok",
        "tests/unit/test_alpha.py::test_param[case1-2.0]",
        "tests/unit/test_alpha.py::TestSuite::test_param[x=1,y=2]",
        "tests/unit/test_alpha.py::test_param[a/b+c:d]",
    ],
)
def test_is_valid_test_target_accepts_safe_files_and_node_ids(target: str) -> None:
    assert is_valid_test_target(target) is True
    if "::" in target:
        assert is_valid_test_node_id(target) is True
        assert is_valid_test_target_relpath(target) is False
    else:
        assert is_valid_test_target_relpath(target) is True
        assert is_valid_test_node_id(target) is False


@pytest.mark.parametrize(
    "target",
    [
        "",
        "src/agent_workflow/mod.py",
        "src/test_mod.py::test_ok",
        "-o",
        "--maxfail=1",
        "-tests/unit/test_alpha.py::test_ok",
        "tests/../test_escape.py",
        "tests/../test_escape.py::test_ok",
        "tests/unit/helper.py::test_ok",
        "tests/unit/test_alpha.py::",
        "tests/unit/test_alpha.py::::test_ok",
        "tests/unit/test_alpha.py::test_ok::",
        "tests/unit/test_alpha.py::--maxfail=1",
        "tests/unit/test_alpha.py::test_ok[]",
        "tests/unit/test_alpha.py::test_ok[$(id)]",
        "tests/unit/test_alpha.py::test_ok[../etc/passwd]",
        "tests/unit/test_alpha.py::test_ok[a::b]",
        "tests/unit/test_alpha.py::test_ok;rm -rf /",
        "tests/unit/test_alpha.py::test_ok && true",
        "tests/unit/test_alpha.py::test_ok|cat",
        "tests/unit/test_alpha.py::test_ok`id`",
        "tests/unit/test_alpha.py::test_ok\nfoo",
        "tests/unit/test_alpha.py::test_ok\x00",
        "tests\\unit\\test_alpha.py::test_ok",
        "tests/unit/test_alpha.py::123bad",
        "tests/unit/test_*.py::test_ok",
    ],
)
def test_is_valid_test_target_rejects_unsafe_inputs(target: str) -> None:
    assert is_valid_test_target(target) is False
    assert is_valid_test_node_id(target) is False
