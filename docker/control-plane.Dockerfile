FROM python:3.12-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml /app/pyproject.toml
RUN mkdir -p /app/src/agent_workflow
COPY src/agent_workflow/__init__.py /app/src/agent_workflow/__init__.py
COPY src/agent_workflow/app_config.py /app/src/agent_workflow/app_config.py
COPY src/agent_workflow/budget.py /app/src/agent_workflow/budget.py
COPY src/agent_workflow/github_app_credentials.py /app/src/agent_workflow/github_app_credentials.py
COPY src/agent_workflow/sandbox_state_paths.py /app/src/agent_workflow/sandbox_state_paths.py
COPY src/agent_workflow/application /app/src/agent_workflow/application
COPY src/agent_workflow/composition /app/src/agent_workflow/composition
COPY src/agent_workflow/contracts /app/src/agent_workflow/contracts
COPY src/agent_workflow/domain /app/src/agent_workflow/domain
COPY src/agent_workflow/infrastructure /app/src/agent_workflow/infrastructure
COPY src/agent_workflow/interfaces /app/src/agent_workflow/interfaces
COPY src/agent_workflow/observability /app/src/agent_workflow/observability
COPY src/agent_workflow/resources /app/src/agent_workflow/resources
COPY tests /app/tests

FROM base AS admin-api
RUN python -m pip install --no-cache-dir '.[admin,postgres]' \
    && useradd --uid 10003 --create-home --shell /usr/sbin/nologin adminapi \
    && mkdir -p /tmp \
    && chown adminapi:adminapi /tmp
ENV HOME=/home/adminapi
USER adminapi
EXPOSE 8082
CMD ["python", "-m", "agent_workflow.interfaces.web_api.server"]

FROM base AS mcp
RUN python -m pip install --no-cache-dir '.[mcp,postgres]' \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin appuser
ENV HOME=/home/appuser
USER appuser
EXPOSE 8000
CMD ["python", "-m", "agent_workflow.interfaces.mcp.server"]

FROM base AS webhook
RUN python -m pip install --no-cache-dir '.[postgres]' \
    && useradd --uid 10002 --create-home --shell /usr/sbin/nologin webhook \
    && mkdir -p /tmp \
    && chown webhook:webhook /tmp
ENV HOME=/home/webhook
USER webhook
EXPOSE 8081
CMD ["python", "-m", "agent_workflow.interfaces.webhook.server"]
