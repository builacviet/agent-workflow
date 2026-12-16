FROM node:22-bookworm-slim@sha256:4b150b48b4116e2a22f2c39cc27025fbf4f153e2078fd3b14d159fdb5c7279da
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates python3 python3-venv git openssl \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL https://antigravity.google/cli/install.sh | bash \
    && cp /root/.local/bin/agy /usr/local/bin/agy \
    && chmod 755 /usr/local/bin/agy \
    && agy --version \
    && python3 -m venv /opt/testenv \
    && /opt/testenv/bin/pip install --no-cache-dir 'pytest>=8,<10' 'mcp==1.30.0' 'PyYAML>=6.0.2,<7' 'SQLAlchemy>=2.0,<3' 'psycopg[binary]>=3.2,<4' 'alembic>=1.13,<2' 'PyJWT[crypto]>=2.10,<3' 'ruff==0.17.0' \
    && useradd --uid 10001 --create-home coder
ENV PATH=/opt/testenv/bin:$PATH HOME=/home/coder
COPY src/agent_workflow/__init__.py /opt/worker-src/agent_workflow/
COPY src/agent_workflow/workers/__init__.py /opt/worker-src/agent_workflow/workers/
COPY src/agent_workflow/application/exceptions.py /opt/worker-src/agent_workflow/application/
COPY src/agent_workflow/contracts /opt/worker-src/agent_workflow/contracts
COPY src/agent_workflow/workers/agent_runtime /opt/worker-src/agent_workflow/workers/agent_runtime
ENV PYTHONPATH=/opt/worker-src
USER 10001:10001
WORKDIR /workspace
ENTRYPOINT ["python", "-m", "agent_workflow.workers.agent_runtime.interfaces.cli"]
