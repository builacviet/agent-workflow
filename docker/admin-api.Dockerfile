FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml /app/pyproject.toml
COPY src/agent_workflow /app/src/agent_workflow
RUN python -m pip install --no-cache-dir ".[mcp,postgres]" \
    && useradd --uid 10003 --create-home --shell /usr/sbin/nologin adminapi \
    && mkdir -p /tmp \
    && chown adminapi:adminapi /tmp

ENV HOME=/home/adminapi
USER adminapi
EXPOSE 8082
CMD ["python", "-m", "agent_workflow.interfaces.web_api.server"]
