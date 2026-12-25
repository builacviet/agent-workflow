"""Offline socket regression for the signed, bounded webhook transport."""

import hmac
import http.client
import json
import threading
import uuid
from contextlib import contextmanager
from http import HTTPStatus
from pathlib import Path
from unittest.mock import MagicMock, Mock, call

import pytest

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.application.webhook.receive_webhook import ReceiveWebhookUseCase
from agent_workflow.composition import webhook_deps
from agent_workflow.domain.exceptions import DomainError
from agent_workflow.domain.webhook.inbox import InboxResult
from agent_workflow.infrastructure.database.repositories.webhook_inbox_repository import (
    SqlAlchemyWebhookInboxRepository,
)
from agent_workflow.infrastructure.database.session_factory import (
    PostgresUnavailableError,
)
from agent_workflow.interfaces.webhook import server as webhook_server
from agent_workflow.interfaces.webhook.github_receiver import GitHubWebhookReceiver
from agent_workflow.interfaces.webhook.http_server import WebhookHTTPServer

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def endpoint(*, max_body=1024, outcomes=(InboxResult.INSERTED,)):
    inbox = Mock()
    inbox.record.side_effect = outcomes
    receiver = GitHubWebhookReceiver(
        use_case=ReceiveWebhookUseCase(inbox=inbox),
        secret=b"z" * 32,
        installation_id=17,
    )
    server = WebhookHTTPServer(("127.0.0.1", 0), receiver, max_body_bytes=max_body)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


def send(port, method="POST", path="/webhooks/github", body=b"x", headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    conn.request(method, path, body, headers=headers or {})
    response = conn.getresponse()
    code = response.status
    response.read()
    conn.close()
    return code


def signed(body):
    return {
        "X-Hub-Signature-256": "sha256=" + hmac.digest(b"z" * 32, body, "sha256").hex(),
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": str(uuid.uuid4()),
    }


def payload():
    return json.dumps(
        {
            "action": "synchronize",
            "repository": {"full_name": "builacviet/agent-workflow"},
            "installation": {"id": 17},
            "number": 42,
            "pull_request": {"head": {"sha": "a" * 40}},
        }
    ).encode()


def test_real_http_accepts_signed_replay_once():
    with endpoint(outcomes=(InboxResult.INSERTED, InboxResult.DUPLICATE)) as port:
        body = payload()
        assert send(port, body=body, headers=signed(body)) == 202
        assert send(port, body=body, headers=signed(body)) == 200


def test_rejects_bad_signature_wrong_path_and_big_body():
    with endpoint() as port:
        body = payload()
        headers = signed(body)
        headers["X-Hub-Signature-256"] = "sha256=" + "a" * 64
        assert send(port, body=body, headers=headers) == 403
        assert send(port, path="/mcp", body=b"") == 404
        assert send(port, body=None, headers={"Content-Length": "2048"}) == 413


def test_http_method_never_forwards_to_mcp():
    with endpoint() as port:
        assert send(port, method="GET", body=b"") == HTTPStatus.METHOD_NOT_ALLOWED


def _main_environment(monkeypatch, tmp_path):
    secret = tmp_path / "secret"
    secret.write_bytes(b"z" * 32)
    monkeypatch.setenv("WFC_WEBHOOK_SECRET_FILE", str(secret))
    monkeypatch.setenv("WFC_CONTROLLER_INSTALLATION_ID", "17")
    monkeypatch.setenv("WFC_WEBHOOK_PORT", "0")
    monkeypatch.delenv("PG_RUNTIME_DSN", raising=False)
    monkeypatch.delenv("WFC_WEBHOOK_DB_PATH", raising=False)


def test_main_selects_pg_only_and_closes_factory(monkeypatch, tmp_path):
    _main_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("PG_RUNTIME_DSN", "postgresql+psycopg://user:pass@localhost/db")
    factory = MagicMock()
    factory.__enter__.return_value = factory
    monkeypatch.setattr(webhook_deps.PostgresFactory, "open", lambda _: factory)
    server = MagicMock()
    cleanup = Mock()
    cleanup.attach_mock(server.server_close, "server_close")
    cleanup.attach_mock(factory.__exit__, "factory_exit")
    receivers = []

    def capture_server(address, receiver):
        assert address == ("0.0.0.0", 0)
        receivers.append(receiver)
        return server

    monkeypatch.setattr(webhook_server, "WebhookHTTPServer", capture_server)

    webhook_server.main()

    assert len(receivers) == 1
    inbox = receivers[0]._use_case._inbox
    assert isinstance(inbox, SqlAlchemyWebhookInboxRepository)
    assert inbox._session_scope is factory.get_scoped_session
    server.serve_forever.assert_called_once_with(poll_interval=0.5)
    assert cleanup.mock_calls == [
        call.server_close(),
        call.factory_exit(None, None, None),
    ]


@pytest.mark.parametrize("failure", ["bind", "serve"])
def test_main_closes_factory_on_server_failure(monkeypatch, tmp_path, failure):
    _main_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("PG_RUNTIME_DSN", "postgresql+psycopg://user:pass@localhost/db")
    factory = MagicMock()
    factory.__enter__.return_value = factory
    monkeypatch.setattr(webhook_deps.PostgresFactory, "open", lambda _: factory)
    server = MagicMock()
    if failure == "serve":
        server.serve_forever.side_effect = RuntimeError("serve failed")

    def build_server(*_):
        if failure == "bind":
            raise OSError("bind failed")
        return server

    monkeypatch.setattr(webhook_server, "WebhookHTTPServer", build_server)
    with pytest.raises((OSError, RuntimeError)):
        webhook_server.main()
    factory.__exit__.assert_called_once()
    if failure == "serve":
        server.server_close.assert_called_once()
    else:
        server.server_close.assert_not_called()


def test_missing_dsn_fails_before_socket(monkeypatch, tmp_path):
    _main_environment(monkeypatch, tmp_path)
    monkeypatch.setattr(
        webhook_deps.PostgresFactory, "open", lambda _: pytest.fail("PG opened")
    )
    monkeypatch.setattr(
        webhook_server, "WebhookHTTPServer", lambda *a: pytest.fail("socket opened")
    )
    with pytest.raises(ValueError, match="PG_RUNTIME_DSN"):
        webhook_server.main()


@pytest.mark.parametrize(
    "dsn", ["", "sqlite:///wrong", "postgresql://user:pass@host/db"]
)
def test_invalid_explicit_dsn_fails_before_socket(monkeypatch, tmp_path, dsn):
    _main_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("PG_RUNTIME_DSN", dsn)
    monkeypatch.setattr(
        webhook_server, "WebhookHTTPServer", lambda *a: pytest.fail("socket opened")
    )
    with pytest.raises(ValueError, match="PG_RUNTIME_DSN"):
        webhook_server.main()


def test_unavailable_pg_fails_before_socket(monkeypatch, tmp_path):
    _main_environment(monkeypatch, tmp_path)
    monkeypatch.setenv("PG_RUNTIME_DSN", "postgresql+psycopg://user:pass@localhost/db")

    def fail_open(_):
        raise PostgresUnavailableError(
            "PostgreSQL connection or schema readiness check failed"
        )

    monkeypatch.setattr(webhook_deps.PostgresFactory, "open", fail_open)
    monkeypatch.setattr(
        webhook_server, "WebhookHTTPServer", lambda *a: pytest.fail("socket opened")
    )
    with pytest.raises(PostgresUnavailableError):
        webhook_server.main()


@pytest.mark.parametrize(
    ("error_type", "expected_status"),
    [
        (PostgresUnavailableError, 503),
        (RuntimeError, 500),
        (InvalidApplicationRequestError, 400),
        (DomainError, 409),
    ],
)
def test_http_layer_maps_error_by_ownership_and_allows_retry(
    error_type, expected_status
):
    class FailingInbox:
        def __init__(self):
            self.calls = 0

        def record(self, notification, digest):
            self.calls += 1
            if self.calls == 1:
                raise error_type("private database detail")
            return InboxResult.INSERTED

    inbox = FailingInbox()
    receiver = GitHubWebhookReceiver(
        use_case=ReceiveWebhookUseCase(inbox=inbox),
        secret=b"z" * 32,
        installation_id=17,
    )
    server = WebhookHTTPServer(("127.0.0.1", 0), receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        body = payload()
        headers = signed(body)
        assert (
            send(server.server_address[1], body=body, headers=headers)
            == expected_status
        )
        assert send(server.server_address[1], body=body, headers=headers) == 202
        assert inbox.calls == 2
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


def test_repository_compose_webhook_selects_postgres_only_image():
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    service = compose.split("\n  webhook:\n", 1)[1].split("\n  router:\n", 1)[0]
    dockerfile = (ROOT / "docker" / "control-plane.Dockerfile").read_text(
        encoding="utf-8"
    )

    assert "dockerfile: docker/control-plane.Dockerfile" in service
    assert "target: webhook" in service
    assert ".runtime/controller-webhook.env" in service
    assert "WFC_WEBHOOK_DB_PATH" not in service
    assert "/state" not in service
    assert "docker/mcp.Dockerfile" not in service
    assert "WFC_SECRETS_DIR" in service
    assert "controller-webhook-secret" in service
    for forbidden in (
        "GITHUB_TOKEN",
        "GITHUB_APP_PRIVATE_KEY",
        "docker.sock",
        "mcp:",
    ):
        assert forbidden not in service
    webhook_stage = dockerfile.split("AS webhook", 1)[1]
    assert '".[postgres]"' in webhook_stage or "'.[postgres]'" in webhook_stage
    assert '"agent_workflow.interfaces.webhook.server"' in webhook_stage
    assert "USER webhook" in webhook_stage


def test_get_metrics_returns_prometheus_format_without_secrets(monkeypatch):
    monkeypatch.setenv("WFC_WEBHOOK_SECRET", "super-secret-webhook-token")
    with endpoint() as port:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        conn.request("GET", "/metrics")
        response = conn.getresponse()
        body = response.read().decode("utf-8")
        content_type = response.getheader("Content-Type")
        cache_control = response.getheader("Cache-Control")
        conn.close()

        assert response.status == 200
        assert content_type == "text/plain; version=0.0.4; charset=utf-8"
        assert cache_control == "no-store"
        assert "# HELP agent_workflow_service_up" in body
        assert "# TYPE agent_workflow_service_up gauge" in body
        assert 'agent_workflow_service_up{service="webhook"} 1\n' in body
        assert "super-secret-webhook-token" not in body
        assert "z" * 32 not in body

        assert send(port, method="PUT", path="/metrics", body=b"") == 405
        assert send(port, method="DELETE", path="/metrics", body=b"") == 405
        assert send(port, method="POST", path="/metrics", body=b"") == 404
