"""Layer: Infrastructure
Responsibility: Execute one bounded HTTP request without redirects or credential output.
Dependencies: Standard library, canonical errors/budget and worker-local adapters.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

_LOGGER = logging.getLogger(__name__)
_PEM_RE = re.compile(
    r"-----BEGIN [^-]+-----.*?(?:-----END [^-]+-----|$)",
    re.IGNORECASE | re.DOTALL,
)
_DSN_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:@]+):([^@\s]+)@")
_AUTH_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/]+=*")
_TOKEN_RE = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]+|"
    r"xox[baprs]-[A-Za-z0-9-]+|AIza[0-9A-Za-z_-]+|ya29\.[A-Za-z0-9._-]+)\b"
)
_KV_RE = re.compile(
    r"(?i)(?P<kq>[\"']?)\b"
    r"(?P<key>password|passwd|secret|token|api[_-]?key|apikey|access[_-]?key|"
    r"private[_-]?key|client[_-]?secret|dsn|authorization)"
    r"\b(?P=kq)\s*(?P<sep>[:=])\s*"
    r"(?P<val>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^\s,;}\]]+)"
)
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _redact_detail(raw: str, max_length: int = 300) -> str:
    redacted = _PEM_RE.sub("[REDACTED_PEM]", raw)
    redacted = _DSN_RE.sub(r"\1[REDACTED]@", redacted)
    redacted = _AUTH_RE.sub(r"\1 [REDACTED]", redacted)
    redacted = _TOKEN_RE.sub("[REDACTED_TOKEN]", redacted)
    redacted = _KV_RE.sub(r"\g<kq>\g<key>\g<kq>\g<sep>[REDACTED]", redacted)
    single_line = _CTRL_RE.sub(" ", redacted).strip()
    if len(single_line) <= max_length:
        return single_line
    return single_line[: max_length - 3].rstrip() + "..."


API_ORIGIN = "https://api.github.com"
MAX_RESPONSE_BYTES = 2_000_000
MAX_INPUT_BYTES = 16_000_000


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        raise ValueError("redirect refused")


def request(method: str, endpoint: str, token: str, payload: dict | None) -> bytes:
    if not endpoint.startswith("/") or endpoint.startswith("//"):
        raise ValueError("invalid endpoint")
    data = None if payload is None else json.dumps(payload).encode()
    outgoing = Request(
        API_ORIGIN + endpoint,
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
            "Content-Type": "application/json",
            "User-Agent": "my-wfc-phase31",
        },
    )
    # Socket timeout is only a secondary guard. Parent kills/reaps this worker
    # on the total deadline, including DNS/connect/TLS/headers/body/proxy waits.
    with build_opener(NoRedirect()).open(outgoing, timeout=20) as response:
        body = response.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise ValueError("response too large")
    return body


def main() -> None:
    method_label = "unknown"
    endpoint_label = "unknown"
    try:
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("request too large")
        data = json.loads(raw)
        if isinstance(data, dict):
            if isinstance(data.get("method"), str):
                method_label = (
                    _redact_detail(data["method"], max_length=16) or "unknown"
                )
            if isinstance(data.get("endpoint"), str):
                endpoint_label = (
                    _redact_detail(data["endpoint"].split("?", 1)[0], max_length=120)
                    or "unknown"
                )
        body = request(data["method"], data["endpoint"], data["token"], data["payload"])
        sys.stdout.buffer.write(body)
    except HTTPError as exc:
        sys.stdout.buffer.write(json.dumps({"http_status": int(exc.code)}).encode())
        raise SystemExit(2) from None
    except Exception as exc:
        # No traceback, headers, response or credentials on worker stderr.
        _LOGGER.error(
            "http_transport_failed method=%s endpoint=%s error_type=%s detail=%s",
            method_label,
            endpoint_label,
            type(exc).__name__,
            _redact_detail(str(exc)),
            extra={
                "event": "http_transport_failed",
                "phase": "publish",
                "error_type": type(exc).__name__,
            },
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
