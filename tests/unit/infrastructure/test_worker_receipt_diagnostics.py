"""Unit tests for empty/invalid worker receipt diagnostics."""

from __future__ import annotations

import pytest

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.application.runtime.dtos import RuntimeRequest, RuntimeSpec
from agent_workflow.infrastructure.runtime.plugin_helpers import validate_worker_receipt


def _request() -> RuntimeRequest:
    return RuntimeRequest(
        spec=RuntimeSpec("codex", "openai", "gpt-6-luna", "high"),
        role="dev",
        phase="code",
        dispatch_id="0" * 32,
        input_sha="a" * 40,
    )


def test_validate_worker_receipt_empty_bytes_includes_byte_counts() -> None:
    with pytest.raises(RuntimeContractError) as exc_info:
        validate_worker_receipt(_request(), b"", "0.161.0", "Codex")
    message = str(exc_info.value)
    assert "invalid Codex receipt" in message
    assert "raw_bytes=0 stripped_chars=0" in message


def test_validate_worker_receipt_telemetry_only_attaches_excerpt() -> None:
    raw = b'WFC_TELEMETRY:{"tokens": 12}\n'
    with pytest.raises(RuntimeContractError) as exc_info:
        validate_worker_receipt(_request(), raw, "0.161.0", "Codex")
    message = str(exc_info.value)
    assert f"raw_bytes={len(raw)} stripped_chars=0" in message
    assert "WFC_TELEMETRY" in getattr(exc_info.value, "container_output_excerpt", "")
