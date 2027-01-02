"""Layer: Infrastructure
Responsibility: Validate and encode canonical JSON-in-Text persistence values.
Dependencies: Standard JSON library and Pydantic adapter-internal schemas.
"""

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

from agent_workflow.application.review.use_cases.write_contracts import (
    FindingSeverity,
    Resolution,
)


class _Finding(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    finding_id: str = Field(min_length=1)
    severity: FindingSeverity
    acceptance_criterion: str = Field(min_length=1)
    file_path: str = Field(min_length=1)
    line: int | None = Field(ge=1)
    description: str = Field(min_length=1)
    suggested_correction: str = Field(min_length=1)
    required_verification: str = Field(min_length=1)


class _Submission(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    task_id: str
    claim_token: str
    reviewed_head_sha: str
    review_round: int = Field(ge=1, le=2)
    verdict: Literal["APPROVED", "CHANGES_REQUESTED", "ESCALATED"]
    summary: str = Field(min_length=1)
    findings: list[_Finding]
    prior_resolutions: dict[str, Resolution]
    requested_effort: str
    actual_effort: str | None
    verification_evidence: str | None


_METADATA = TypeAdapter(dict[str, JsonValue])
_RESOLUTIONS = TypeAdapter(dict[str, Resolution])
_STRINGS = TypeAdapter(list[str])
_SUBMISSION = TypeAdapter(_Submission)


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise ValueError("non-finite JSON number")


def _validate(value: object, schema: TypeAdapter) -> object:
    validated = schema.validate_python(value, strict=True)
    return schema.dump_python(validated, mode="json")


def _encode(value: object, schema: TypeAdapter) -> str:
    return json.dumps(
        _validate(value, schema), sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _decode(text: str, schema: TypeAdapter) -> dict[str, JsonValue] | list[str]:
    if not isinstance(text, str):
        raise ValueError("persisted JSON must be text")
    value = json.loads(
        text, object_pairs_hook=_object, parse_constant=_invalid_constant
    )
    # Re-encoding also rejects overflowed/non-finite floating point values.
    validated = _validate(value, schema)
    json.dumps(validated, allow_nan=False)
    return validated


def encode_task_event_metadata(value: dict[str, JsonValue]) -> str:
    return _encode(value, _METADATA)


def decode_task_event_metadata(text: str) -> dict[str, JsonValue]:
    return _decode(text, _METADATA)


def encode_prior_resolutions(value: dict[str, str]) -> str:
    return _encode(value, _RESOLUTIONS)


def decode_prior_resolutions(text: str) -> dict[str, str]:
    return _decode(text, _RESOLUTIONS)


def encode_submitted_payload(value: dict[str, JsonValue]) -> str:
    return _encode(value, _SUBMISSION)


def decode_submitted_payload(text: str) -> dict[str, JsonValue]:
    return _decode(text, _SUBMISSION)


def encode_allowed_models(value: list[str]) -> str:
    return _encode(value, _STRINGS)


def decode_allowed_models(text: str) -> list[str]:
    return _decode(text, _STRINGS)


def encode_supported_efforts(value: list[str]) -> str:
    return _encode(value, _STRINGS)


def decode_supported_efforts(text: str) -> list[str]:
    return _decode(text, _STRINGS)


def encode_verification_evidence(value: str) -> str:
    """Preserve the existing opaque text contract, including 'unverified'."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("invalid review verification evidence")
    return value


def decode_verification_evidence(text: str) -> str:
    return encode_verification_evidence(text)


def encode_inference_telemetry(value: str) -> str:
    """Preserve the runtime's only supported, explicitly unverified sentinel."""
    if not isinstance(value, str) or value != "UNVERIFIED":
        raise ValueError("invalid inference telemetry")
    return value


def decode_inference_telemetry(text: str) -> str:
    return encode_inference_telemetry(text)
