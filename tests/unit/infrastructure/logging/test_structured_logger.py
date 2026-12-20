"""Unit tests for redacted JSONL/compact formatters, rotating dual sink, and server wiring."""

from __future__ import annotations

import io
import json
import logging
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

from agent_workflow.app_config import (
    AppConfig,
    GitHubSettings,
    ResolvedControllerSettings,
    WorkerSettings,
    WorkerTaskSettings,
)
from agent_workflow.infrastructure.logging.structured_logger import (
    JSONL_SCHEMA_FIELDS,
    CompactFormatter,
    JsonlFormatter,
    dual_sink_log_scope,
    service_log_scope,
)
from agent_workflow.interfaces.cli import watch_controller
from agent_workflow.interfaces.mcp import server as mcp_server
from agent_workflow.interfaces.webhook import server as webhook_server
from agent_workflow.observability.correlation import correlation_scope
from agent_workflow.observability.log_context import log_context

SECRET_DSN = "postgresql+psycopg://user:SUPER_SECRET_PW@db.example.invalid/wfc"
SECRET_GH = "ghp_SecretGitHubToken999"


def test_jsonl_formatter_emits_loki_schema_and_redacts_secrets():
    try:
        raise ValueError(f"boom {SECRET_DSN}")
    except ValueError:
        import sys

        record = logging.LogRecord(
            name="agent_workflow.dispatch",
            level=logging.ERROR,
            pathname=__file__,
            lineno=10,
            msg="Dispatch failed with %s",
            args=(SECRET_GH,),
            exc_info=sys.exc_info(),
        )
    record.event = "dispatch_failed"
    record.returncode = 2
    record.duration_ms = 142.5
    record.stderr_tail = f"Authorization: Bearer tok123\n{SECRET_DSN}"

    with (
        correlation_scope(correlation_id="corr-123"),
        log_context(
            service="controller",
            task_id="SH-06-1",
            dispatch_id="disp-9",
            phase="dispatch",
            round=1,
            runtime="codex",
        ),
    ):
        line = JsonlFormatter().format(record)

    assert len(line.splitlines()) == 1
    assert SECRET_DSN not in line
    assert SECRET_GH not in line
    assert "SUPER_SECRET_PW" not in line
    assert "tok123" not in line

    payload = json.loads(line)
    assert tuple(payload.keys()) == JSONL_SCHEMA_FIELDS
    assert payload["level"] == "ERROR"
    assert payload["service"] == "controller"
    assert payload["logger"] == "agent_workflow.dispatch"
    assert payload["event"] == "dispatch_failed"
    assert payload["correlation_id"] == "corr-123"
    assert payload["task_id"] == "SH-06-1"
    assert payload["dispatch_id"] == "disp-9"
    assert payload["phase"] == "dispatch"
    assert payload["round"] == 1
    assert payload["runtime"] == "codex"
    assert payload["error_type"] == "ValueError"
    assert payload["returncode"] == 2
    assert payload["duration_ms"] == 142.5
    assert "[REDACTED_TOKEN]" in payload["message"]
    assert "[REDACTED]" in payload["stderr_tail"]


def test_compact_formatter_is_single_line_and_redacts_secrets():
    record = logging.LogRecord(
        name="agent_workflow.watch",
        level=logging.WARNING,
        pathname=__file__,
        lineno=1,
        msg="failed with dsn=%s",
        args=(SECRET_DSN,),
        exc_info=None,
    )
    with (
        correlation_scope(correlation_id="corr-abc"),
        log_context(service="controller", task_id="T-1", phase="ci"),
    ):
        formatted = CompactFormatter().format(record)

    assert len(formatted.splitlines()) == 1
    assert "SUPER_SECRET_PW" not in formatted
    assert "[controller]" in formatted
    assert "task=T-1" in formatted
    assert "phase=ci" in formatted
    assert "corr=corr-abc" in formatted


def test_dual_sink_log_scope_writes_compact_stderr_and_rotates_jsonl(tmp_path: Path):
    logger = logging.getLogger("agent_workflow.test.dual")
    parent = logging.getLogger("agent_workflow")
    original = (list(parent.handlers), parent.level, parent.propagate)
    stream = io.StringIO()

    with (
        log_context(service="controller", task_id="T-9"),
        dual_sink_log_scope(
            scratch_dir=tmp_path,
            log_format="compact",
            max_bytes=250,
            backup_count=5,
            stream=stream,
        ),
    ):
        for i in range(6):
            logger.info("tick %d token=%s", i, SECRET_GH, extra={"event": "tick"})

    assert (list(parent.handlers), parent.level, parent.propagate) == original

    stderr_lines = stream.getvalue().splitlines()
    assert len(stderr_lines) == 6
    assert all(SECRET_GH not in line for line in stderr_lines)
    assert "[controller]" in stderr_lines[0]

    log_file = tmp_path / "logs" / "controller.jsonl"
    assert log_file.is_file()
    rotated = list((tmp_path / "logs").glob("controller.jsonl*"))
    assert len(rotated) >= 2

    all_jsonl = [
        line
        for path in rotated
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    assert len(all_jsonl) == 6
    for line in all_jsonl:
        assert SECRET_GH not in line
        parsed = json.loads(line)
        assert parsed["service"] == "controller"
        assert parsed["task_id"] == "T-9"
        assert parsed["event"] == "tick"


def test_dual_sink_log_scope_supports_json_terminal_and_unwritable_fallback(
    tmp_path: Path,
):
    blocked_scratch = tmp_path / "not_a_dir"
    blocked_scratch.write_text("file", encoding="utf-8")
    stream = io.StringIO()
    logger = logging.getLogger("agent_workflow.test.fallback")

    with (
        log_context(service="controller"),
        dual_sink_log_scope(
            scratch_dir=blocked_scratch,
            log_format="json",
            stream=stream,
        ),
    ):
        logger.info("still running", extra={"event": "heartbeat"})

    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert lines[0]["event"] == "log_file_fallback"
    assert lines[1]["event"] == "heartbeat"
    assert lines[1]["service"] == "controller"


def test_service_log_scope_and_mcp_webhook_wiring(monkeypatch, tmp_path: Path, capsys):
    mcp_calls: list[str] = []
    fake_mcp = Mock()
    fake_mcp.run.side_effect = lambda **kw: (
        logging.getLogger("agent_workflow.interfaces.mcp.server").info(
            "mcp_started", extra={"event": "mcp_started"}
        ),
        mcp_calls.append(kw["transport"]),
    )
    monkeypatch.setattr(mcp_server, "build_mcp_server", lambda: fake_mcp)
    mcp_server.main()
    assert mcp_calls == ["streamable-http"]
    mcp_payload = json.loads(capsys.readouterr().err.splitlines()[-1])
    assert mcp_payload["service"] == "mcp"
    assert mcp_payload["event"] == "mcp_started"

    secret_file = tmp_path / "webhook.secret"
    secret_file.write_bytes(b"a" * 40)
    monkeypatch.setenv("PG_RUNTIME_DSN", "postgresql+psycopg://u:p@localhost/db")
    monkeypatch.setenv("WFC_WEBHOOK_SECRET_FILE", str(secret_file))
    monkeypatch.setenv("WFC_CONTROLLER_INSTALLATION_ID", "42")

    fake_http = Mock()
    fake_http.serve_forever.side_effect = lambda **_kw: logging.getLogger(
        "agent_workflow.interfaces.webhook.server"
    ).info("webhook_started", extra={"event": "webhook_started"})
    monkeypatch.setattr(
        webhook_server, "compose_webhook", lambda _cfg: nullcontext(Mock())
    )
    monkeypatch.setattr(webhook_server, "WebhookHTTPServer", lambda *_a: fake_http)
    webhook_server.main()
    webhook_payload = json.loads(capsys.readouterr().err.splitlines()[-1])
    assert webhook_payload["service"] == "webhook"
    assert webhook_payload["event"] == "webhook_started"


def test_watch_command_writes_rotating_jsonl_file(monkeypatch, tmp_path: Path, capsys):
    monkeypatch.setenv("PG_RUNTIME_DSN", "postgresql+psycopg://u:p@localhost/db")
    monkeypatch.setenv("WFC_LOG_FORMAT", "json")

    settings = ResolvedControllerSettings(
        app_config=AppConfig(pg_runtime_dsn="postgresql+psycopg://u:p@localhost/db"),
        controller=GitHubSettings(
            app_id=1,
            installation_id=2,
            app_slug="ctrl",
            bot_id=3,
            pem="/tmp/ctrl.pem",
        ),
        worker=WorkerSettings(
            repository="builacviet/agent-workflow",
            scratch=str(tmp_path),
            worktrees_root=str(tmp_path / "wt"),
            tasks={
                "T-1": WorkerTaskSettings(
                    worktree=str(tmp_path / "wt" / "t1"),
                    write_paths=("src/agent_workflow/observability",),
                    handoff_path=str(tmp_path / "wt" / "t1" / "handoff.md"),
                )
            },
            timeout_seconds=300,
            app_id=10,
            installation_id=20,
            app_slug="worker",
            bot_id=30,
            pem="/tmp/worker.pem",
            provider="codex",
            agent_runtime_image_id="sha256:" + "a" * 64,
        ),
    )

    ci = Mock()
    ci.execute.side_effect = lambda *_a, **_kw: (
        logging.getLogger("agent_workflow.ci").info("ci tick"),
        (),
    )[1]
    review = Mock()
    review.execute.return_value = Mock(reviewed=False)
    dispatch = Mock()
    dispatch.execute.return_value = False
    dispatch.list_blocked_dispatches.return_value = ()

    watch_controller.run_watch_command(
        interval_seconds=1.0,
        max_ticks=1,
        prepare_ci=lambda: settings,
        prepare_dispatch=lambda: settings,
        compose_ci=lambda _c: nullcontext(ci),
        compose_review=lambda _c: nullcontext(review),
        compose_dispatch=lambda _c: nullcontext(dispatch),
        log_scope=nullcontext,
        sleep=lambda _s: None,
    )

    err_lines = capsys.readouterr().err.splitlines()
    assert any(json.loads(line)["phase"] == "ci" for line in err_lines)
    jsonl_file = tmp_path / "logs" / "controller.jsonl"
    assert jsonl_file.is_file()
    file_lines = [
        json.loads(line) for line in jsonl_file.read_text(encoding="utf-8").splitlines()
    ]
    assert any(
        item["service"] == "controller" and item["phase"] == "ci" for item in file_lines
    )
    assert service_log_scope is not None
