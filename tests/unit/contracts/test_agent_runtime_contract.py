"""AC1: strict neutral wire validation and compatibility with runtime identities."""

import json
from dataclasses import FrozenInstanceError, asdict, replace

import pytest

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.application.runtime.dtos import RuntimeSpec
from agent_workflow.contracts.agent_runtime import (
    WORKER_RETRY_POLICIES,
    AgentSpec,
    ExecuteAgentRequest,
    ExecuteAgentResponse,
    WorkerErrorCode,
    worker_retry_delays,
)
from agent_workflow.workers.agent_runtime.interfaces.schemas import (
    MAX_REQUEST_CHARS,
    decode_request,
    encode_response,
)


def request():
    return ExecuteAgentRequest(
        1,
        "a" * 32,
        "b" * 40,
        AgentSpec("codex", "openai", "gpt-5.1", "high"),
        "dev",
        "Opaque prompt\nwith tabs\tand unicode: λ",
        2_000_000_000.0,
    )


def test_request_roundtrip_and_frozen_spec():
    value = request()
    assert decode_request(json.dumps(asdict(value))) == value
    assert RuntimeSpec(**asdict(value.spec)).model == value.spec.model
    with pytest.raises(FrozenInstanceError):
        value.role = "qc"
    with pytest.raises(FrozenInstanceError):
        value.spec.model = "other"


@pytest.mark.parametrize(
    "field,bad",
    [
        ("version", True),
        ("version", 1.0),
        ("version", 2),
        ("version", "1"),
        ("dispatch_id", "A" * 32),
        ("dispatch_id", "a" * 31),
        ("dispatch_id", None),
        ("input_sha", "b" * 39),
        ("input_sha", "B" * 40),
        ("input_sha", 123),
        ("role", "qc"),
        ("role", None),
        ("role", []),
        ("prompt", ""),
        ("prompt", " \t\n"),
        ("prompt", None),
        ("prompt", {}),
        ("prompt", "canary\x00"),
        ("prompt", "\ud800"),
        ("deadline", True),
        ("deadline", "100"),
        ("deadline", None),
        ("deadline", float("nan")),
        ("deadline", float("inf")),
        ("deadline", -1),
        ("deadline", 0),
        ("deadline", 10**1000),
        ("spec", {}),
        ("spec", None),
    ],
)
def test_invalid_request_fields_rejected_directly_and_on_wire(field, bad):
    with pytest.raises(ValueError):
        replace(request(), **{field: bad})
    data = asdict(request())
    data[field] = bad
    with pytest.raises(RuntimeContractError, match="^invalid agent request$"):
        decode_request(json.dumps(data))


@pytest.mark.parametrize(
    "field,bad",
    [
        ("runtime", "Codex"),
        ("runtime", "a" * 65),
        ("runtime", ""),
        ("provider", "open_ai"),
        ("provider", 1),
        ("model", " "),
        ("model", "model\n"),
        ("model", None),
        ("effort", True),
        ("effort", "HIGH"),
    ],
)
def test_spec_predicates_match_existing_runtime_identity(field, bad):
    data = asdict(request().spec)
    data[field] = bad
    with pytest.raises(ValueError):
        AgentSpec(**data)
    with pytest.raises(Exception):
        RuntimeSpec(**data)


def test_optional_effort_and_printable_model_preserved():
    assert AgentSpec("codex", "openai", "models/example.v1", None).effort is None


@pytest.mark.parametrize(
    "payload",
    [
        "[]",
        "null",
        "true",
        '"text"',
        "{",
        "{} {}",
        "[] trailing",
        '{"prompt":"CANARY","prompt":"duplicate"}',
        '{"spec":{"model":"CANARY","model":"duplicate"}}',
        "[" * 2000 + "]" * 2000,
    ],
)
def test_invalid_json_is_sanitized(payload):
    with pytest.raises(RuntimeContractError) as error:
        decode_request(payload)
    assert str(error.value) == "invalid agent request"


@pytest.mark.parametrize("nested", [False, True])
def test_unknown_missing_and_duplicate_fields(nested):
    data = asdict(request())
    target = data["spec"] if nested else data
    for key in list(target):
        original = target.pop(key)
        with pytest.raises(RuntimeContractError):
            decode_request(json.dumps(data))
        target[key] = original
    for key in ("secret", "config", "mount", "command", "image"):
        target[key] = "CANARY"
        with pytest.raises(RuntimeContractError):
            decode_request(json.dumps(data))
        del target[key]
    payload = json.dumps(data)
    key = "model" if nested else "role"
    payload = payload.replace(f'"{key}":', f'"{key}": "CANARY", "{key}":')
    with pytest.raises(RuntimeContractError):
        decode_request(payload)


def test_payload_bound():
    with pytest.raises(RuntimeContractError):
        decode_request(" " * (MAX_REQUEST_CHARS + 1))


def test_response_roundtrip_and_shape():
    req = request()
    response = ExecuteAgentResponse(
        1, req.dispatch_id, req.input_sha, req.spec, "1.0", 0
    )
    data = json.loads(encode_response(response))
    assert ExecuteAgentResponse.from_mapping(data) == response
    for key in list(data):
        if key in {"telemetry", "error_code", "retryable"}:
            continue
        bad = dict(data)
        del bad[key]
        with pytest.raises(ValueError):
            ExecuteAgentResponse.from_mapping(bad)
    with pytest.raises(ValueError):
        ExecuteAgentResponse.from_mapping({**data, "observed_model": "unknown"})
    for bad in (True, 0.0, "0", None):
        with pytest.raises(ValueError):
            replace(response, exit_code=bad)
    for bad in ("", " ", "CANARY\n", None):
        with pytest.raises(ValueError):
            replace(response, declared_runtime_version=bad)
    with pytest.raises(RuntimeContractError):
        encode_response(replace(response, exit_code=1))


def test_v2_response_embeds_structured_telemetry_and_v1_mapping_remains_valid():
    req = request()
    receipt = ExecuteAgentResponse(
        2,
        req.dispatch_id,
        req.input_sha,
        req.spec,
        "1.0",
        0,
        {"tokens": 42, "turns": 3, "tool_calls": 7},
    )
    encoded = json.loads(encode_response(receipt))
    assert encoded["version"] == 2
    assert encoded["telemetry"] == {"tokens": 42, "turns": 3, "tool_calls": 7}
    assert ExecuteAgentResponse.from_mapping(encoded) == receipt

    legacy = dict(encoded, version=1)
    legacy.pop("telemetry")
    assert ExecuteAgentResponse.from_mapping(legacy).version == 1

    for telemetry in ({"tokens": -1}, {"unknown": 1}, {"turns": True}, []):
        with pytest.raises(ValueError):
            replace(receipt, telemetry=telemetry)


@pytest.mark.parametrize(
    "code, retryable, count",
    [
        ("NETWORK_TRANSIENT", True, 3),
        ("UPSTREAM_UNAVAILABLE", True, 3),
        ("RATE_LIMIT", True, 2),
        ("TIMEOUT", True, 1),
        ("AUTH_ERROR", False, 0),
        ("MODEL_NOT_FOUND", False, 0),
        ("INVALID_REQUEST", False, 0),
        ("UNKNOWN", False, 0),
    ],
)
def test_worker_retry_policy_and_failure_metadata(code, retryable, count):
    enum_code = WorkerErrorCode(code)
    assert enum_code.value == code
    assert WORKER_RETRY_POLICIES[enum_code].retryable is retryable
    assert WORKER_RETRY_POLICIES[enum_code].max_retries == count
    assert worker_retry_delays(enum_code) == (5.0, 15.0, 30.0)[:count]
    req = request()
    receipt = ExecuteAgentResponse(
        2,
        req.dispatch_id,
        req.input_sha,
        req.spec,
        "1.0",
        1,
        error_code=enum_code,
        retryable=retryable,
    )
    parsed = ExecuteAgentResponse.from_mapping(json.loads(json.dumps(asdict(receipt))))
    assert parsed == receipt
    assert parsed.error_code is enum_code
    with pytest.raises(ValueError):
        replace(receipt, retryable=not retryable)
    with pytest.raises(ValueError):
        replace(receipt, exit_code=0)


@pytest.mark.parametrize("code", ["", "unknown", "BOGUS", True, 1, [], {}])
def test_worker_error_code_rejects_invalid_values(code):
    req = request()
    receipt = ExecuteAgentResponse(
        2, req.dispatch_id, req.input_sha, req.spec, "1.0", 1
    )
    with pytest.raises(ValueError):
        ExecuteAgentResponse.from_mapping({**asdict(receipt), "error_code": code})
    with pytest.raises(ValueError):
        replace(receipt, error_code=code)


@pytest.mark.parametrize("flag", [0, 1, "true", [], {}])
def test_worker_retryable_rejects_non_boolean(flag):
    req = request()
    with pytest.raises(ValueError):
        ExecuteAgentResponse(
            2, req.dispatch_id, req.input_sha, req.spec, "1.0", 1, retryable=flag
        )


def test_legacy_receipts_allow_independently_omitted_optional_fields():
    req = request()
    for exit_code in (0, 1):
        receipt = ExecuteAgentResponse(
            1, req.dispatch_id, req.input_sha, req.spec, "1.0", exit_code
        )
        data = asdict(receipt)
        for key in ("telemetry", "error_code", "retryable"):
            data.pop(key)
            assert ExecuteAgentResponse.from_mapping(data) == receipt
    assert set(WORKER_RETRY_POLICIES) == set(WorkerErrorCode)
    with pytest.raises(TypeError):
        WORKER_RETRY_POLICIES[WorkerErrorCode.UNKNOWN] = None
