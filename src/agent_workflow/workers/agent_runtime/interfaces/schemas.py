"""Layer: Interfaces/CLI
Responsibility: Translate JSON wire requests and responses at the worker boundary.
Dependencies: Neutral wire DTOs and canonical errors.
"""

import json
from dataclasses import asdict

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.contracts.agent_runtime import (
    ExecuteAgentRequest,
    ExecuteAgentResponse,
)

MAX_REQUEST_CHARS = 1_048_576


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate wire key")
        result[key] = value
    return result


def decode_request(payload: str) -> ExecuteAgentRequest:
    try:
        if not isinstance(payload, str) or len(payload) > MAX_REQUEST_CHARS:
            raise ValueError("invalid payload size")
        return ExecuteAgentRequest.from_mapping(
            json.loads(payload, object_pairs_hook=_unique_object)
        )
    except (ValueError, TypeError, RecursionError):
        raise RuntimeContractError("invalid agent request") from None


def encode_response(response: ExecuteAgentResponse) -> str:
    try:
        if type(response) is not ExecuteAgentResponse:
            raise ValueError("invalid response type")
        response.validate()
        if response.exit_code != 0:
            raise ValueError("unsuccessful response")
        return json.dumps(asdict(response), allow_nan=False)
    except (ValueError, TypeError):
        raise RuntimeContractError("invalid agent response") from None
