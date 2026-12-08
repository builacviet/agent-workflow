FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# MCP connects to PostgreSQL via PG_RUNTIME_DSN; no local SQLite state or Git client.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml /app/pyproject.toml
COPY src/agent_workflow /app/src/agent_workflow
RUN python -m pip install --no-cache-dir ".[mcp,postgres]" \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin appuser

ENV HOME=/home/appuser
USER appuser
EXPOSE 8000
CMD ["python", "-m", "agent_workflow.interfaces.mcp.server"]
