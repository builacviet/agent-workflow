"""Centralized secret redaction and single-line bounding for structured logs."""

from __future__ import annotations

import re

DEFAULT_MAX_LOG_LENGTH = 2000

_PEM_PATTERN = re.compile(
    r"-----BEGIN [^-]+-----.*?(?:-----END [^-]+-----|$)",
    re.IGNORECASE | re.DOTALL,
)
_DSN_CREDENTIAL_PATTERN = re.compile(
    r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:@]+):([^@\s]+)@"
)
_AUTH_SCHEME_PATTERN = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9\-._~+/]+=*")
_TOKEN_PREFIX_PATTERN = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|sk-[A-Za-z0-9_-]+|"
    r"xox[baprs]-[A-Za-z0-9-]+|AIza[0-9A-Za-z_-]+|ya29\.[A-Za-z0-9._-]+)\b"
)
_KV_SECRET_PATTERN = re.compile(
    r"(?i)(?P<kq>[\"']?)\b"
    r"(?P<key>password|passwd|secret|token|api[_-]?key|apikey|access[_-]?key|"
    r"private[_-]?key|client[_-]?secret|dsn|webhook[_-]?secret|signing[_-]?secret)"
    r"\b(?P=kq)\s*(?P<sep>[:=])\s*"
    r"(?P<val>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|"
    r"\"(?:\\.|[^\"\\\r\n])*|'(?:\\.|[^'\\\r\n])*|[^\s,;}\]]+)"
)
_CONTROL_CHARS_PATTERN = re.compile(r"[\x00-\x1f\x7f]+")


def redact_secrets(raw: str) -> str:
    """Redact PEM keys, DSN credentials, auth headers, tokens, and key=secret pairs."""
    if not isinstance(raw, str):
        return ""
    redacted = _PEM_PATTERN.sub("[REDACTED_PEM]", raw)
    redacted = _DSN_CREDENTIAL_PATTERN.sub(r"\1[REDACTED]@", redacted)
    redacted = _AUTH_SCHEME_PATTERN.sub(r"\1 [REDACTED]", redacted)
    redacted = _TOKEN_PREFIX_PATTERN.sub("[REDACTED_TOKEN]", redacted)
    redacted = _KV_SECRET_PATTERN.sub(r"\g<kq>\g<key>\g<kq>\g<sep>[REDACTED]", redacted)
    return redacted


def sanitize_log_text(
    raw: str,
    *,
    max_length: int = DEFAULT_MAX_LOG_LENGTH,
) -> str:
    """Redact secrets, collapse control characters to single-line, and bound length."""
    if not isinstance(raw, str) or max_length <= 0:
        return ""
    redacted = redact_secrets(raw)
    single_line = _CONTROL_CHARS_PATTERN.sub(" ", redacted).strip()
    if len(single_line) <= max_length:
        return single_line
    if max_length <= 3:
        return single_line[:max_length]
    return single_line[: max_length - 3].rstrip() + "..."
