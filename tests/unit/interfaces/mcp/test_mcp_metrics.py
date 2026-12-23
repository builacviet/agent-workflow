"""Unit tests for the MCP server /metrics endpoint."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from agent_workflow.interfaces.mcp.server import build_mcp_server


def test_mcp_metrics_endpoint_returns_prometheus_format_without_auth_or_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WFC_AUTH_MODE", "bearer")
    monkeypatch.setenv("WFC_MCP_BEARER_TOKEN", "super-secret-mcp-token")

    app = build_mcp_server().streamable_http_app()
    client = TestClient(app)

    response = client.get("/metrics")

    assert response.status_code == 200
    assert (
        response.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"
    )
    assert response.headers["cache-control"] == "no-store"
    assert "# HELP agent_workflow_service_up" in response.text
    assert "# TYPE agent_workflow_service_up gauge" in response.text
    assert 'agent_workflow_service_up{service="mcp"} 1\n' in response.text
    assert "super-secret-mcp-token" not in response.text
    assert "WFC_MCP_BEARER_TOKEN" not in response.text
