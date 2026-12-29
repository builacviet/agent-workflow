"""Layer: Interfaces/WebAPI
Responsibility: Validate startup configuration and run the Web Admin API uvicorn server.
Dependencies: AppConfig, Web API Composition provider, Starlette app, and uvicorn.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import uvicorn

from agent_workflow.app_config import AppConfig, validate_pg_runtime_dsn
from agent_workflow.composition.web_api_deps import web_api_backend_scope
from agent_workflow.infrastructure.config.yaml_loader import load_yaml
from agent_workflow.interfaces.web_api.app import create_web_api_app
from agent_workflow.observability.log_context import log_context
from agent_workflow.observability.structured_logging import service_log_scope

_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8082


def _load_agent_catalog_from_env() -> tuple[dict[str, Any], ...] | None:
    raw_path = (
        os.environ.get("AGENT_WORKFLOW_CONFIG")
        or os.environ.get("CONTROLLER_CONFIG_PATH")
        or ""
    ).strip()
    if not raw_path:
        return None
    config_path = Path(raw_path)
    if not config_path.is_file():
        return None
    parsed = load_yaml(config_path.read_text(encoding="utf-8"))
    raw_agents = parsed.get("agents")
    if not isinstance(raw_agents, list):
        return ()
    catalog: list[dict[str, Any]] = []
    for entry in raw_agents:
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        catalog.append(
            {
                "id": str(entry["id"]),
                "runtime": str(entry.get("runtime") or ""),
                "provider": str(entry.get("provider") or ""),
                "allowed_models": list(entry.get("allowed_models") or ()),
                "allowed_providers": list(entry.get("allowed_providers") or ()),
            }
        )
    return tuple(catalog)


def main() -> None:
    """Validate configuration and serve the Web Admin API bound to 127.0.0.1 by default."""
    with log_context(service="admin_api"), service_log_scope(service="admin_api"):
        dsn = validate_pg_runtime_dsn(os.environ.get("PG_RUNTIME_DSN"))
        host = os.environ.get("ADMIN_API_HOST", _DEFAULT_HOST).strip() or _DEFAULT_HOST
        port = int(os.environ.get("ADMIN_API_PORT", str(_DEFAULT_PORT)))
        agent_catalog = _load_agent_catalog_from_env()

        with web_api_backend_scope(AppConfig(pg_runtime_dsn=dsn)) as backend:
            app = create_web_api_app(backend, agent_catalog=agent_catalog)
            uvicorn.run(app, host=host, port=port, access_log=False)


if __name__ == "__main__":
    main()
