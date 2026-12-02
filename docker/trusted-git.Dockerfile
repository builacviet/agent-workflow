# Reuse the approved base digest; remove its Node/Yarn tooling from this image.
FROM node:22-bookworm-slim@sha256:4b150b48b4116e2a22f2c39cc27025fbf4f153e2078fd3b14d159fdb5c7279da
RUN apt-get update && apt-get install -y --no-install-recommends python3 git ca-certificates openssl \
    && rm -rf /var/lib/apt/lists/* /usr/local/lib/node_modules /opt/yarn* \
    && rm -f /usr/local/bin/node /usr/local/bin/nodejs /usr/local/bin/npm /usr/local/bin/npx /usr/local/bin/yarn /usr/local/bin/yarnpkg /usr/local/bin/corepack \
    && useradd --uid 10001 --create-home coder
ENV HOME=/home/coder
COPY src/agent_workflow/__init__.py /opt/worker-src/agent_workflow/
COPY src/agent_workflow/workers/__init__.py /opt/worker-src/agent_workflow/workers/
COPY src/agent_workflow/application/exceptions.py /opt/worker-src/agent_workflow/application/
COPY src/agent_workflow/budget.py src/agent_workflow/github_app_credentials.py /opt/worker-src/agent_workflow/
COPY src/agent_workflow/domain/__init__.py src/agent_workflow/domain/exceptions.py src/agent_workflow/domain/workflow_identity.py /opt/worker-src/agent_workflow/domain/
COPY src/agent_workflow/workers/trusted_git /opt/worker-src/agent_workflow/workers/trusted_git
ENV PYTHONPATH=/opt/worker-src
USER 10001:10001
WORKDIR /workspace
ENTRYPOINT ["python3", "-m", "agent_workflow.workers.trusted_git.cli"]
