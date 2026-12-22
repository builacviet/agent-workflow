"""Unit tests for best-effort CLI usage metadata parsing and worker executor integration."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workflow.contracts.agent_runtime import (
    WIRE_VERSION,
    AgentSpec,
    ExecuteAgentRequest,
    encode_request,
)
from agent_workflow.workers.agent_runtime.application.cli_usage_parser import (
    CliUsageMetrics,
    encode_telemetry_line,
    parse_cli_usage,
)
from agent_workflow.workers.agent_runtime.infrastructure import (
    agy_executor,
    codex_executor,
    gemini_executor,
)
from agent_workflow.workers.agent_runtime.infrastructure.agy_executor import (
    PLUGIN_EFFORT_ENV,
    PLUGIN_MODEL_ENV,
    PLUGIN_RUNTIME_ENV,
    AgyCliExecutor,
)
from agent_workflow.workers.agent_runtime.infrastructure.codex_executor import (
    CodexCliExecutor,
)
from agent_workflow.workers.agent_runtime.infrastructure.gemini_executor import (
    GeminiCliExecutor,
)
from agent_workflow.workers.agent_runtime.interfaces import cli as worker_cli


def _verdict_payload(head_sha: str = "b" * 40) -> dict[str, object]:
    return {
        "verdict": "APPROVED",
        "summary": "Looks good.",
        "findings": [],
        "prior_resolutions": {},
        "blocking_count": 0,
        "reviewed_head_sha": head_sha,
    }


def _review_request(
    *, runtime: str, provider: str, model: str, effort: str | None
) -> ExecuteAgentRequest:
    import time

    return ExecuteAgentRequest(
        version=WIRE_VERSION,
        dispatch_id="a" * 32,
        input_sha="b" * 40,
        spec=AgentSpec(runtime, provider, model, effort),
        role="reviewer",
        prompt="review this change",
        deadline=time.time() + 120.0,
    )


def test_parse_cli_usage_agy_json_and_partial_fields() -> None:
    stdout = json.dumps(
        {
            "result": json.dumps(_verdict_payload()),
            "usage": {
                "input_tokens": 1200,
                "output_tokens": 350,
                "cache_read_input_tokens": 400,
            },
            "num_turns": 2,
        }
    )
    metrics = parse_cli_usage("agy", stdout=stdout)
    assert metrics.input_tokens == 1200
    assert metrics.output_tokens == 350
    assert metrics.cached_tokens == 400
    assert metrics.total_tokens is None
    assert metrics.turns_count == 2
    assert metrics.tool_calls_count is None
    assert metrics.tool_error_count is None


def test_parse_cli_usage_gemini_stats_models_and_tools() -> None:
    stdout = json.dumps(
        {
            "response": json.dumps(_verdict_payload()),
            "stats": {
                "models": {
                    "gemini-2.5-pro": {
                        "tokens": {
                            "input": 500,
                            "candidates": 120,
                            "cached": 100,
                            "total": 620,
                        }
                    }
                },
                "tools": {
                    "totalCalls": 4,
                    "totalFail": 1,
                },
            },
        }
    )
    metrics = parse_cli_usage("gemini", stdout=stdout)
    assert metrics.input_tokens == 500
    assert metrics.output_tokens == 120
    assert metrics.cached_tokens == 100
    assert metrics.total_tokens == 620
    assert metrics.turns_count is None
    assert metrics.tool_calls_count == 4
    assert metrics.tool_error_count == 1


def test_parse_cli_usage_codex_jsonl_and_stderr_tokens() -> None:
    jsonl_stderr = "\n".join(
        [
            json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 300,
                        "cached_input_tokens": 50,
                        "output_tokens": 80,
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "command_execution", "exit_code": 0},
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "mcp_tool_call", "status": "failed"},
                }
            ),
            "tokens used\n1,430",
        ]
    )
    metrics = parse_cli_usage("codex", stderr=jsonl_stderr)
    assert metrics.input_tokens == 300
    assert metrics.cached_tokens == 50
    assert metrics.output_tokens == 80
    assert metrics.total_tokens == 1430
    assert metrics.turns_count == 1
    assert metrics.tool_calls_count == 2
    assert metrics.tool_error_count == 1


@pytest.mark.parametrize(
    "stdout,stderr",
    [
        (None, None),
        ("", ""),
        ("not-json {{{", "no numbers here"),
        (
            json.dumps(
                {
                    "usage": {
                        "input_tokens": True,
                        "output_tokens": -5,
                        "cached_tokens": "123",
                        "total_tokens": 12.5,
                    },
                    "num_turns": False,
                }
            ),
            None,
        ),
    ],
)
def test_parse_cli_usage_missing_or_malformed_returns_all_none(
    stdout: object, stderr: object
) -> None:
    metrics = parse_cli_usage("agy", stdout=stdout, stderr=stderr)
    assert metrics == CliUsageMetrics()
    assert encode_telemetry_line(metrics) is None


def test_agy_executor_review_records_usage_and_ignores_malformed_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".gemini").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("WFC_RUNTIME_SECONDS", "60")
    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"task": {"task_id": "SH-06-4"}}', encoding="utf-8")

    envelope = {
        "structured_output": _verdict_payload(),
        "usage": {"input_tokens": 900, "output_tokens": 150, "total_tokens": 1050},
        "num_turns": 1,
    }
    monkeypatch.setattr(
        agy_executor.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0, stdout=json.dumps(envelope), stderr=""
        ),
    )

    executor = AgyCliExecutor()
    verdict_raw = executor.execute_review(
        _review_request(
            runtime="agy",
            provider="google",
            model="gemini-4-neon-medium",
            effort="medium",
        ),
        bundle,
    )
    assert json.loads(verdict_raw)["verdict"] == "APPROVED"
    assert executor.last_usage.input_tokens == 900
    assert executor.last_usage.output_tokens == 150
    assert executor.last_usage.total_tokens == 1050
    assert executor.last_usage.cached_tokens is None

    # Malformed usage must not break verdict extraction.
    bad_envelope = {
        "structured_output": _verdict_payload(),
        "usage": "corrupted-format",
    }
    monkeypatch.setattr(
        agy_executor.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0, stdout=json.dumps(bad_envelope), stderr=""
        ),
    )
    verdict_raw2 = executor.execute_review(
        _review_request(
            runtime="agy",
            provider="google",
            model="gemini-4-neon-medium",
            effort="medium",
        ),
        bundle,
    )
    assert json.loads(verdict_raw2)["verdict"] == "APPROVED"
    assert executor.last_usage == CliUsageMetrics()


def test_gemini_and_codex_executors_populate_last_usage_on_execute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WFC_RUNTIME_SECONDS", "60")
    monkeypatch.setenv(PLUGIN_RUNTIME_ENV, "gemini")
    monkeypatch.setenv(PLUGIN_MODEL_ENV, "gemini-2.5-pro")
    monkeypatch.delenv(PLUGIN_EFFORT_ENV, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-synthetic")
    monkeypatch.setattr(
        gemini_executor.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0,
            stderr="input_tokens=400 output_tokens=100 total_tokens=500",
        ),
    )
    gem = GeminiCliExecutor()
    gem.execute(
        ExecuteAgentRequest(
            version=WIRE_VERSION,
            dispatch_id="a" * 32,
            input_sha="b" * 40,
            spec=AgentSpec("gemini", "google", "gemini-2.5-pro", None),
            role="dev",
            prompt="implement",
            deadline=9_999_999_999.0,
        )
    )
    assert gem.last_usage.input_tokens == 400
    assert gem.last_usage.output_tokens == 100
    assert gem.last_usage.total_tokens == 500
    assert gem.last_usage.cached_tokens is None

    codex_home = tmp_path / "codex_home"
    codex_home.mkdir()
    (codex_home / "auth.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv(PLUGIN_MODEL_ENV, "gpt-5-codex")
    monkeypatch.setenv(PLUGIN_EFFORT_ENV, "medium")
    monkeypatch.setattr(
        codex_executor.subprocess,
        "run",
        lambda *a, **kw: SimpleNamespace(
            returncode=0,
            stderr="tokens used\n2,250\n",
        ),
    )
    codex = CodexCliExecutor()
    codex.execute(
        ExecuteAgentRequest(
            version=WIRE_VERSION,
            dispatch_id="a" * 32,
            input_sha="b" * 40,
            spec=AgentSpec("codex", "openai", "gpt-5-codex", "medium"),
            role="dev",
            prompt="implement",
            deadline=9_999_999_999.0,
        )
    )
    assert codex.last_usage.total_tokens == 2250
    assert codex.last_usage.input_tokens is None


def test_run_review_cli_emits_telemetry_to_stderr_without_polluting_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = tmp_path / "bundle.json"
    bundle.write_text('{"task": {"task_id": "SH-06-4"}}', encoding="utf-8")
    monkeypatch.setenv("WFC_REVIEW_BUNDLE", str(bundle))

    class _FakeReviewer:
        def __init__(self) -> None:
            self.last_usage = CliUsageMetrics(
                input_tokens=111, output_tokens=22, total_tokens=133
            )

        def execute_review(
            self, request: ExecuteAgentRequest, bundle_path: Path
        ) -> str:
            return json.dumps(_verdict_payload())

    monkeypatch.setattr(
        worker_cli,
        "get_review_executor_factory",
        lambda runtime: _FakeReviewer,
    )
    req = _review_request(
        runtime="agy", provider="google", model="gemini-4-neon-medium", effort="medium"
    )
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    rc = worker_cli._run_review(
        stdin=io.StringIO(encode_request(req)),
        stdout=stdout_buf,
        stderr=stderr_buf,
    )
    assert rc == 0
    assert json.loads(stdout_buf.getvalue())["verdict"] == "APPROVED"
    assert stderr_buf.getvalue().startswith("WFC_TELEMETRY:")
    telemetry = json.loads(stderr_buf.getvalue().split("WFC_TELEMETRY:", 1)[1])
    assert telemetry == {"input_tokens": 111, "output_tokens": 22, "total_tokens": 133}
