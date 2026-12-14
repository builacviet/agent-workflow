"""Unit tests for Infrastructure PythonVerifyFastRunner and CLI verify_fast entrypoint."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agent_workflow.application.runtime.isolated_test import (
    ErrorLoopBreaker,
    VerificationProfile,
    VerificationRequest,
    VerificationResult,
)
from agent_workflow.infrastructure.runtime.verify_fast import (
    PythonVerifyFastRunner,
    detect_git_changed_files,
)
from agent_workflow.interfaces.cli import verify_fast as verify_fast_cli


def _make_repo(tmp_path: Path) -> Path:
    (tmp_path / "src" / "agent_workflow").mkdir(parents=True)
    (tmp_path / "tests").mkdir(parents=True)
    (tmp_path / "src" / "agent_workflow" / "alpha.py").write_text(
        "def alpha() -> int:\n    return 1\n", encoding="utf-8"
    )
    (tmp_path / "tests" / "test_architecture_policy.py").write_text(
        "def test_arch() -> None:\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / "tests" / "test_alpha.py").write_text(
        "def test_alpha() -> None:\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / "tests" / "test_unrelated.py").write_text(
        "def test_unrelated() -> None:\n    assert True\n", encoding="utf-8"
    )
    return tmp_path


def test_scope_gate_rejects_missing_root_violations_and_protected_paths(
    tmp_path: Path,
) -> None:
    calls: list[list[str]] = []

    def fake_runner(
        cmd: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    runner = PythonVerifyFastRunner(runner=fake_runner)

    # Missing source_root fails closed.
    missing = runner.run(
        VerificationRequest(
            source_root=tmp_path / "does-not-exist",
            changed_files=("src/agent_workflow/alpha.py",),
        )
    )
    assert missing.passed is False
    assert missing.stage_failed == "scope"
    assert calls == []

    repo = _make_repo(tmp_path)

    # Scope violation fails fast before ruff/pytest.
    violation = runner.run(
        VerificationRequest(
            source_root=repo,
            changed_files=("src/agent_workflow/alpha.py",),
            allowed_write_paths=("tests/**",),
        )
    )
    assert violation.passed is False
    assert violation.stage_failed == "scope"
    assert violation.scope_violations == ("src/agent_workflow/alpha.py",)
    assert calls == []

    # Protected path fails fast unless allow_protected=True.
    protected = runner.run(
        VerificationRequest(
            source_root=repo,
            changed_files=("AGENTS.md",),
        )
    )
    assert protected.passed is False
    assert protected.stage_failed == "scope"
    assert protected.protected_paths_touched == ("AGENTS.md",)
    assert protected.error_fingerprint is not None
    assert calls == []


def test_lint_autofix_and_scoped_pytest_pass_flow(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    recorded: list[tuple[list[str], Path | None, dict[str, str] | None]] = []

    def fake_runner(
        cmd: list[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        recorded.append((cmd, cwd, env))
        if "pytest" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "..\n2 passed in 0.05s\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    runner = PythonVerifyFastRunner(runner=fake_runner, python_executable="python")
    result = runner.run(
        VerificationRequest(
            source_root=repo,
            changed_files=("src/agent_workflow/alpha.py",),
            allowed_write_paths=("src/agent_workflow/**",),
        )
    )

    assert result.passed is True
    assert result.stage_failed is None
    assert result.exit_code == 0
    assert result.error_fingerprint is None
    assert result.tests_run == (
        "tests/test_alpha.py",
        "tests/test_architecture_policy.py",
    )
    assert len(result.compact_output) <= 3000
    assert "PASS" in result.compact_output
    assert "2 passed in 0.05s" in result.compact_output

    assert [item[0][:4] for item in recorded] == [
        ["python", "-m", "ruff", "check"],
        ["python", "-m", "ruff", "format"],
        ["python", "-m", "ruff", "check"],
        ["python", "-m", "pytest", "-q"],
    ]
    assert "--fix" in recorded[0][0]
    pytest_cmd, pytest_cwd, pytest_env = recorded[-1]
    assert pytest_cwd == repo.resolve()
    assert pytest_env is not None and pytest_env["PYTHONPATH"] == "src"
    assert pytest_cmd == [
        "python",
        "-m",
        "pytest",
        "-q",
        "--tb=short",
        "--maxfail=3",
        "tests/test_alpha.py",
        "tests/test_architecture_policy.py",
    ]


def test_lint_failure_returns_compact_output_and_skips_pytest(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    invoked: list[list[str]] = []

    def fake_runner(
        cmd: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        invoked.append(cmd)
        if cmd[:4] == ["python", "-m", "ruff", "check"] and "--fix" not in cmd:
            return subprocess.CompletedProcess(
                cmd,
                1,
                "src/agent_workflow/alpha.py:1:1: F401 `os` imported but unused\nFound 1 error.\n",
                "",
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")

    runner = PythonVerifyFastRunner(runner=fake_runner, python_executable="python")
    result = runner.run(
        VerificationRequest(
            source_root=repo,
            changed_files=("src/agent_workflow/alpha.py",),
            profile=VerificationProfile(auto_fix_lint=False),
        )
    )

    assert result.passed is False
    assert result.stage_failed == "lint"
    assert result.exit_code == 1
    assert result.error_fingerprint is not None
    assert len(result.error_fingerprint) == 64
    assert "F401" in result.compact_output
    assert len(invoked) == 1


@pytest.mark.parametrize(
    "bad_target",
    [
        "tests",
        "tests/",
        ".",
        "*",
        "tests/*.py",
        "-k",
        "src/agent_workflow/alpha.py",
        "tests/missing_test.py",
    ],
)
def test_scoped_pytest_hard_blocks_full_suite_and_invalid_targets(
    tmp_path: Path, bad_target: str
) -> None:
    repo = _make_repo(tmp_path)
    pytest_called = False

    def fake_runner(
        cmd: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        nonlocal pytest_called
        if "pytest" in cmd:
            pytest_called = True
        return subprocess.CompletedProcess(cmd, 0, "", "")

    runner = PythonVerifyFastRunner(runner=fake_runner, python_executable="python")
    result = runner.run(
        VerificationRequest(
            source_root=repo,
            changed_files=(),
            requested_tests=(bad_target,),
        )
    )

    assert result.passed is False
    assert result.stage_failed == "scope"
    assert pytest_called is False


def test_pytest_failure_compacts_traceback_caps_test_files_and_triggers_loop_breaker(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    for idx in range(5):
        (repo / "tests" / f"test_extra_{idx}.py").write_text(
            "def test_ok() -> None:\n    assert True\n", encoding="utf-8"
        )

    pytest_out = (
        "=== FAILURES ===\n"
        "___ test_alpha ___\n"
        "tests/test_alpha.py:2: in test_alpha\n"
        "    assert False\n"
        "E   AssertionError\n"
        "=== short test summary info ===\n"
        "FAILED tests/test_alpha.py::test_alpha - AssertionError\n"
        "1 failed in 0.11s\n"
    )

    def fake_runner(
        cmd: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        if "pytest" in cmd:
            return subprocess.CompletedProcess(cmd, 1, pytest_out, "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    breaker = ErrorLoopBreaker(max_repeats=2)
    runner = PythonVerifyFastRunner(
        runner=fake_runner,
        python_executable="python",
        loop_breaker=breaker,
    )
    req = VerificationRequest(
        source_root=repo,
        changed_files=("src/agent_workflow/alpha.py",),
        requested_tests=(
            "tests/test_extra_0.py",
            "tests/test_extra_1.py",
            "tests/test_extra_2.py",
        ),
        profile=VerificationProfile(max_test_files=2),
    )

    first = runner.run(req)
    assert first.passed is False
    assert first.stage_failed == "test"
    assert len(first.tests_run) == 2
    assert first.error_fingerprint is not None

    second = runner.run(req)
    assert second.passed is False
    assert second.stage_failed == "loop_breaker"
    assert second.error_fingerprint == first.error_fingerprint
    assert "BLOCKED / REPEAT_ERROR" in second.compact_output


def test_detect_git_changed_files_merges_tracked_and_untracked(tmp_path: Path) -> None:
    def fake_git(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if "diff" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, "src/agent_workflow/b.py\nsrc/agent_workflow/a.py\n", ""
            )
        return subprocess.CompletedProcess(
            cmd, 0, "tests/test_new.py\nsrc/agent_workflow/a.py\n", ""
        )

    detected = detect_git_changed_files(tmp_path, runner=fake_git)
    assert detected == (
        "src/agent_workflow/a.py",
        "src/agent_workflow/b.py",
        "tests/test_new.py",
    )


def test_cli_verify_fast_plain_and_json_and_autodetect(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    captured_requests: list[VerificationRequest] = []

    class FakeRunner:
        def __init__(self, passed: bool) -> None:
            self._passed = passed

        def run(self, request: VerificationRequest) -> VerificationResult:
            captured_requests.append(request)
            return VerificationResult(
                passed=self._passed,
                stage_failed=None if self._passed else "test",
                exit_code=0 if self._passed else 1,
                compact_output="PASS: ok"
                if self._passed
                else "FAILED tests/test_a.py::test_x",
                error_fingerprint=None if self._passed else "b" * 64,
                tests_run=("tests/test_a.py",),
                scope_violations=(),
                protected_paths_touched=(),
            )

    exit_ok = verify_fast_cli.main(
        ["--root", str(tmp_path), "--no-autofix", "--json"],
        runner=FakeRunner(passed=True),
        changed_detector=lambda _root: ("src/agent_workflow/a.py",),
    )
    assert exit_ok == 0
    assert captured_requests[-1].changed_files == ("src/agent_workflow/a.py",)
    assert captured_requests[-1].profile.auto_fix_lint is False
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["passed"] is True

    exit_fail = verify_fast_cli.main(
        [
            "--root",
            str(tmp_path),
            "--changed",
            "src/agent_workflow/a.py",
            "--tests",
            "tests/test_a.py",
            "--allowed-write-paths",
            "src/**",
        ],
        runner=FakeRunner(passed=False),
    )
    assert exit_fail == 1
    out_plain = capsys.readouterr().out.strip()
    assert out_plain == "FAILED tests/test_a.py::test_x"


def test_required_scoped_tests_fail_closed(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    calls = []

    def fake_runner(
        cmd: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    runner = PythonVerifyFastRunner(runner=fake_runner)
    no_targets = runner.run(
        VerificationRequest(
            source_root=repo,
            changed_files=(),
            profile=VerificationProfile(
                require_scoped_tests=True, architecture_test_path=None
            ),
        )
    )
    assert not no_targets.passed
    assert no_targets.stage_failed == "scope"
    missing_arch = runner.run(
        VerificationRequest(
            source_root=repo,
            changed_files=(),
            profile=VerificationProfile(
                require_scoped_tests=True, architecture_test_path="tests/missing.py"
            ),
        )
    )
    assert not missing_arch.passed
    excessive = runner.run(
        VerificationRequest(
            source_root=repo,
            changed_files=(),
            requested_tests=("tests/test_alpha.py", "tests/test_unrelated.py"),
            profile=VerificationProfile(
                require_scoped_tests=True, architecture_test_path=None, max_test_files=1
            ),
        )
    )
    assert not excessive.passed
    assert calls == []


def test_strict_scope_rejects_deleted_changed_test_and_architecture_only(tmp_path):
    repo = _make_repo(tmp_path)
    runner = PythonVerifyFastRunner()
    profile = VerificationProfile(auto_fix_lint=False, require_scoped_tests=True)
    deleted = runner.run(
        VerificationRequest(
            source_root=repo, changed_files=("tests/test_missing.py",), profile=profile
        )
    )
    assert not deleted.passed
    assert deleted.stage_failed == "scope"
    architecture_only = runner.run(
        VerificationRequest(source_root=repo, changed_files=(), profile=profile)
    )
    assert not architecture_only.passed
    assert architecture_only.stage_failed == "scope"


def test_strict_verifier_runs_offline_smoke_without_source_mutation(tmp_path):
    repo = _make_repo(tmp_path)
    before = {
        p.relative_to(repo): p.read_bytes() for p in repo.rglob("*") if p.is_file()
    }
    result = PythonVerifyFastRunner().run(
        VerificationRequest(
            source_root=repo,
            changed_files=("tests/test_alpha.py",),
            allowed_write_paths=("tests",),
            requested_tests=("tests/test_alpha.py",),
            profile=VerificationProfile(
                auto_fix_lint=False,
                require_scoped_tests=True,
                architecture_test_path=None,
            ),
        )
    )
    assert result.passed, result.compact_output
    assert result.tests_run == ("tests/test_alpha.py",)
    assert {
        p.relative_to(repo): p.read_bytes() for p in repo.rglob("*") if p.is_file()
    } == before
