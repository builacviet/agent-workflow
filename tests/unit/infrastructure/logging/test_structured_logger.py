"""Unit tests for redacted JSONL/compact formatters, rotating dual sink, and server wiring."""

from __future__ import annotations

import io
import json
import logging
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest

from agent_workflow.app_config import (
    AppConfig,
    GitHubSettings,
    ResolvedControllerSettings,
    WorkerSettings,
    WorkerTaskSettings,
)
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.infrastructure.logging.structured_logger import (
    JSONL_SCHEMA_FIELDS,
    CompactFormatter,
    JsonlFormatter,
    dual_sink_log_scope,
    service_log_scope,
)
from agent_workflow.infrastructure.logging.task_log_reader import TaskLogReader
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


def test_formatters_redact_bound_and_sanitize_every_context_string_field():
    context_fields = {
        "service": 64,
        "task_id": 128,
        "dispatch_id": 128,
        "phase": 64,
        "runtime": 64,
    }
    for field_name, max_len in context_fields.items():
        secret_val = f"token=super-secret-{field_name} {SECRET_GH}\n\r\x1b[31m"
        oversized_val = f"{field_name}-" + ("x" * 300)

        for raw_val, is_secret in ((secret_val, True), (oversized_val, False)):
            record = logging.LogRecord(
                name="agent_workflow.test.ctx",
                level=logging.INFO,
                pathname=__file__,
                lineno=1,
                msg="context check",
                args=(),
                exc_info=None,
            )
            with log_context(**{field_name: raw_val}):
                json_line = JsonlFormatter().format(record)
                compact_line = CompactFormatter().format(record)

            assert len(json_line.splitlines()) == 1
            assert len(compact_line.splitlines()) == 1
            assert "\n" not in json_line and "\r" not in json_line
            assert "\n" not in compact_line and "\r" not in compact_line
            assert "\x1b" not in json_line and "\x1b" not in compact_line

            parsed = json.loads(json_line)
            field_out = parsed[field_name]
            assert isinstance(field_out, str)
            assert len(field_out) <= max_len

            if is_secret:
                assert f"super-secret-{field_name}" not in json_line
                assert f"super-secret-{field_name}" not in compact_line
                assert SECRET_GH not in json_line
                assert SECRET_GH not in compact_line
            else:
                assert field_out.endswith("...")
                assert len(field_out) == max_len


def test_dual_sink_runtime_write_failure_disables_file_sink_without_secret_leak(
    monkeypatch, tmp_path: Path, capsys
):
    stream = io.StringIO()
    logger = logging.getLogger("agent_workflow.test.write_fail")
    monkeypatch.setattr(logging, "raiseExceptions", True)

    def _boom_write(self, record):
        raise OSError(f"write failed {SECRET_DSN}")

    monkeypatch.setattr(logging.FileHandler, "emit", _boom_write)

    with (
        log_context(service="controller", task_id="T-FAIL-1"),
        dual_sink_log_scope(
            scratch_dir=tmp_path,
            log_format="json",
            stream=stream,
        ),
    ):
        logger.error("first secret=%s token=%s", "raw-secret-1", SECRET_GH)
        logger.info("second secret=%s", SECRET_DSN)

    raw_stderr = capsys.readouterr().err
    assert "raw-secret-1" not in raw_stderr
    assert SECRET_GH not in raw_stderr
    assert SECRET_DSN not in raw_stderr
    assert "--- Logging error ---" not in raw_stderr

    terminal_text = stream.getvalue()
    assert "raw-secret-1" not in terminal_text
    assert SECRET_GH not in terminal_text
    assert SECRET_DSN not in terminal_text

    records = [json.loads(line) for line in terminal_text.splitlines()]
    events = [item.get("event") for item in records]
    assert events.count("log_file_fallback") == 1
    assert any("first" in item["message"] for item in records)
    assert any("second" in item["message"] for item in records)


def test_dual_sink_runtime_rollover_failure_disables_file_sink_without_secret_leak(
    monkeypatch, tmp_path: Path, capsys
):
    stream = io.StringIO()
    logger = logging.getLogger("agent_workflow.test.rollover_fail")
    monkeypatch.setattr(logging, "raiseExceptions", True)

    def _boom_rollover(self):
        raise OSError("disk full during rollover")

    monkeypatch.setattr(
        logging.handlers.RotatingFileHandler, "doRollover", _boom_rollover
    )

    with (
        log_context(service="controller", task_id="T-FAIL-2"),
        dual_sink_log_scope(
            scratch_dir=tmp_path,
            log_format="compact",
            max_bytes=1,
            backup_count=5,
            stream=stream,
        ),
    ):
        logger.error("rollover secret=%s token=%s", "raw-secret-2", SECRET_GH)
        logger.info("continued terminal logging %s", SECRET_DSN)

    raw_stderr = capsys.readouterr().err
    assert "raw-secret-2" not in raw_stderr
    assert SECRET_GH not in raw_stderr
    assert SECRET_DSN not in raw_stderr
    assert "--- Logging error ---" not in raw_stderr

    terminal_lines = stream.getvalue().splitlines()
    assert len(terminal_lines) == 3
    assert all("raw-secret-2" not in line for line in terminal_lines)
    assert all(SECRET_GH not in line for line in terminal_lines)
    assert all(SECRET_DSN not in line for line in terminal_lines)
    assert any(
        "disabled file sink and falling back to stderr" in line
        for line in terminal_lines
    )
    assert any("continued terminal logging" in line for line in terminal_lines)


@pytest.mark.parametrize(
    "status,end",
    [("IN_PROGRESS", 5000), ("BLOCKED", 2300), ("ESCALATED", 2300), ("MERGED", 2300)],
)
def test_task_log_reader_lifecycle_window_and_incremental_cursor(
    monkeypatch, status, end
):
    monkeypatch.setattr(
        "agent_workflow.infrastructure.logging.task_log_reader.time", lambda: 5000
    )
    requests = []

    def handler(request):
        requests.append(dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "data": {
                    "result": [
                        {
                            "values": [
                                [
                                    "1500000000000",
                                    json.dumps(
                                        {
                                            "task_id": "TASK-1",
                                            "ts": "1970-01-01T00:25:00Z",
                                            "message": SECRET_GH,
                                        }
                                    ),
                                ]
                            ]
                        }
                    ]
                }
            },
        )

    reader = TaskLogReader(
        loki_url="http://loki", transport=httpx.MockTransport(handler)
    )
    entries, source = reader.read_with_source(
        "TASK-1", created_at=1000, updated_at=2000, status=status
    )
    assert source == "loki"
    assert SECRET_GH not in entries[0].message
    assert entries[0].timestamp_ns == 1500000000000
    assert requests[0]["start"] == str(700 * 10**9)
    assert requests[0]["end"] == str(end * 10**9)
    assert '|= "TASK-1" | json | task_id="TASK-1"' in requests[0]["query"]
    reader.read_task_logs(
        "TASK-1",
        created_at=1000,
        updated_at=2000,
        status=status,
        since_ns=1500000000000,
    )
    assert requests[1]["start"] == "1500000000001"
    assert requests[1]["direction"] == "FORWARD"


def test_task_log_reader_jsonl_fallback_cursor_and_bounds(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "agent_workflow.infrastructure.logging.task_log_reader.time", lambda: 5000
    )
    path = tmp_path / "controller.jsonl"
    path.write_text(
        "\n".join(
            [
                "invalid json",
                "[]",
                json.dumps(
                    {
                        "task_id": "OTHER",
                        "ts": "1970-01-01T00:25:00Z",
                        "message": "other",
                    }
                ),
                *[
                    json.dumps(
                        {
                            "task_id": "TASK-1",
                            "ts": f"1970-01-01T00:25:0{i}Z",
                            "message": SECRET_GH,
                        }
                    )
                    for i in range(4)
                ],
            ]
        )
        + "\n"
    )
    reader = TaskLogReader(
        loki_url="http://loki",
        controller_log_path=path,
        transport=httpx.MockTransport(lambda request: httpx.Response(503)),
    )
    entries, source = reader.read_with_source(
        "TASK-1", created_at=1000, status="IN_PROGRESS", limit=2
    )
    assert source == "jsonl"
    assert [entry.timestamp_ns for entry in entries] == [1502 * 10**9, 1503 * 10**9]
    entries = reader.read_task_logs(
        "TASK-1", created_at=1000, since_ns=1500 * 10**9, limit=2
    )
    assert [entry.timestamp_ns for entry in entries] == [1501 * 10**9, 1502 * 10**9]
    assert all(SECRET_GH not in entry.message for entry in entries)
    assert reader.read_task_logs("TASK-1", limit=0) == []
    assert TaskLogReader().read_with_source("TASK-1") == ([], "unavailable")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"task_id": "../bad"},
        {"task_id": ""},
        {"task_id": "OK", "limit": -1},
        {"task_id": "OK", "limit": True},
        {"task_id": "OK", "since_ns": -1},
    ],
)
def test_task_log_reader_rejects_invalid_input_without_io(kwargs):
    handler = Mock()
    reader = TaskLogReader(
        loki_url="http://loki", transport=httpx.MockTransport(handler)
    )
    with pytest.raises(BusinessRuleError):
        reader.read_task_logs(**kwargs)
    handler.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        [],
        None,
        {"data": []},
        {"data": {"result": None}},
        {"data": {"result": [{"values": None}]}},
    ],
)
def test_task_log_reader_malformed_loki_fails_to_fallback(payload):
    reader = TaskLogReader(
        loki_url="http://loki",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json=payload)
        ),
    )
    assert reader.read_with_source("TASK-1") == ([], "unavailable")
