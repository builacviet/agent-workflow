"""Focused tests for MCP telemetry privacy and Prometheus exposition."""

from __future__ import annotations

import json
import logging

from agent_workflow.interfaces.mcp.telemetry import TELEMETRY, instrument_tool


def test_telemetry_records_sizes_without_logging_payload(caplog) -> None:
    def tool(payload: str) -> dict[str, str]:
        return {"result": payload}

    wrapped = instrument_tool("sample_tool", tool)
    with caplog.at_level(logging.INFO, logger="agent_workflow.mcp.telemetry"):
        result = wrapped("private-token-value")

    assert result == {"result": "private-token-value"}
    record = json.loads(caplog.records[-1].message)
    assert record["tool_name"] == "sample_tool"
    assert record["status"] == "ok"
    assert record["response_bytes"] > 0
    assert "private-token-value" not in caplog.text
    metrics = TELEMETRY.render()
    assert 'mcp_tool_calls_total{tool="sample_tool",status="ok"}' in metrics
    assert 'mcp_tool_response_bytes_count{tool="sample_tool"}' in metrics
    assert 'mcp_tool_duration_seconds_count{tool="sample_tool"}' in metrics
