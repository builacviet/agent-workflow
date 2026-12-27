"""Layer: Infrastructure
Responsibility: Resolve default-branch HEAD SHA from GitHub using the Worker GitHub App.
Dependencies: AppConfig WorkerSettings, HTTPX, JWT, and TechLeadGitHub HTTP helpers.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import httpx
import jwt

from agent_workflow.app_config import WorkerSettings
from agent_workflow.application.exceptions import RuntimeAdmissionError
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.types import GitHubRepository
from agent_workflow.application.techlead.validators import (
    validate_github_repository,
    validate_sha,
)
from agent_workflow.infrastructure.techlead.github import (
    bearer_token,
    object_field,
    provider_client,
    read_secret,
    request_json,
)

_READ_CONTENTS_PERMISSIONS = {"metadata": "read", "contents": "read"}


class TrustedGitHubBaseShaResolver:
    """Host-side GitHub branch HEAD resolver backed by the Worker GitHub App."""

    def __init__(
        self,
        config: WorkerSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        signer=jwt.encode,
        clock=time.time,
    ) -> None:
        self._config = config
        self._transport = transport
        self._signer = signer
        self._clock = clock

    def _client(self) -> httpx.AsyncClient:
        return provider_client(
            "https://api.github.com",
            {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            self._transport,
        )

    def _assertion(self) -> str:
        private_key = read_secret(Path(self._config.pem), 16_384)
        now = int(self._clock())
        try:
            return self._signer(
                {"iat": now - 60, "exp": now + 480, "iss": str(self._config.app_id)},
                private_key,
                algorithm="RS256",
            )
        except (jwt.PyJWTError, ValueError, TypeError, UnicodeError):
            raise TechLeadError("Invalid Worker GitHub App key") from None

    async def _authenticate(
        self, client: httpx.AsyncClient, repository: GitHubRepository
    ) -> str:
        assertion = self._assertion()
        issued = await request_json(
            client,
            "POST",
            f"/app/installations/{self._config.installation_id}/access_tokens",
            assertion,
            expected_status=201,
            payload={
                "repositories": [repository.split("/", 1)[1]],
                "permissions": _READ_CONTENTS_PERMISSIONS,
            },
        )
        return bearer_token(issued.get("token"))

    async def _resolve_async(self, repository: str, branch: str) -> str:
        validated_repo = validate_github_repository(repository)
        clean_branch = branch.strip()
        if not clean_branch or ".." in clean_branch or clean_branch.startswith("/"):
            raise RuntimeAdmissionError("invalid branch name for base_sha resolution")
        async with self._client() as client:
            token = await self._authenticate(client, validated_repo)
            payload = await request_json(
                client,
                "GET",
                f"/repos/{validated_repo}/git/ref/heads/{clean_branch}",
                token,
                expected_status=200,
            )
        obj = object_field(payload.get("object"))
        raw_sha = obj.get("sha")
        if not isinstance(raw_sha, str):
            raise RuntimeAdmissionError("GitHub ref response missing commit sha")
        try:
            validate_sha(raw_sha)
        except Exception as exc:
            raise RuntimeAdmissionError(
                f"invalid base_sha from GitHub ref response: {exc}"
            ) from None
        return raw_sha

    def resolve_base_sha(self, repository: str, branch: str = "main") -> str:
        try:
            return asyncio.run(self._resolve_async(repository, branch))
        except RuntimeAdmissionError:
            raise
        except Exception as exc:
            raise RuntimeAdmissionError(
                f"failed to resolve base_sha for {repository}@{branch}: {exc}"
            ) from None
