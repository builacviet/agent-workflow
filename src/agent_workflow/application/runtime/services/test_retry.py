"""Layer: Application
Responsibility: Classify local test failures, sanitize failure summaries, fingerprint errors, and build Coder retry prompts.
Dependencies: Application exceptions and observability secret redaction.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from hashlib import sha256

from agent_workflow.application.exceptions import RuntimeExecutionError
from agent_workflow.application.runtime.isolated_test import (
    _is_noisy_frame,
    _is_warning_line,
    is_valid_test_node_id,
    is_valid_test_target_relpath,
)
from agent_workflow.observability.redaction import redact_secrets

MAX_LOCAL_TEST_RETRIES = 4
DEFAULT_MAX_FAILURE_SUMMARY_CHARS = 16000

_CONTROL_CHARS_KEEP_NEWLINES_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")
_ORPHAN_PEM_END_RE = re.compile(r"(?is)^.*?-----END [^-]*PRIVATE KEY-----")
_ANY_DSN_RE = re.compile(
    r"(?i)\b(?:postgres(?:ql)?(?:\+[a-z0-9_]+)?|redis|mysql(?:\+[a-z0-9_]+)?|amqp|mongodb(?:\+srv)?)://[^\s\"'<>]+"
)
_PREFIXED_KV_SECRET_RE = re.compile(
    r"(?i)(?P<key>\b[A-Za-z0-9_-]*(?:api[_-]?key|apikey|access[_-]?key|private[_-]?key|"
    r"client[_-]?secret|webhook[_-]?secret|signing[_-]?secret|token|secret|password|passwd|dsn|database_url|pem))"
    r"\s*(?P<sep>[:=])\s*"
    r"(?!\[REDACTED\])"
    r"(?:\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'|[^\s,;}\]]+)"
)
_PYTEST_DURATION_RE = re.compile(r"\bin\s+\d+(?:\.\d+)?s\b")
_HEX_ADDR_RE = re.compile(r"\b0x[0-9a-fA-F]+\b")
_FAILED_NODE_RE = re.compile(
    r"(?m)(?:^|\s)(?:FAILED|ERROR)\s+(?P<path>tests/[^\s:]+\.py)(?:::|\s|$)"
)
_TRACEBACK_TEST_RE = re.compile(r"(?m)(?:^|\s)(?P<path>tests/[^\s:]+\.py):\d+:")


def is_retryable_test_failure(exc: BaseException) -> bool:
    """Return True only for non-zero local test runner exits, never infra/timeout errors."""
    if not isinstance(exc, RuntimeExecutionError):
        return False
    if bool(getattr(exc, "container_timed_out", False)):
        return False
    returncode = getattr(exc, "container_returncode", None)
    if type(returncode) is not int or returncode == 0 or returncode == 124:
        return False
    message = str(exc).lower()
    if "output exceeded limit" in message or "runtime deadline" in message:
        return False
    return True


_SHORT_SUMMARY_HEADER_RE = re.compile(r"(?im)^=+\s*short test summary info\s*=+\s*$")
_PYTEST_SECTION_BANNER_RE = re.compile(r"^=+.+=+\s*$")
_FAILED_SUMMARY_LINE_RE = re.compile(r"^(?:FAILED|ERROR)\s+\S+")
_FAILED_NODE_ID_RE = re.compile(r"^(?:FAILED|ERROR)\s+(?P<node>\S+)")


def _strip_pytest_noise(text: str) -> str:
    """Strip pytest warnings summaries and noisy /_pytest/ or /pluggy/ frames.

    Reuses ``isolated_test`` filtering helpers while preserving ``AssertionError``
    diffs, failing ``file:line`` locations, and ``short test summary info``.
    """
    filtered: list[str] = []
    in_warnings_section = False
    skip_next_code_line = False

    for line in text.splitlines():
        stripped = line.strip()
        if "warnings summary" in stripped.lower() and stripped.startswith("="):
            in_warnings_section = True
            skip_next_code_line = False
            continue
        if in_warnings_section:
            if stripped.startswith("=") and stripped.endswith("="):
                in_warnings_section = False
            else:
                continue
        if _FAILED_SUMMARY_LINE_RE.match(stripped):
            skip_next_code_line = False
            filtered.append(line)
            continue
        if _is_warning_line(line):
            skip_next_code_line = False
            continue
        if _is_noisy_frame(line):
            skip_next_code_line = True
            continue
        if skip_next_code_line:
            skip_next_code_line = False
            if (
                line[:1] in (" ", "\t")
                and stripped
                and not stripped.startswith(("E ", "E\t", "=", "_"))
                and stripped != "E"
            ):
                continue
        filtered.append(line)

    return "\n".join(filtered).strip()


def _extract_short_summary_block(text: str) -> str:
    """Return the full pytest short test summary info block if present."""
    match = _SHORT_SUMMARY_HEADER_RE.search(text)
    if not match:
        summary_lines = [
            line
            for line in text.splitlines()
            if _FAILED_SUMMARY_LINE_RE.match(line.strip())
        ]
        return "\n".join(summary_lines).strip()

    lines = text[match.start() :].splitlines()
    block: list[str] = [lines[0]]
    for line in lines[1:]:
        stripped = line.strip()
        if _PYTEST_SECTION_BANNER_RE.match(stripped):
            block.append(line)
            break
        block.append(line)
    return "\n".join(block).strip()


def sanitize_test_failure_summary(
    exc: BaseException,
    *,
    returncode: int,
    max_chars: int = DEFAULT_MAX_FAILURE_SUMMARY_CHARS,
) -> str:
    """Extract, redact secrets/env/DSN from, and bound a local test failure summary.

    Always preserves the full pytest ``short test summary info`` block (all failing
    test names) when truncating, after secret redaction has been applied.
    """
    raw = getattr(exc, "container_output_excerpt", None)
    if not isinstance(raw, str) or not raw.strip():
        raw = getattr(exc, "container_stderr_tail", None)
    if not isinstance(raw, str) or not raw.strip():
        raw = str(exc)

    cleaned = _CONTROL_CHARS_KEEP_NEWLINES_RE.sub("", raw)
    redacted = redact_secrets(cleaned)
    redacted = _ANY_DSN_RE.sub("[REDACTED_DSN]", redacted)
    redacted = _PREFIXED_KV_SECRET_RE.sub(r"\g<key>\g<sep>[REDACTED]", redacted)
    redacted = _ORPHAN_PEM_END_RE.sub("[REDACTED_PEM]", redacted).strip()
    if not redacted:
        return f"Test runner exited with returncode {returncode}."
    stripped_noise = _strip_pytest_noise(redacted)
    if stripped_noise:
        redacted = stripped_noise

    if max_chars <= 0 or len(redacted) <= max_chars:
        return redacted

    marker = "...[truncated]\n"
    summary_block = _extract_short_summary_block(redacted)
    if summary_block:
        if len(summary_block) >= max_chars:
            return summary_block
        summary_idx = redacted.rfind(summary_block)
        prefix = redacted[:summary_idx].rstrip() if summary_idx != -1 else ""
        separator = "\n" if prefix else ""
        budget = max_chars - len(summary_block) - len(separator) - len(marker)
        if prefix and budget > 0:
            return f"{marker}{prefix[-budget:]}{separator}{summary_block}"
        if len(marker) + len(summary_block) <= max_chars:
            return f"{marker}{summary_block}"
        return summary_block

    if max_chars <= len(marker):
        return redacted[-max_chars:]
    return marker + redacted[-(max_chars - len(marker)) :]


def test_failure_fingerprint(returncode: int, summary: str) -> str:
    """Compute a normalized fingerprint to detect identical consecutive test failures."""
    normalized = _PYTEST_DURATION_RE.sub("in <DURATION>", summary)
    normalized = _HEX_ADDR_RE.sub("0x<ADDR>", normalized)
    normalized = " ".join(normalized.split())
    payload = f"{returncode}:{normalized}".encode("utf-8", errors="replace")
    return sha256(payload).hexdigest()


def extract_failed_test_paths(
    exc: BaseException,
    *,
    summary: str | None = None,
) -> tuple[str, ...]:
    """Extract valid failing test file paths from pytest failure output."""
    candidates: list[str] = []
    for attr in ("container_output_excerpt", "container_stderr_tail"):
        val = getattr(exc, attr, None)
        if isinstance(val, str) and val:
            candidates.append(val)
    if isinstance(summary, str) and summary:
        candidates.append(summary)
    exc_text = str(exc)
    if exc_text:
        candidates.append(exc_text)

    found: set[str] = set()
    for text in candidates:
        cleaned = _CONTROL_CHARS_KEEP_NEWLINES_RE.sub("", text)
        for pattern in (_FAILED_NODE_RE, _TRACEBACK_TEST_RE):
            for match in pattern.finditer(cleaned):
                rel_path = match.group("path").strip()
                if is_valid_test_target_relpath(rel_path):
                    found.add(rel_path)
    return tuple(sorted(found))


def extract_failed_test_nodes(summary: str) -> tuple[str, ...]:
    """Extract sorted unique failing pytest node IDs from a failure summary."""
    if not isinstance(summary, str) or not summary:
        return ()
    nodes: set[str] = set()
    for line in summary.splitlines():
        match = _FAILED_NODE_ID_RE.match(line.strip())
        if match:
            nodes.add(match.group("node"))
    return tuple(sorted(nodes))


def extract_failed_test_node_ids(
    exc: BaseException | None = None,
    *,
    summary: str | None = None,
) -> tuple[str, ...]:
    """Extract validated failing pytest node IDs, falling back to failing file paths.

    Parses ``FAILED`` / ``ERROR`` summary lines via :func:`extract_failed_test_nodes`,
    filters strictly through :func:`is_valid_test_node_id`, and falls back safely to
    failing file paths when no valid node IDs can be parsed.
    """
    candidates: list[str] = []
    if isinstance(summary, str) and summary:
        candidates.append(summary)
    if exc is not None:
        for attr in ("container_output_excerpt", "container_stderr_tail"):
            val = getattr(exc, attr, None)
            if isinstance(val, str) and val:
                candidates.append(val)
        exc_text = str(exc)
        if exc_text:
            candidates.append(exc_text)

    validated_nodes: set[str] = set()
    for text in candidates:
        cleaned = _CONTROL_CHARS_KEEP_NEWLINES_RE.sub("", text)
        for node in extract_failed_test_nodes(cleaned):
            if is_valid_test_node_id(node):
                validated_nodes.add(node)
    if validated_nodes:
        return tuple(sorted(validated_nodes))

    if exc is not None:
        return extract_failed_test_paths(exc, summary=summary)
    if isinstance(summary, str) and summary:
        cleaned = _CONTROL_CHARS_KEEP_NEWLINES_RE.sub("", summary)
        found_paths: set[str] = set()
        for pattern in (_FAILED_NODE_RE, _TRACEBACK_TEST_RE):
            for match in pattern.finditer(cleaned):
                rel_path = match.group("path").strip()
                if is_valid_test_target_relpath(rel_path):
                    found_paths.add(rel_path)
        return tuple(sorted(found_paths))
    return ()


def is_repeated_failing_node_set(
    previous_nodes: AbstractSet[str],
    current_nodes: AbstractSet[str],
) -> bool:
    """Return True when the exact same non-empty failing node set repeats."""
    return bool(previous_nodes) and previous_nodes == current_nodes


def build_test_retry_prompt(
    *,
    base_prompt: str,
    retry_round: int,
    max_retries: int,
    returncode: int,
    test_targets: Sequence[str],
    write_paths: Sequence[str],
    failure_summary: str,
    previous_edited_files: Sequence[str] = (),
    repeated_failing_tests: Sequence[str] = (),
) -> str:
    """Build a compact Coder retry prompt with sanitized failure details and prior-attempt context."""
    targets_text = ", ".join(test_targets) if test_targets else "<none>"
    write_paths_text = (
        ", ".join(str(p) for p in write_paths) if write_paths else "<none>"
    )
    max_items = 20
    edited_list = [str(p) for p in previous_edited_files]
    edited_text = ", ".join(edited_list[:max_items]) if edited_list else "<none>"
    if len(edited_list) > max_items:
        edited_text += f" (+{len(edited_list) - max_items} more)"
    repeated_list = [str(t) for t in repeated_failing_tests]
    repeated_text = ", ".join(repeated_list[:max_items]) if repeated_list else "<none>"
    if len(repeated_list) > max_items:
        repeated_text += f" (+{len(repeated_list) - max_items} more)"
    return (
        f"{base_prompt}\n\n"
        f"[LOCAL TEST FAILURE - RETRY ROUND {retry_round}/{max_retries}]\n"
        f"The local pre-publish test run failed with exit code {returncode}.\n"
        f"Test targets: {targets_text}\n"
        f"Allowed write paths: {write_paths_text}\n\n"
        "Previous attempt summary:\n"
        f"- Edited files: {edited_text}\n"
        f"- Repeated failing tests: {repeated_text}\n\n"
        "Instructions:\n"
        "- Fix minimally only the failing tests / root cause within allowed_write_paths.\n"
        "- Do not repeat an edit that produced the same failure above.\n"
        "- Do not modify unrelated files, weaken assertions, or skip tests.\n"
        "- Keep all existing contracts and architecture boundaries intact.\n\n"
        "Sanitized failure summary:\n"
        f"{failure_summary}"
    )
