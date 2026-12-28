"""Real loopback regressions for total HTTP deadline, never GitHub/model calls."""

from __future__ import annotations

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock, call

import pytest

from agent_workflow.application.dispatch.ports import DispatchClaim
from agent_workflow.application.dispatch.run_dispatch_pass import RunDispatchPassUseCase
from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeExecutionError,
)
from agent_workflow.budget import cleanup_budget, dispatch_budget
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.workers.trusted_git.infrastructure import app_auth


@pytest.fixture
def loopback(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    stop = threading.Event()
    started = threading.Event()
    headers = threading.Event()
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            paths.append(self.path)
            started.set()
            try:
                if self.path == "/slow_headers":
                    stop.wait(10)
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/fast")
                    self.end_headers()
                    return
                body = b'{"ok":true}'
                if self.path == "/invalid":
                    body = b"synthetic-secret-not-json"
                if self.path == "/oversize":
                    body = b"x" * 2_000_001
                if self.path == "/empty":
                    body = b""
                if self.path == "/trickle":
                    body = b'{"value":"' + b"x" * 512 + b'"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                headers.set()
                if self.path == "/trickle":
                    for byte in body:
                        if stop.wait(0.03):
                            break
                        self.wfile.write(bytes([byte]))
                        self.wfile.flush()
                else:
                    self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(
        target=lambda: server.serve_forever(poll_interval=0.05), daemon=True
    )
    thread.start()
    worker = Path(app_auth.__file__).with_name("http_transport.py")
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    # Inject loopback only into the test child. Production origin is fixed HTTPS;
    # no configurable origin, credentials or local-server hook is shipped there.
    code = (
        "import importlib.util; "
        f"spec=importlib.util.spec_from_file_location('http_worker',{str(worker)!r}); "
        "module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
        f"module.API_ORIGIN={origin!r}; module.main()"
    )
    command = [sys.executable, "-c", code]
    monkeypatch.setattr(app_auth, "_http_worker_command", lambda: command)
    popen = app_auth.subprocess.Popen
    processes = []

    def launch(*args, **kwargs):
        process = popen(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(app_auth.subprocess, "Popen", launch)
    try:
        yield SimpleNamespace(
            started=started,
            headers=headers,
            paths=paths,
            processes=processes,
            command=command,
        )
    finally:
        stop.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("endpoint", ["/slow_headers", "/trickle"])
def test_http_total_deadline_kills_and_reaps_request_worker(loopback, endpoint):
    started = time.monotonic()
    with dispatch_budget(time.time() + 5):
        with pytest.raises(RuntimeExecutionError) as error:
            app_auth.request_json("GET", endpoint, "synthetic-secret-only")
    assert time.monotonic() - started < 8
    assert loopback.started.is_set()
    if endpoint == "/trickle":
        assert loopback.headers.is_set()
    assert loopback.paths == [endpoint]
    assert len(loopback.processes) == 1
    assert loopback.processes[0].poll() is not None
    assert loopback.processes[0].returncode != 0
    assert "synthetic-secret-only" not in str(error.value)
    assert all("synthetic-secret-only" not in arg for arg in loopback.command)


def test_fast_response_and_redirect_refusal(loopback):
    with dispatch_budget(time.time() + 10):
        assert app_auth.request_json("GET", "/fast", "synthetic") == {"ok": True}
        with pytest.raises(RuntimeExecutionError):
            app_auth.request_json("GET", "/redirect", "synthetic")
    assert loopback.paths == ["/fast", "/redirect"]
    assert all(process.poll() is not None for process in loopback.processes)


def test_trickle_timeout_runs_cleanup_and_blocks_dispatch(loopback):
    task_id = "HTTP-DEADLINE"
    sha = "a" * 40
    ports = Mock()
    ports.leadership.try_acquire.return_value = True
    ports.leadership.is_held.return_value = True
    ports.ledger.claim.return_value = DispatchClaim(
        dispatch_id="dispatch",
        task_id=task_id,
        round_number=0,
        input_sha=sha,
        deadline=time.time() + 5,
        identity=DispatchIdentity(1, 2, "fixture-app", 123),
    )
    ports.assignment.get_coder_assignment.return_value = {
        "task_id": task_id,
        "status": "READY",
        "completed_review_rounds": 0,
        "current_head_sha": None,
        "base_sha": sha,
    }
    effects = []

    def execute(_claim, _context, guard):
        try:
            guard()
            app_auth.request_json("GET", "/trickle", "synthetic-only")
            effects.extend(["ref", "pr", "handoff"])
            return SimpleNamespace(head_sha="b" * 40)
        finally:
            with cleanup_budget():
                effects.append("cleanup")

    dispatch = RunDispatchPassUseCase(
        ports.leadership, ports.ledger, ports.assignment, Mock(execute=execute)
    )
    started = time.monotonic()
    with pytest.raises(RuntimeExecutionError):
        dispatch.execute({task_id}, timeout=60)
    assert time.monotonic() - started < 8
    assert loopback.headers.is_set()
    assert effects == ["cleanup"]
    assert all(process.poll() is not None for process in loopback.processes)
    ports.ledger.finish.assert_not_called()
    ports.ledger.block.assert_called_once_with(
        "dispatch", ANY, error_code="WORKER_TIMEOUT"
    )
    assert ports.mock_calls.index(
        call.ledger.block("dispatch", ANY, error_code="WORKER_TIMEOUT")
    ) < ports.mock_calls.index(call.leadership.release())


@pytest.mark.parametrize("endpoint", ["/invalid", "/oversize"])
def test_worker_response_limits_and_errors_are_sanitized(loopback, endpoint):
    with dispatch_budget(time.time() + 10):
        with pytest.raises(RuntimeExecutionError) as error:
            app_auth.request_json("GET", endpoint, "synthetic-secret-only")
    assert "synthetic-secret" not in str(error.value)
    assert all(process.poll() is not None for process in loopback.processes)


def test_empty_worker_response_remains_none(loopback):
    with dispatch_budget(time.time() + 10):
        assert app_auth.request_json("GET", "/empty", "synthetic") is None
    assert loopback.processes[0].returncode == 0


@pytest.mark.parametrize(
    "endpoint", ["//external.example/path", "https://external.example"]
)
def test_invalid_endpoint_never_starts_http_worker(loopback, endpoint):
    with pytest.raises(RuntimeAdmissionError):
        app_auth.request_json("GET", endpoint, "synthetic")
    assert loopback.processes == []
    assert loopback.paths == []
