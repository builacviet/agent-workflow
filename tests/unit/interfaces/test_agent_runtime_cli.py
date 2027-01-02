"""Unit tests for deterministic ruff formatting in agent_runtime CLI."""

import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent_workflow.application.exceptions import RuntimeExecutionError
from agent_workflow.contracts.agent_runtime import (
    WIRE_VERSION,
    AgentSpec,
    ExecuteAgentRequest,
    ExecuteAgentResponse,
    encode_request,
)
from agent_workflow.workers.agent_runtime.application.executor_helpers import (
    SafeRuntimeExecutionError,
)
from agent_workflow.workers.agent_runtime.application.ports import (
    IAgentExecutor,
    IReviewExecutor,
)
from agent_workflow.workers.agent_runtime.composition import dependencies
from agent_workflow.workers.agent_runtime.infrastructure import codex_executor
from agent_workflow.workers.agent_runtime.interfaces import cli
from agent_workflow.workers.agent_runtime.interfaces import main as worker_main


def test_snapshot_python_files_skips_ignored_dirs_and_non_py(tmp_path: Path):
    for ignored in (".git", "__pycache__", ".pytest_cache", ".venv"):
        ignored_dir = tmp_path / ignored
        ignored_dir.mkdir()
        (ignored_dir / "ignored.py").write_text("x = 1\n", encoding="utf-8")

    (tmp_path / "README.md").write_text("docs\n", encoding="utf-8")
    pkg = tmp_path / "src"
    pkg.mkdir()
    target = pkg / "mod.py"
    target.write_text("x = 1\n", encoding="utf-8")

    snapshot = cli._snapshot_python_files(tmp_path)
    assert list(snapshot) == ["src/mod.py"]
    stat = target.stat()
    assert snapshot["src/mod.py"] == (stat.st_mtime_ns, stat.st_size)
    assert cli._snapshot_python_files(tmp_path / "missing") == {}


def test_format_modified_python_files_runs_ruff_only_on_changed(
    tmp_path: Path, monkeypatch
):
    unchanged = tmp_path / "unchanged.py"
    unchanged.write_text("x = 1\n", encoding="utf-8")
    modified = tmp_path / "modified.py"
    modified.write_text("x = 1\n", encoding="utf-8")

    before = cli._snapshot_python_files(tmp_path)

    modified.write_text("x = 200\n", encoding="utf-8")
    created = tmp_path / "sub" / "created.py"
    created.parent.mkdir()
    created.write_text("y = 3\n", encoding="utf-8")
    after = cli._snapshot_python_files(tmp_path)

    run_mock = Mock()
    monkeypatch.setattr(cli.subprocess, "run", run_mock)

    cli._format_modified_python_files(tmp_path, before, after)

    assert [call.args[0] for call in run_mock.call_args_list] == [
        [
            "ruff",
            "check",
            "--no-cache",
            "--fix",
            "--quiet",
            "--",
            "modified.py",
            "sub/created.py",
        ],
        [
            "ruff",
            "format",
            "--no-cache",
            "--quiet",
            "--",
            "modified.py",
            "sub/created.py",
        ],
    ]
    assert all(call.kwargs["cwd"] == tmp_path for call in run_mock.call_args_list)


def test_format_modified_python_files_noop_and_best_effort_when_ruff_missing(
    tmp_path: Path, monkeypatch
):
    run_mock = Mock(side_effect=FileNotFoundError("ruff not found"))
    monkeypatch.setattr(cli.subprocess, "run", run_mock)

    cli._format_modified_python_files(tmp_path, {"a.py": (1, 10)}, {"a.py": (1, 10)})
    run_mock.assert_not_called()

    cli._format_modified_python_files(tmp_path, {"a.py": (1, 10)}, {"a.py": (2, 12)})
    run_mock.assert_called_once()


def test_main_code_runs_ruff_only_on_zero_exit(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(cli.sys, "argv", ["cli", "code"])
    monkeypatch.setenv("WFC_PLUGIN_RUNTIME", "codex")
    monkeypatch.setitem(dependencies.CODE_EXECUTOR_FACTORIES, "codex", lambda: object())
    monkeypatch.setattr(
        cli, "Path", lambda *args: tmp_path if args == ("/workspace",) else Path(*args)
    )

    format_mock = Mock()
    monkeypatch.setattr(cli, "_format_modified_python_files", format_mock)

    monkeypatch.setattr(cli, "execute_main", lambda use_case: 1)
    assert cli.main() == 1
    format_mock.assert_not_called()

    monkeypatch.setattr(cli, "execute_main", lambda use_case: 0)
    assert cli.main() == 0
    format_mock.assert_called_once()


def test_ruff_cache_ignored_in_repository_and_workspace(tmp_path: Path):
    from agent_workflow.infrastructure.runtime import workspace
    from agent_workflow.workers.trusted_git.infrastructure import repository

    assert ".ruff_cache" in repository.GENERATED
    assert ".ruff_cache" in workspace.GENERATED

    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    digest_without_cache = workspace.source_digest(tmp_path)

    ruff_cache = tmp_path / ".ruff_cache"
    ruff_cache.mkdir()
    (ruff_cache / "CACHEDIR.TAG").write_text("tag\n", encoding="utf-8")
    assert workspace.source_digest(tmp_path) == digest_without_cache


def test_frontend_build_artifacts_ignored_but_external_symlinks_rejected(
    tmp_path: Path,
):
    from agent_workflow.application.exceptions import RuntimeContractError
    from agent_workflow.infrastructure.runtime import workspace

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "main.tsx").write_text("export const x = 1;\n", encoding="utf-8")
    baseline_digest = workspace.source_digest(tmp_path)

    for artifact_dir in ("node_modules", "dist", ".vite"):
        assert artifact_dir in workspace.GENERATED

    # Simulate node_modules/.bin/* symlinks, dist/, and .vite/ build outputs
    bin_dir = tmp_path / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    target_js = tmp_path / "node_modules" / "vite" / "bin" / "vite.js"
    target_js.parent.mkdir(parents=True)
    target_js.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    (bin_dir / "vite").symlink_to(target_js)

    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<html></html>\n", encoding="utf-8")

    vite_dir = tmp_path / ".vite"
    vite_dir.mkdir()
    (vite_dir / "deps.json").write_text("{}\n", encoding="utf-8")

    assert workspace.source_digest(tmp_path) == baseline_digest

    # Symlink outside ignored artifact directories must still fail closed
    (src_dir / "unsafe_link.ts").symlink_to(src_dir / "main.tsx")
    with pytest.raises(RuntimeContractError, match="unsafe source file"):
        workspace.source_digest(tmp_path)


def _sample_request(
    *, runtime: str = "codex", provider: str = "openai"
) -> ExecuteAgentRequest:
    return ExecuteAgentRequest(
        version=WIRE_VERSION,
        dispatch_id="a" * 32,
        role="dev",
        prompt="implement feature with secret_prompt_canary_999",
        input_sha="b" * 40,
        spec=AgentSpec(
            runtime=runtime,
            provider=provider,
            model="gpt-5.4",
            effort="medium",
        ),
        deadline=time.time() + 120.0,
    )


def test_fake_code_only_and_review_only_registration_and_fail_closed(
    tmp_path: Path, monkeypatch, capsys
):
    import io
    import json

    class _FakeCodeOnly:
        def execute(self, request: ExecuteAgentRequest) -> ExecuteAgentResponse:
            return ExecuteAgentResponse(
                version=request.version,
                dispatch_id=request.dispatch_id,
                input_sha=request.input_sha,
                spec=request.spec,
                declared_runtime_version="fake-1.0",
                exit_code=0,
            )

    class _FakeReviewOnly:
        def execute_review(
            self, request: ExecuteAgentRequest, bundle_path: Path
        ) -> str:
            assert bundle_path.is_file()
            return json.dumps(
                {
                    "verdict": "APPROVED",
                    "summary": f"ok:{request.spec.runtime}",
                    "findings": [],
                    "blocking_count": 0,
                    "reviewed_head_sha": "b" * 40,
                }
            )

    assert isinstance(_FakeCodeOnly(), object)
    monkeypatch.setitem(
        dependencies.CODE_EXECUTOR_FACTORIES, "fake-code", _FakeCodeOnly
    )
    monkeypatch.setitem(
        dependencies.REVIEW_EXECUTOR_FACTORIES, "fake-review", _FakeReviewOnly
    )

    # Code-only runtime works via cli code
    req = _sample_request(runtime="fake-code", provider="custom")
    monkeypatch.setattr(cli.sys, "argv", ["cli", "code"])
    monkeypatch.setenv("WFC_PLUGIN_RUNTIME", "fake-code")
    monkeypatch.setattr(
        cli, "Path", lambda *args: tmp_path if args == ("/workspace",) else Path(*args)
    )
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(encode_request(req)))
    stdout_buf = io.StringIO()
    monkeypatch.setattr(cli.sys, "stdout", stdout_buf)
    assert cli.main() == 0
    assert json.loads(stdout_buf.getvalue())["declared_runtime_version"] == "fake-1.0"

    # Code-only runtime fails closed for review
    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"pr": 1}', encoding="utf-8")
    monkeypatch.setenv("WFC_REVIEW_BUNDLE", str(bundle))
    err_review = io.StringIO()
    assert (
        cli._run_review(
            stdin=io.StringIO(encode_request(req)),
            stdout=io.StringIO(),
            stderr=err_review,
        )
        == 1
    )
    assert "unsupported review runtime: fake-code" in err_review.getvalue()

    # Review-only runtime works via cli review
    review_req = _sample_request(runtime="fake-review", provider="custom")
    out_review = io.StringIO()
    err_review2 = io.StringIO()
    assert (
        cli._run_review(
            stdin=io.StringIO(encode_request(review_req)),
            stdout=out_review,
            stderr=err_review2,
        )
        == 0
    )
    assert json.loads(out_review.getvalue())["summary"] == "ok:fake-review"
    assert err_review2.getvalue() == ""

    # Review-only runtime fails closed for code
    monkeypatch.setattr(cli.sys, "argv", ["cli", "code"])
    monkeypatch.setenv("WFC_PLUGIN_RUNTIME", "fake-review")
    assert cli.main() == 1
    assert "unsupported plugin runtime" in capsys.readouterr().err


def test_unknown_and_empty_runtime_fail_closed_without_fallback(
    tmp_path: Path, monkeypatch, capsys
):
    import io

    constructed: list[str] = []

    def _codex_sentinel() -> IAgentExecutor:
        constructed.append("codex")
        return object()  # type: ignore[return-value]

    monkeypatch.setitem(dependencies.CODE_EXECUTOR_FACTORIES, "codex", _codex_sentinel)
    monkeypatch.setattr(cli.sys, "argv", ["cli", "code"])

    for bad_runtime in ("", "unknown-runtime"):
        monkeypatch.setenv("WFC_PLUGIN_RUNTIME", bad_runtime)
        assert cli.main() == 1
        assert "unsupported plugin runtime" in capsys.readouterr().err
        assert constructed == []

    # Missing WFC_PLUGIN_RUNTIME defaults to codex
    monkeypatch.delenv("WFC_PLUGIN_RUNTIME", raising=False)
    monkeypatch.setattr(cli, "execute_main", lambda *, use_case: 0)
    monkeypatch.setattr(
        cli, "Path", lambda *args: tmp_path if args == ("/workspace",) else Path(*args)
    )
    assert cli.main() == 0
    assert constructed == ["codex"]

    # Unknown review runtime fails closed without constructing codex
    review_constructed: list[str] = []

    def _review_sentinel() -> IReviewExecutor:
        review_constructed.append("codex")
        return object()  # type: ignore[return-value]

    monkeypatch.setitem(
        dependencies.REVIEW_EXECUTOR_FACTORIES, "codex", _review_sentinel
    )
    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"pr": 1}', encoding="utf-8")
    monkeypatch.setenv("WFC_REVIEW_BUNDLE", str(bundle))
    err_buf = io.StringIO()
    assert (
        cli._run_review(
            stdin=io.StringIO(encode_request(_sample_request(runtime="unknown"))),
            stdout=io.StringIO(),
            stderr=err_buf,
        )
        == 1
    )
    assert "unsupported review runtime: unknown" in err_buf.getvalue()
    assert review_constructed == []


def test_e2e_executor_to_main_safe_diagnostic_and_secret_redaction(
    tmp_path: Path, monkeypatch
):
    import io
    from types import SimpleNamespace

    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    (codex_home / "auth.json").write_text("{}", encoding="utf-8")

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("WFC_PLUGIN_MODEL", "gpt-5.4")
    monkeypatch.setenv("WFC_PLUGIN_EFFORT", "medium")

    secret_bearer = "Bearer super-secret-bearer-token-123"
    secret_sk = "sk-1234567890abcdef"
    secret_aiza = "AIzaSyDummySecretKey123456"
    secret_ghp = "ghp_1234567890abcdef"
    secret_quoted = 'password="quoted-canary"'
    secret_json = '{"token":"json-canary"}'
    monkeypatch.setattr(
        codex_executor.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(
            returncode=1,
            stderr=(
                f"failed: {secret_bearer} {secret_sk} {secret_aiza} {secret_ghp} "
                f"{secret_quoted} {secret_json}"
            ),
        ),
    )

    use_case = dependencies.create_execute_agent(
        dependencies.get_code_executor_factory("codex")()
    )
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    rc = worker_main.main(
        use_case=use_case,
        stdin=io.StringIO(encode_request(_sample_request())),
        stdout=stdout_buf,
        stderr=stderr_buf,
    )
    assert rc == 1
    assert stdout_buf.getvalue() == ""
    err_text = stderr_buf.getvalue()
    assert "Codex execution failed: exit code 1" in err_text
    assert "[REDACTED]" in err_text
    for canary in (
        "super-secret-bearer-token-123",
        secret_sk,
        secret_aiza,
        secret_ghp,
        "quoted-canary",
        "json-canary",
        "secret_prompt_canary_999",
    ):
        assert canary not in err_text
        assert canary not in stdout_buf.getvalue()


def test_main_rejects_untrusted_prefix_and_sanitizes_safe_diagnostic():
    import io

    # Matching prefix on plain RuntimeExecutionError must NOT be trusted
    class _PrefixSpoofUseCase:
        def execute(self, _req: ExecuteAgentRequest) -> ExecuteAgentResponse:
            raise RuntimeExecutionError("Codex execution failed: sk-spoofed12345678")

    err_spoof = io.StringIO()
    rc_spoof = worker_main.main(
        use_case=_PrefixSpoofUseCase(),  # type: ignore[arg-type]
        stdin=io.StringIO(encode_request(_sample_request())),
        stdout=io.StringIO(),
        stderr=err_spoof,
    )
    assert rc_spoof == 1
    assert err_spoof.getvalue() == "agent runtime failed\n"

    # SafeRuntimeExecutionError with synthetic secret + newline + >590 chars is sanitized & bounded
    class _SafeWithSecretUseCase:
        def execute(self, _req: ExecuteAgentRequest) -> ExecuteAgentResponse:
            raise SafeRuntimeExecutionError(
                "Custom runtime failed:\ntoken=my-secret-val sk-1234567890 "
                + ("x" * 700)
            )

    err_safe = io.StringIO()
    rc_safe = worker_main.main(
        use_case=_SafeWithSecretUseCase(),  # type: ignore[arg-type]
        stdin=io.StringIO(encode_request(_sample_request())),
        stdout=io.StringIO(),
        stderr=err_safe,
    )
    assert rc_safe == 1
    safe_out = err_safe.getvalue()
    assert safe_out.startswith("Custom runtime failed: token=[REDACTED] [REDACTED]")
    assert "my-secret-val" not in safe_out
    assert "sk-1234567890" not in safe_out
    assert len(safe_out.rstrip("\n")) < 600

    # Empty SafeRuntimeExecutionError falls back to generic message
    class _EmptySafeUseCase:
        def execute(self, _req: ExecuteAgentRequest) -> ExecuteAgentResponse:
            raise SafeRuntimeExecutionError("   \n  ")

    err_empty = io.StringIO()
    assert (
        worker_main.main(
            use_case=_EmptySafeUseCase(),  # type: ignore[arg-type]
            stdin=io.StringIO(encode_request(_sample_request())),
            stdout=io.StringIO(),
            stderr=err_empty,
        )
        == 1
    )
    assert err_empty.getvalue() == "agent runtime failed\n"


def test_run_scoped_tests_uses_compact_pytest_flags_and_validates_targets(monkeypatch):
    import io

    calls: list[list[str]] = []
    monkeypatch.setattr(cli, "run", lambda args: calls.append(args) or 0)

    assert (
        cli._run_scoped_tests(
            stdin=io.StringIO('{"targets": ["tests/unit/test_alpha.py"]}'),
            stderr=io.StringIO(),
        )
        == 0
    )
    assert calls == [
        [
            "python",
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "--disable-warnings",
            "--maxfail=10",
            "--",
            "tests/unit/test_alpha.py",
        ]
    ]

    err_buf = io.StringIO()
    assert (
        cli._run_scoped_tests(
            stdin=io.StringIO('{"targets": ["tests/unit/--maxfail=1.py"]}'),
            stderr=err_buf,
        )
        == 1
    )
    err_buf = io.StringIO()
    assert (
        cli._run_scoped_tests(
            stdin=io.StringIO('{"targets": ["--maxfail=1"]}'),
            stderr=err_buf,
        )
        == 1
    )
    assert "reason=unsafe_target rejected_targets=1" in err_buf.getvalue()
    assert "--maxfail=1" not in err_buf.getvalue()
    assert len(calls) == 1


def test_run_scoped_tests_accepts_safe_node_ids_and_rejects_unsafe_node_ids(
    monkeypatch,
):
    import io
    import json

    calls: list[list[str]] = []
    monkeypatch.setattr(cli, "run", lambda args: calls.append(args) or 0)

    valid_targets = [
        "tests/unit/test_alpha.py::test_ok",
        "tests/unit/test_alpha.py::TestCls::test_case[a-1]",
        "tests/unit/test_alpha.py::test_fn[overrides12-unknown claim]",
    ]
    assert (
        cli._run_scoped_tests(
            stdin=io.StringIO(json.dumps({"targets": valid_targets})),
            stderr=io.StringIO(),
        )
        == 0
    )
    assert calls == [
        [
            "python",
            "-m",
            "pytest",
            "-q",
            "--tb=short",
            "--disable-warnings",
            "--maxfail=10",
            "--",
            *valid_targets,
        ]
    ]

    for bad_target in (
        "tests/unit/test_alpha.py::test_bad;id",
        "tests/unit/test_alpha.py::test_bad[$(whoami)]",
        "tests/unit/test_alpha.py::test_bad[../secret]",
        "tests/unit/test_alpha.py::",
        "tests/unit/test_alpha.py::--co",
        "tests/../test_alpha.py::test_ok",
        "tests/unit/helper.py::test_ok",
    ):
        err_buf = io.StringIO()
        assert (
            cli._run_scoped_tests(
                stdin=io.StringIO(json.dumps({"targets": [bad_target]})),
                stderr=err_buf,
            )
            == 1
        )
        assert err_buf.getvalue() == (
            "invalid scoped test request: reason=unsafe_target rejected_targets=1\n"
        )
    err_buf = io.StringIO()
    assert (
        cli._run_scoped_tests(
            stdin=io.StringIO(
                json.dumps(
                    {
                        "targets": [
                            "tests/unit/test_alpha.py::test_bad;id",
                            "tests/unit/test_alpha.py::test_bad[../secret]",
                        ]
                    }
                )
            ),
            stderr=err_buf,
        )
        == 1
    )
    assert err_buf.getvalue() == (
        "invalid scoped test request: reason=unsafe_target rejected_targets=2\n"
    )
    assert len(calls) == 1


@pytest.mark.parametrize(
    "diagnostic, expected",
    [
        ("fetch failed " + "x" * 1000 + " unauthorized " + "x" * 1000, "AUTH_ERROR"),
        (b"fetch failed", "NETWORK_TRANSIENT"),
        (None, "UNKNOWN"),
    ],
)
def test_error_classification_uses_complete_stderr_before_diagnostic_truncation(
    diagnostic, expected
):
    import logging
    from types import SimpleNamespace

    from agent_workflow.workers.agent_runtime.application.executor_helpers import (
        check_cli_subprocess_result,
    )

    with pytest.raises(SafeRuntimeExecutionError) as raised:
        check_cli_subprocess_result(
            SimpleNamespace(returncode=1, stderr=diagnostic),
            logger=logging.getLogger(__name__),
            runtime_label="Codex",
            runtime_name="codex",
            dispatch_id="a" * 32,
            phase="code",
            duration_ms=1,
        )
    assert raised.value.error_code.value == expected
    assert len(raised.value.safe_message) <= 590


def test_cli_timeout_classification_and_permanent_error_precedence():
    import logging
    import subprocess

    from agent_workflow.contracts.agent_runtime import WorkerErrorCode
    from agent_workflow.workers.agent_runtime.application.executor_helpers import (
        handle_cli_subprocess_timeout,
    )

    for diagnostic, code in [
        (None, WorkerErrorCode.TIMEOUT),
        ("fetch failed", WorkerErrorCode.TIMEOUT),
        ("unauthorized", WorkerErrorCode.AUTH_ERROR),
    ]:
        with pytest.raises(SafeRuntimeExecutionError) as raised:
            handle_cli_subprocess_timeout(
                subprocess.TimeoutExpired(["synthetic-cli"], 1, stderr=diagnostic),
                logger=logging.getLogger(__name__),
                runtime_label="Gemini",
                runtime_name="gemini",
                dispatch_id="a" * 32,
                phase="code",
                duration_ms=1,
            )
        assert raised.value.error_code is code
