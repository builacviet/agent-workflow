"""Layer: Interfaces/MCP
Responsibility: Configure the MCP transport and register tools with their providers.
Dependencies: MCP SDK, Composition dependency providers and MCP tool adapters.
"""

import json
import os
import re
from datetime import datetime, timezone

from mcp.server.auth.routes import create_protected_resource_routes
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response

from agent_workflow.composition.mcp_deps import (
    review_queue_provider,
    review_reads_provider,
    review_writes_provider,
    task_backlog_reads_provider,
    task_backlog_writes_provider,
    task_operations_provider,
    task_reopen_provider,
    task_resume_provider,
    task_snapshot_provider,
    techlead_github_provider,
    techlead_notion_provider,
)
from agent_workflow.interfaces.mcp.security import TECHLEAD_SCOPE
from agent_workflow.interfaces.mcp.telemetry import TELEMETRY
from agent_workflow.interfaces.mcp.tools import register_tools
from agent_workflow.observability.log_context import log_context
from agent_workflow.observability.structured_logging import service_log_scope


def server_bind_host() -> str:
    """Keep local source execution loopback-only unless explicitly containerized."""
    host = os.environ.get("WFC_MCP_HOST", "127.0.0.1")
    if host not in {"127.0.0.1", "0.0.0.0"}:
        raise ValueError("WFC_MCP_HOST must be 127.0.0.1 or 0.0.0.0")
    return host


def server_allowed_hosts() -> list[str]:
    """Explicit Host allowlist; never disable DNS-rebinding protection."""
    hosts = ["127.0.0.1:*", "localhost:*"]
    if server_bind_host() == "0.0.0.0":
        # Internal Docker Compose service target for the ngrok agent.
        hosts.append("mcp:*")
    public_host = os.environ.get("WFC_PUBLIC_HOST", "").strip().lower()
    if public_host:
        labels = public_host.split(".")
        if (
            len(public_host) > 253
            or len(labels) < 2
            or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in labels
            )
        ):
            raise ValueError(
                "WFC_PUBLIC_HOST must be a plain DNS hostname without scheme or port"
            )
        hosts.extend([public_host, public_host + ":*"])
    return hosts


class _Auth0FastMCP(FastMCP):
    def streamable_http_app(self) -> Starlette:
        app = super().streamable_http_app()
        auth = self.settings.auth
        assert auth is not None and auth.resource_server_url is not None
        scopes = list(dict.fromkeys([*(auth.required_scopes or []), TECHLEAD_SCOPE]))
        (metadata_route,) = create_protected_resource_routes(
            resource_url=auth.resource_server_url,
            authorization_servers=[auth.issuer_url],
            scopes_supported=scopes,
        )

        # FastMCP 1.30 generates this route from required_scopes and puts it
        # ahead of custom routes. Replace only discovery and keep SDK auth.
        (original,) = (
            route for route in app.routes if route.path == metadata_route.path
        )
        app.routes[app.routes.index(original)] = metadata_route
        return app


_PROMETHEUS_CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


def create_mcp_server():
    """Legacy bearer by default; Auth0 OAuth is opt-in and fail-closed."""
    mode = os.environ.get("WFC_AUTH_MODE", "bearer").strip()
    if mode not in {"bearer", "auth0"}:
        raise ValueError("WFC_AUTH_MODE must be bearer or auth0")
    kwargs = {}
    if mode == "auth0":
        from mcp.server.auth.settings import AuthSettings
        from pydantic import AnyHttpUrl

        from agent_workflow.interfaces.mcp.auth0_oauth import (
            Auth0TokenVerifier,
            load_auth0_config,
        )

        config = load_auth0_config(
            os.environ.get("WFC_PUBLIC_HOST", "").strip().lower()
        )
        kwargs["token_verifier"] = Auth0TokenVerifier(config)
        kwargs["auth"] = AuthSettings(
            issuer_url=AnyHttpUrl(config.issuer),
            resource_server_url=AnyHttpUrl(config.resource),
            required_scopes=[config.scope],
            validate_token_resource=True,
        )
    server_type = _Auth0FastMCP if mode == "auth0" else FastMCP
    server = server_type(
        "Workflow MCP Lab",
        host=server_bind_host(),
        port=8000,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=server_allowed_hosts(),
        ),
        **kwargs,
    )

    @server.custom_route("/metrics", methods=["GET"], include_in_schema=False)
    async def metrics(_request: Request) -> Response:
        return Response(
            content=TELEMETRY.render(),
            media_type=_PROMETHEUS_CONTENT_TYPE,
            headers={"Cache-Control": "no-store"},
        )

    return server


def ping() -> str:
    """Check whether ChatGPT can call this MCP server."""
    return "pong"


def get_server_info() -> dict:
    """Return basic, non-sensitive information about this server."""
    return {
        "name": "Workflow MCP Lab",
        "version": "0.2.0",
        "status": "running",
        "mode": (
            "oauth-auth0-resource-server"
            if os.environ.get("WFC_AUTH_MODE") == "auth0"
            else "workflow-writes-denied-unless-authenticated"
        ),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def build_mcp_server() -> FastMCP:
    """Create the transport and register tools with scoped providers."""
    mcp = create_mcp_server()
    mcp.tool()(ping)
    mcp.tool()(get_server_info)
    register_tools(
        mcp,
        task_operations_provider,
        review_queue_provider,
        review_reads_provider,
        review_writes_provider,
        techlead_github_provider,
        techlead_notion_provider,
        task_backlog_writes_provider,
        task_backlog_reads_provider,
        task_reopen_provider,
        task_resume_provider,
        task_snapshot_provider=task_snapshot_provider,
        enable_legacy_notion_tools=os.environ.get("WFC_ENABLE_LEGACY_MCP_TOOLS", "")
        .strip()
        .lower()
        in {"1", "true", "yes"},
        enable_legacy_manual_tools=os.environ.get("WFC_ENABLE_LEGACY_MCP_TOOLS", "")
        .strip()
        .lower()
        in {"1", "true", "yes"},
    )
    tool_manager = getattr(mcp, "_tool_manager", None)
    tools = getattr(tool_manager, "_tools", {})
    schema = (
        [getattr(item, "parameters", {}) for item in tools.values()]
        if isinstance(tools, dict)
        else []
    )
    TELEMETRY.set_schema_bytes(
        len(json.dumps(schema, default=str, separators=(",", ":")).encode())
    )
    return mcp


def main() -> None:
    with log_context(service="mcp"), service_log_scope(service="mcp"):
        build_mcp_server().run(transport="streamable-http")


if __name__ == "__main__":
    main()
