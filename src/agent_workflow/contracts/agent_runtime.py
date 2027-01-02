"""Layer: Application
Responsibility: Define, validate and encode neutral Agent Runtime wire messages.
Dependencies: Python standard library only.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass, fields
from enum import StrEnum
from types import MappingProxyType
from typing import Self

WIRE_VERSION = 1
RECEIPT_VERSION = 2
ALLOWED_AGENT_ROLES = frozenset(("dev", "reviewer"))


class WorkerErrorCode(StrEnum):
    """Worker-only failure codes; independent of persisted workflow errors."""

    NETWORK_TRANSIENT = "NETWORK_TRANSIENT"
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
    RATE_LIMIT = "RATE_LIMIT"
    TIMEOUT = "TIMEOUT"
    AUTH_ERROR = "AUTH_ERROR"
    MODEL_NOT_FOUND = "MODEL_NOT_FOUND"
    INVALID_REQUEST = "INVALID_REQUEST"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class WorkerRetryPolicy:
    retryable: bool
    max_retries: int


WORKER_RETRY_POLICIES = MappingProxyType(
    {
        WorkerErrorCode.NETWORK_TRANSIENT: WorkerRetryPolicy(True, 3),
        WorkerErrorCode.UPSTREAM_UNAVAILABLE: WorkerRetryPolicy(True, 3),
        WorkerErrorCode.RATE_LIMIT: WorkerRetryPolicy(True, 2),
        WorkerErrorCode.TIMEOUT: WorkerRetryPolicy(True, 1),
        WorkerErrorCode.AUTH_ERROR: WorkerRetryPolicy(False, 0),
        WorkerErrorCode.MODEL_NOT_FOUND: WorkerRetryPolicy(False, 0),
        WorkerErrorCode.INVALID_REQUEST: WorkerRetryPolicy(False, 0),
        WorkerErrorCode.UNKNOWN: WorkerRetryPolicy(False, 0),
    }
)


def worker_retry_delays(error_code: WorkerErrorCode) -> tuple[float, ...]:
    """Canonical bounded backoff; callers also enforce their dispatch budget."""
    return (5.0, 15.0, 30.0)[: WORKER_RETRY_POLICIES[error_code].max_retries]


def _identifier(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[a-z][a-z0-9-]{0,63}", value))


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def _object(value: object, cls: type) -> dict:
    if type(value) is not dict or set(value) != {field.name for field in fields(cls)}:
        raise ValueError("invalid agent wire object")
    return value


@dataclass(frozen=True)
class AgentSpec:
    """Declared wire identity; carries no observed provider evidence."""

    runtime: str
    provider: str
    model: str
    effort: str | None

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if not (
            _identifier(self.runtime)
            and _identifier(self.provider)
            and _text(self.model)
            and (self.effort is None or _identifier(self.effort))
        ):
            raise ValueError("invalid agent spec")

    @classmethod
    def from_mapping(cls, value: object) -> Self:
        return cls(**_object(value, cls))


def _identity(
    version: object, dispatch_id: object, input_sha: object, spec: object
) -> None:
    if not (
        type(version) is int
        and version in (WIRE_VERSION, RECEIPT_VERSION)
        and isinstance(dispatch_id, str)
        and re.fullmatch(r"[a-f0-9]{32}", dispatch_id)
        and isinstance(input_sha, str)
        and re.fullmatch(r"[a-f0-9]{40}", input_sha)
        and type(spec) is AgentSpec
    ):
        raise ValueError("invalid agent wire identity")
    spec.validate()


@dataclass(frozen=True)
class ExecuteAgentRequest:
    version: int
    dispatch_id: str
    input_sha: str
    spec: AgentSpec
    role: str
    prompt: str
    deadline: float

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if type(self.version) is not int or self.version != WIRE_VERSION:
            raise ValueError("invalid agent request")
        _identity(self.version, self.dispatch_id, self.input_sha, self.spec)
        if not (
            isinstance(self.role, str)
            and self.role in ALLOWED_AGENT_ROLES
            and isinstance(self.prompt, str)
            and self.prompt.strip()
            and all(char.isprintable() or char in "\n\r\t" for char in self.prompt)
            and type(self.deadline) in (int, float)
            and self.deadline > 0
        ):
            raise ValueError("invalid agent request")
        try:
            finite = math.isfinite(self.deadline)
            self.prompt.encode("utf-8")
        except (OverflowError, UnicodeError):
            raise ValueError("invalid agent request") from None
        if not finite:
            raise ValueError("invalid agent deadline")

    @classmethod
    def from_mapping(cls, value: object) -> Self:
        data = _object(value, cls)
        return cls(**{**data, "spec": AgentSpec.from_mapping(data["spec"])})


@dataclass(frozen=True)
class ExecuteAgentResponse:
    version: int
    dispatch_id: str
    input_sha: str
    spec: AgentSpec
    declared_runtime_version: str
    exit_code: int
    telemetry: dict[str, int] | None = None
    error_code: WorkerErrorCode | None = None
    retryable: bool | None = None

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if type(self.version) is not int or self.version not in (
            WIRE_VERSION,
            RECEIPT_VERSION,
        ):
            raise ValueError("invalid agent response")
        _identity(self.version, self.dispatch_id, self.input_sha, self.spec)
        if not _text(self.declared_runtime_version) or type(self.exit_code) is not int:
            raise ValueError("invalid agent response")
        if self.error_code is not None and not isinstance(
            self.error_code, WorkerErrorCode
        ):
            raise ValueError("invalid worker error code")
        if self.retryable is not None and type(self.retryable) is not bool:
            raise ValueError("invalid worker retryable flag")
        if (
            self.error_code is not None
            and self.retryable is not None
            and self.retryable != WORKER_RETRY_POLICIES[self.error_code].retryable
        ):
            raise ValueError("inconsistent worker error metadata")
        if self.exit_code == 0 and (
            self.error_code is not None or self.retryable is not None
        ):
            raise ValueError("successful response cannot carry error metadata")
        if self.telemetry is not None and (
            type(self.telemetry) is not dict
            or set(self.telemetry) - {"tokens", "turns", "tool_calls"}
            or any(
                type(value) is not int or value < 0 for value in self.telemetry.values()
            )
        ):
            raise ValueError("invalid agent response")

    @classmethod
    def from_mapping(cls, value: object) -> Self:
        if type(value) is not dict:
            raise ValueError("invalid agent wire object")
        expected = {field.name for field in fields(cls)}
        optional = {"telemetry", "error_code", "retryable"}
        if not expected - optional <= set(value) <= expected:
            raise ValueError("invalid agent wire object")
        data = dict(value)
        if data.get("error_code") is not None:
            if not isinstance(data["error_code"], str):
                raise ValueError("invalid worker error code")
            data["error_code"] = WorkerErrorCode(data["error_code"])
        return cls(**{**data, "spec": AgentSpec.from_mapping(data["spec"])})


# Character bounds apply to the serialized JSON, including its envelope. This
# preserves G3A's 1 Mi-character workload limit; Unicode is emitted literally.
MAX_REQUEST_CHARS = 1_048_576
MAX_RESPONSE_CHARS = 1_048_576


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate wire key")
        result[key] = value
    return result


def _decode(payload: str, limit: int) -> object:
    if not isinstance(payload, str) or len(payload) > limit:
        raise ValueError("invalid payload size")
    return json.loads(payload, object_pairs_hook=_unique_object)


def decode_request(payload: str) -> ExecuteAgentRequest:
    return ExecuteAgentRequest.from_mapping(_decode(payload, MAX_REQUEST_CHARS))


def decode_response(payload: str) -> ExecuteAgentResponse:
    response = ExecuteAgentResponse.from_mapping(_decode(payload, MAX_RESPONSE_CHARS))
    if response.exit_code != 0:
        raise ValueError("unsuccessful response")
    return response


def _encode(value: ExecuteAgentRequest | ExecuteAgentResponse, limit: int) -> str:
    value.validate()
    payload = json.dumps(asdict(value), allow_nan=False, ensure_ascii=False)
    if len(payload) > limit:
        raise ValueError("invalid payload size")
    return payload


def encode_request(request: ExecuteAgentRequest) -> str:
    if type(request) is not ExecuteAgentRequest:
        raise ValueError("invalid request type")
    return _encode(request, MAX_REQUEST_CHARS)


def encode_response(response: ExecuteAgentResponse) -> str:
    if type(response) is not ExecuteAgentResponse or response.exit_code != 0:
        raise ValueError("invalid response")
    return _encode(response, MAX_RESPONSE_CHARS)
