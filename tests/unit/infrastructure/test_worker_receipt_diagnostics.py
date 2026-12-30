"""Unit tests for empty/invalid worker receipt diagnostics."""

from __future__ import annotations

from dataclasses import replace

import pytest

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.application.runtime.dtos import RuntimeRequest, RuntimeSpec
from agent_workflow.contracts.agent_runtime import (
    MAX_RESPONSE_CHARS,
    AgentSpec,
    ExecuteAgentResponse,
    encode_response,
)
from agent_workflow.infrastructure.runtime.failure_diagnostics import (
    sanitize_stderr_tail,
)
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


def test_validate_worker_receipt_accepts_v2_after_stdout_noise():
    receipt = ExecuteAgentResponse(
        2,
        "0" * 32,
        "a" * 40,
        AgentSpec("codex", "openai", "gpt-6-luna", "high"),
        "0.161.0",
        0,
        {"tokens": 12, "turns": 2, "tool_calls": 4},
    )
    raw = b"tool output with {not json}\n\n" + encode_response(receipt).encode() + b"\n"
    result = validate_worker_receipt(_request(), raw, "0.161.0", "Codex")
    assert result.declared_runtime_version == "0.161.0"


def test_validate_worker_receipt_accepts_legacy_v1_json_line():
    raw = (
        b'{"version":1,"dispatch_id":"'
        + b"0" * 32
        + b'","input_sha":"'
        + b"a" * 40
        + b'","spec":{"runtime":"codex","provider":"openai",'
        + b'"model":"gpt-6-luna","effort":"high"},'
        + b'"declared_runtime_version":"0.161.0","exit_code":0}\n'
    )
    result = validate_worker_receipt(_request(), raw, "0.161.0", "Codex")
    assert result.declared_runtime_version == "0.161.0"


@pytest.mark.parametrize(
    "field,value",
    [
        ("dispatch_id", "1" * 32),
        ("input_sha", "b" * 40),
        ("spec", AgentSpec("codex", "openai", "different-model", "high")),
    ],
)
def test_validate_worker_receipt_rejects_v2_provenance_mismatch(field, value):
    receipt = ExecuteAgentResponse(
        2,
        "0" * 32,
        "a" * 40,
        AgentSpec("codex", "openai", "gpt-6-luna", "high"),
        "0.161.0",
        0,
        {"tokens": 12},
    )
    raw = encode_response(replace(receipt, **{field: value})).encode()
    with pytest.raises(RuntimeContractError, match="receipt differs from admission"):
        validate_worker_receipt(_request(), raw, "0.161.0", "Codex")


def test_validate_worker_receipt_telemetry_only_attaches_excerpt() -> None:
    raw = b'WFC_TELEMETRY:{"tokens": 12}\n'
    with pytest.raises(RuntimeContractError) as exc_info:
        validate_worker_receipt(_request(), raw, "0.161.0", "Codex")
    message = str(exc_info.value)
    assert f"raw_bytes={len(raw)} stripped_chars=0" in message
    assert "WFC_TELEMETRY" in getattr(exc_info.value, "container_output_excerpt", "")


def test_validate_worker_receipt_redacts_secrets_and_bounds_excerpt() -> None:
    padding = "x" * 700
    raw = (
        f"{padding} Authorization: Bearer supersecretvalue123456 "
        "sk-proj-abc123def456ghi789 "
        "postgresql://admin:mysecretpass@db.internal:5432/prod"
    ).encode("utf-8")
    with pytest.raises(RuntimeContractError) as exc_info:
        validate_worker_receipt(_request(), raw, "0.161.0", "Codex")
    excerpt = getattr(exc_info.value, "container_output_excerpt", "")
    assert len(excerpt) <= 500
    assert "supersecretvalue123456" not in excerpt
    assert "sk-proj-abc123def456ghi789" not in excerpt
    assert "mysecretpass" not in excerpt


def test_validate_worker_receipt_exceeds_max_bytes_reports_stripped_minus_one() -> None:
    oversized = b"a" * (MAX_RESPONSE_CHARS * 4 + 1)
    with pytest.raises(RuntimeContractError) as exc_info:
        validate_worker_receipt(_request(), oversized, "0.161.0", "Codex")
    message = str(exc_info.value)
    assert f"raw_bytes={len(oversized)} stripped_chars=-1" in message
    assert len(getattr(exc_info.value, "container_output_excerpt", "")) <= 500


def test_empty_code_receipt_state_redaction_helper() -> None:
    raw_state = (
        b'{"Status":"exited","ExitCode":0,"OOMKilled":true,'
        b'"Error":"Bearer leakedtoken987654"}'
    )
    sanitized = sanitize_stderr_tail(raw_state, max_length=500)
    assert "OOMKilled" in sanitized
    assert "leakedtoken987654" not in sanitized
