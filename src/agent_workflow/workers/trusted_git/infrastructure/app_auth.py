"""Layer: Infrastructure
Responsibility: Manage publication App identity, scoped tokens and bounded HTTP children.
Dependencies: Standard library, canonical errors/budget and worker-local adapters.
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from agent_workflow.contracts.budget import check_deadline, operation_timeout
from agent_workflow.contracts.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.contracts.github_app_credentials import (
    validate_worker_app_credentials,
)
from agent_workflow.contracts.workflow_identity import REPOSITORY
from agent_workflow.workers.trusted_git.application.contracts import (
    GitHubHttpStatusError,
)
from agent_workflow.workers.trusted_git.infrastructure.github import GitHubVerifier


def _http_worker_command() -> list[str]:
    # Script path also works from an installed wheel without PYTHONPATH changes.
    return [sys.executable, str(Path(__file__).with_name("http_transport.py"))]


def _stop_http_worker(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.kill()
    try:
        process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        raise RuntimeContractError(
            "HTTP worker termination unconfirmed; reconciliation required"
        ) from None


def _run_http_worker(data: bytes) -> bytes:
    # Preserve an absolute total limit across process startup and all socket IO.
    end = time.monotonic() + operation_timeout(20)
    process = subprocess.Popen(
        _http_worker_command(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        remaining = min(end - time.monotonic(), operation_timeout(20))
        if remaining <= 0:
            raise TimeoutError("HTTP request deadline exceeded")
        output, _ = process.communicate(data, timeout=remaining)
        check_deadline()
        if process.returncode == 2 and len(output) <= 256:
            try:
                parsed = json.loads(output)
            except ValueError:
                parsed = None
            if (
                isinstance(parsed, dict)
                and type(parsed.get("http_status")) is int
                and 400 <= parsed["http_status"] <= 599
            ):
                raise GitHubHttpStatusError(parsed["http_status"])
        if process.returncode or len(output) > 2_000_000:
            raise RuntimeExecutionError("GitHub App request failed")
        return output
    except BaseException:
        # No background HTTP thread/request survives a completed cancellation.
        # Reaping is cleanup, with its own bounded grace after execution expiry.
        _stop_http_worker(process)
        raise


def request_json(
    method: str, endpoint: str, token: str, payload: dict | None = None
) -> Any:
    if not endpoint.startswith("/") or endpoint.startswith("//"):
        raise RuntimeAdmissionError("invalid GitHub endpoint")
    try:
        data = json.dumps(
            {
                "method": method,
                "endpoint": endpoint,
                "token": token,
                "payload": payload,
            }
        ).encode()
        body = _run_http_worker(data)
        return json.loads(body) if body else None
    except GitHubHttpStatusError as exc:
        raise GitHubHttpStatusError(exc.status_code) from None
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        RuntimeExecutionError,
        RuntimeContractError,
    ):
        raise RuntimeExecutionError(
            "GitHub App request failed or timed out; reconciliation required"
        ) from None


def sign_rs256(data: bytes, key: Path) -> bytes:
    try:
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", str(key)],
            input=data,
            capture_output=True,
            check=True,
            timeout=operation_timeout(10),
        ).stdout
        check_deadline()
        return result
    except (OSError, subprocess.SubprocessError):
        raise RuntimeExecutionError("GitHub App signing failed") from None


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class GitHubApp:
    def __init__(
        self,
        app_id: int,
        installation_id: int,
        pem: Path,
        app_slug: str,
        bot_id: int,
        *,
        transport: Callable = request_json,
        signer: Callable = sign_rs256,
        clock: Callable[[], float] = time.time,
    ) -> None:
        pem = validate_worker_app_credentials(
            app_id, installation_id, pem, app_slug, bot_id
        )
        self.app_slug, self.bot_id = app_slug, bot_id
        self.bot_login = app_slug + "[bot]"
        self.app_id, self.installation_id, self.pem = (
            app_id,
            installation_id,
            pem,
        )
        self.transport, self.signer, self.clock = transport, signer, clock
        self._token, self._expires = "", 0.0

    def _request(
        self,
        method: str,
        endpoint: str,
        token: str,
        payload: dict | None = None,
    ) -> Any:
        check_deadline()
        result = self.transport(method, endpoint, token, payload)
        check_deadline()
        return result

    def jwt(self) -> str:
        now = int(self.clock())
        header = b64(b'{"alg":"RS256","typ":"JWT"}')
        claims = b64(
            json.dumps(
                {"iat": now - 60, "exp": now + 540, "iss": str(self.app_id)}
            ).encode()
        )
        message = (header + "." + claims).encode()
        return message.decode() + "." + b64(self.signer(message, self.pem))

    def token(self) -> str:
        if self._expires > self.clock() + 120:
            return self._token
        jwt = self.jwt()
        app = self._request("GET", "/app", jwt)
        installation = self._request("GET", f"/repos/{REPOSITORY}/installation", jwt)
        if (
            not isinstance(app, dict)
            or not isinstance(installation, dict)
            or type(app.get("id")) is not int
            or app.get("id") != self.app_id
            or app.get("slug") != self.app_slug
            or type(installation.get("id")) is not int
            or installation.get("id") != self.installation_id
            or type(installation.get("app_id")) is not int
            or installation.get("app_id") != self.app_id
            or "suspended_at" not in installation
            or installation.get("suspended_at") is not None
        ):
            raise RuntimeContractError("GitHub App or installation identity mismatch")
        result = self._request(
            "POST",
            f"/app/installations/{self.installation_id}/access_tokens",
            jwt,
            {
                "repositories": [REPOSITORY.split("/")[1]],
                "permissions": {"contents": "write", "pull_requests": "write"},
            },
        )
        try:
            expires = datetime.fromisoformat(
                result["expires_at"].replace("Z", "+00:00")
            ).timestamp()
            token = result["token"]
            if (
                not isinstance(token, str)
                or not token
                or not self.clock() + 120 < expires <= self.clock() + 3660
            ):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise RuntimeContractError("invalid installation token response") from None
        self._token, self._expires = token, expires
        return token

    def api(self, method: str, endpoint: str, payload: dict | None = None) -> Any:
        return self._request(method, endpoint, self.token(), payload)

    def identity(self) -> tuple[str, str]:
        bot = self.api("GET", "/users/" + self.bot_login)
        if (
            not isinstance(bot, dict)
            or bot.get("login") != self.bot_login
            or bot.get("type") != "Bot"
            or type(bot.get("id")) is not int
            or bot.get("id") != self.bot_id
        ):
            raise RuntimeContractError("GitHub bot identity mismatch")
        return (
            self.bot_login,
            f"{self.bot_id}+{self.bot_login}@users.noreply.github.com",
        )

    def revoke(self) -> None:
        if self._token:
            try:
                self._request("DELETE", "/installation/token", self._token)
            finally:
                self._token, self._expires = "", 0.0


class AppVerifier(GitHubVerifier):
    def __init__(self, app: GitHubApp) -> None:
        super().__init__({REPOSITORY}, app)
