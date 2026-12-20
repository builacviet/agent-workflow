"""Layer: Infrastructure
Responsibility: Post idempotent zero-LLM PR conversation comments after corrective publish.
Dependencies: AppConfig WorkerSettings, Application runtime corrective comment contracts, HTTPX, JWT, and TechLeadGitHub HTTP helpers.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from pathlib import Path

import httpx
import jwt

from agent_workflow.app_config import WorkerSettings
from agent_workflow.application.runtime.corrective_comment import (
    CorrectiveCommentRequest,
    CorrectiveCommentResult,
    corrective_comment_marker,
    format_corrective_comment_markdown,
)
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.types import GitHubRepository
from agent_workflow.application.techlead.validators import (
    validate_body,
    validate_github_repository,
    validate_pr_number,
    validate_sha,
)
from agent_workflow.infrastructure.techlead.github import (
    MUTATION_UNVERIFIED,
    bearer_token,
    object_field,
    positive_id,
    provider_client,
    read_secret,
    request_json,
    request_json_list,
)

_COMMENT_PERMISSIONS = {"metadata": "read", "pull_requests": "write"}
_MAX_COMMENT_PAGES = 10


class TrustedGitHubCorrectiveCommenter:
    """Host-side GitHub PR conversation commenter backed by the Worker GitHub App."""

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

    @property
    def _bot_login(self) -> str:
        return f"{self._config.app_slug}[bot]"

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
                "permissions": _COMMENT_PERMISSIONS,
            },
            mutation=True,
        )
        repositories = issued.get("repositories")
        if (
            issued.get("permissions") != _COMMENT_PERMISSIONS
            or not isinstance(repositories, list)
            or len(repositories) != 1
            or object_field(repositories[0]).get("full_name") != repository
        ):
            raise TechLeadError("Worker GitHub installation token scope mismatch")
        token = bearer_token(issued.get("token"))
        try:
            expires = datetime.fromisoformat(issued["expires_at"])
            if expires.utcoffset() is None or not (
                self._clock() < expires.timestamp() <= self._clock() + 3660
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError):
            raise TechLeadError(
                "Invalid or expired Worker GitHub installation token"
            ) from None
        return token

    def post_comment(
        self, request: CorrectiveCommentRequest
    ) -> CorrectiveCommentResult:
        try:
            repository = validate_github_repository(request.repository)
        except ValueError:
            raise TechLeadError("Invalid GitHub repository") from None
        validate_pr_number(request.pr_number)
        validate_sha(request.head_sha)
        body = format_corrective_comment_markdown(request)
        validate_body(body)
        marker = corrective_comment_marker(
            request.task_id, request.review_round, request.head_sha
        )
        return asyncio.run(
            self._post_comment_async(
                repository=repository,
                pr_number=request.pr_number,
                body=body,
                marker=marker,
            )
        )

    async def _post_comment_async(
        self,
        *,
        repository: GitHubRepository,
        pr_number: int,
        body: str,
        marker: str,
    ) -> CorrectiveCommentResult:
        repo_path = f"/repos/{repository}"
        pr_url = f"https://github.com/{repository}/pull/{pr_number}"
        async with self._client() as client:
            token = await self._authenticate(client, repository)
            pr = await request_json(
                client, "GET", f"{repo_path}/pulls/{pr_number}", token
            )
            if pr.get("state") != "open":
                raise TechLeadError("GitHub pull request is closed")

            exhausted = False
            for page in range(1, _MAX_COMMENT_PAGES + 1):
                comments = await request_json_list(
                    client,
                    "GET",
                    f"{repo_path}/issues/{pr_number}/comments?per_page=100&page={page}",
                    token,
                )
                for existing in comments:
                    user = existing.get("user")
                    if (
                        isinstance(user, dict)
                        and user.get("login") == self._bot_login
                        and isinstance(existing.get("body"), str)
                        and marker in existing["body"]
                    ):
                        raw_id = existing.get("id")
                        comment_id = raw_id if positive_id(raw_id) else None
                        raw_url = existing.get("html_url")
                        if isinstance(raw_url, str) and raw_url.strip():
                            html_url: str | None = raw_url
                        elif comment_id is not None:
                            html_url = f"{pr_url}#issuecomment-{comment_id}"
                        else:
                            html_url = None
                        return CorrectiveCommentResult(
                            published=False,
                            duplicate=True,
                            comment_id=comment_id,
                            html_url=html_url,
                        )
                if len(comments) < 100:
                    exhausted = True
                    break

            if not exhausted:
                raise TechLeadError(
                    "PR comment scan reached page limit without confirming marker absence"
                )

            created = await request_json(
                client,
                "POST",
                f"{repo_path}/issues/{pr_number}/comments",
                token,
                expected_status=201,
                payload={"body": body},
                mutation=True,
            )
            if (
                not positive_id(created.get("id"))
                or not isinstance(created.get("user"), dict)
                or created["user"].get("login") != self._bot_login
            ):
                raise TechLeadError(MUTATION_UNVERIFIED)
            raw_url = created.get("html_url")
            html_url = (
                raw_url
                if isinstance(raw_url, str) and raw_url.strip()
                else f"{pr_url}#issuecomment-{created['id']}"
            )
            return CorrectiveCommentResult(
                published=True,
                duplicate=False,
                comment_id=created["id"],
                html_url=html_url,
            )
