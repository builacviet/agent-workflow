"""Layer: Interfaces/Webhook
Responsibility: Serve bounded signed webhook HTTP requests without request logging.
Dependencies: Application and Domain errors, webhook receiver, standard HTTP server.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from agent_workflow.application.exceptions import (
    InvalidApplicationRequestError,
    PersistenceUnavailableError,
)
from agent_workflow.domain.exceptions import DomainError
from agent_workflow.interfaces.webhook.github_receiver import (
    DEFAULT_MAX_BODY_BYTES,
    WEBHOOK_PATH,
    GitHubWebhookReceiver,
)
from agent_workflow.observability.redaction import sanitize_log_text

_LOGGER = logging.getLogger(__name__)
METRICS_PATH = "/metrics"
_PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
_METRICS_BODY = (
    b"# HELP agent_workflow_service_up Whether the service is up (1 = up).\n"
    b"# TYPE agent_workflow_service_up gauge\n"
    b'agent_workflow_service_up{service="webhook"} 1\n'
)


class _RateLimit:
    def __init__(self, limit: int = 120):
        self._times = deque()
        self._limit = limit
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            now = time.monotonic()
            while self._times and self._times[0] <= now - 60:
                self._times.popleft()
            if len(self._times) >= self._limit:
                return False
            self._times.append(now)
            return True


class WebhookHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address,
        receiver: GitHubWebhookReceiver,
        *,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    ):
        if type(max_body_bytes) is not int or max_body_bytes <= 0:
            raise ValueError("invalid webhook body cap")
        self.receiver = receiver
        self.max_body_bytes = max_body_bytes
        self.rate = _RateLimit()
        super().__init__(address, WebhookHandler)


class WebhookHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: WebhookHTTPServer

    def log_message(self, *args):
        # No request URL, signature or raw-body logging.
        return

    def _reply(
        self,
        status: HTTPStatus,
        *,
        body: bytes = b"",
        content_type: str | None = None,
    ) -> None:
        self.send_response(int(status))
        if content_type is not None:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(body)
        self.close_connection = True

    def do_POST(self) -> None:
        if self.path != WEBHOOK_PATH:
            return self._reply(HTTPStatus.NOT_FOUND)
        if not self.server.rate.allow():
            return self._reply(HTTPStatus.TOO_MANY_REQUESTS)
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or self.headers.get("Transfer-Encoding"):
            return self._reply(HTTPStatus.BAD_REQUEST)
        raw = lengths[0]
        if not raw.isdecimal() or len(raw) > 10:
            return self._reply(HTTPStatus.BAD_REQUEST)
        length = int(raw)
        if length < 1:
            return self._reply(HTTPStatus.BAD_REQUEST)
        if length > self.server.max_body_bytes:
            return self._reply(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        body = self.rfile.read(length)
        if len(body) != length:
            return self._reply(HTTPStatus.BAD_REQUEST)
        try:
            status = self.server.receiver.handle(
                "POST",
                self.path,
                self.headers.raw_items(),
                body,
            )
        except InvalidApplicationRequestError:
            status = HTTPStatus.BAD_REQUEST
        except DomainError:
            status = HTTPStatus.CONFLICT
        except (PersistenceUnavailableError, OSError):
            status = HTTPStatus.SERVICE_UNAVAILABLE
        except Exception as exc:
            # Unexpected application/transport failures are internal errors.
            _LOGGER.error(
                "webhook_request_failed method=%s status=%s error_type=%s detail=%s",
                "POST",
                int(HTTPStatus.INTERNAL_SERVER_ERROR),
                type(exc).__name__,
                sanitize_log_text(str(exc), max_length=300),
                extra={
                    "event": "webhook_request_failed",
                    "phase": "webhook",
                    "error_type": type(exc).__name__,
                },
            )
            status = HTTPStatus.INTERNAL_SERVER_ERROR
        return self._reply(status)

    def do_GET(self) -> None:
        if self.path == METRICS_PATH:
            return self._reply(
                HTTPStatus.OK,
                body=_METRICS_BODY,
                content_type=_PROMETHEUS_CONTENT_TYPE,
            )
        return self._reply(
            HTTPStatus.METHOD_NOT_ALLOWED
            if self.path == WEBHOOK_PATH
            else HTTPStatus.NOT_FOUND
        )

    def _method_not_allowed_or_not_found(self) -> None:
        return self._reply(
            HTTPStatus.METHOD_NOT_ALLOWED
            if self.path in {WEBHOOK_PATH, METRICS_PATH}
            else HTTPStatus.NOT_FOUND
        )

    do_PUT = _method_not_allowed_or_not_found
    do_DELETE = _method_not_allowed_or_not_found
