"""Layer: Interfaces/CLI
Responsibility: Translate neutral wire validation failures into canonical errors.
Dependencies: Shared wire codecs and canonical errors.
"""

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.contracts import agent_runtime as wire

MAX_REQUEST_CHARS = wire.MAX_REQUEST_CHARS


def decode_request(payload: str) -> wire.ExecuteAgentRequest:
    try:
        return wire.decode_request(payload)
    except (ValueError, TypeError, RecursionError):
        raise RuntimeContractError("invalid agent request") from None


def encode_response(response: wire.ExecuteAgentResponse) -> str:
    try:
        return wire.encode_response(response)
    except (ValueError, TypeError):
        raise RuntimeContractError("invalid agent response") from None
