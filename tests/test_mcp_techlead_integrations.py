"""Offline tests for the dedicated MCP Tech Lead trust boundary."""

import asyncio
import json
from contextlib import nullcontext
from dataclasses import asdict, replace
from types import SimpleNamespace

import httpx
import pytest
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.provider import AccessToken
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult

from agent_workflow.app_config import (
    AppConfig,
    TechLeadGitHubConfig,
    TechLeadNotionConfig,
)
from agent_workflow.application.review.dtos import ReviewQueueItem
from agent_workflow.application.techlead.dtos import NotionIdentity
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.validators import validate_github_repository
from agent_workflow.composition.mcp_deps import (
    review_queue_provider,
    review_reads_provider,
    review_writes_provider,
    task_operations_provider,
    techlead_backlog_provider,
    techlead_github_provider,
    techlead_notion_provider,
)
from agent_workflow.infrastructure.techlead.github import TechLeadGitHub
from agent_workflow.infrastructure.techlead.notion import TechLeadNotion
from agent_workflow.interfaces.mcp.server import (
    create_mcp_server,
    get_server_info,
    ping,
)
from agent_workflow.interfaces.mcp.tools import register_tools


async def _comment_review(client, number, sha, body):
    result = asdict(await client.submit_review(number, sha, "COMMENT", body))
    del result["state"]
    return result


REPO = "builacviet/agent-workflow"
PULL = f"/repos/{REPO}/pulls/42"
HEAD = "a" * 40
BOT_ID = "29a9989d-472f-4470-a550-d67a62b63cc3"
PAGE = "418f9201-4abd-814f-bb4a-f8e2e7d135bf"
OTHER = "b55c9c91-384d-452b-81db-d1ef79372b75"
COMMENT = "3c90c3cc-0d44-4b50-8888-8dd25736052a"
GH_TOKEN = "synthetic_installation.header.signature"
NOTION_TOKEN = "synthetic_notion_token"
APP_ASSERTION = "synthetic.app.assertion"
PERMISSIONS = {"metadata": "read", "pull_requests": "write"}
LEGACY = {
    "ping",
    "get_server_info",
    "list_review_queue",
    "get_review_context",
    "claim_review",
    "submit_review",
    "get_review_result",
    "register_task_handoff",
    "get_coder_assignment",
}
NEW = {
    "tl_github_identity": {},
    "tl_github_get_pr": {"pr_number": 42},
    "tl_github_comment_review": {
        "pr_number": 42,
        "expected_head_sha": HEAD,
        "body": "x",
    },
    "tl_github_submit_review": {
        "pr_number": 42,
        "expected_head_sha": HEAD,
        "event": "APPROVE",
        "body": "x",
    },
    "tl_notion_identity": {},
    "tl_notion_get_task": {"page_id": PAGE},
    "tl_notion_comment": {"page_id": PAGE, "body": "x"},
    "tl_notion_create_task": {
        "request": {
            "task_id": "LEAN-03",
            "title": "Example",
            "contract": [{"type": "paragraph", "text": "Scope"}],
        }
    },
    "tl_notion_update_task": {
        "request": {
            "page_id": PAGE,
            "task_id": "LEAN-03",
            "expected_revision": "0" * 64,
            "status": "In Progress",
        }
    },
    "tl_notion_approval_snapshot": {
        "request": {
            "page_id": PAGE,
            "task_id": "LEAN-03",
            "approval": {
                "approved_revision": "0" * 64,
                "base": HEAD,
                "branch": "codex/lean-03",
                "model": "gpt-5.4",
                "effort": "medium",
                "network": False,
            },
        }
    },
}


@pytest.fixture
def auth_env(monkeypatch):
    for setting in (
        "WFC_OAUTH_EXPECTED_CLIENT_ID",
        *("TECHLEAD_" + name for name in ("GITHUB_APP_SLUG", "NOTION_BOT_ID")),
    ):
        monkeypatch.delenv(setting, raising=False)
    for setting, value in {
        "WFC_AUTH_MODE": "auth0",
        "WFC_PUBLIC_HOST": "test.example.org",
        "WFC_AUTH0_ISSUER": "https://example.us.auth0.com/",
        "WFC_AUTH0_ALLOWED_SUB": "auth0|test",
        "WFC_AUTH0_CLIENT_ID": "https://chatgpt.com/oauth/client.json",
        "WFC_AUTH0_SCOPE": "wfc:workflow",
    }.items():
        monkeypatch.setenv(setting, value)


def _server(
    queue_provider=review_queue_provider,
    github_provider=techlead_github_provider,
    notion_provider=techlead_notion_provider,
    backlog_provider=techlead_backlog_provider,
):
    mcp = create_mcp_server()
    mcp.tool()(ping)
    mcp.tool()(get_server_info)
    register_tools(
        mcp,
        task_operations_provider,
        queue_provider,
        review_reads_provider,
        review_writes_provider,
        github_provider,
        notion_provider,
        backlog_provider,
    )
    return mcp


def test_optional_tools_preserve_nine_legacy_schemas(auth_env, monkeypatch):
    oauth = asyncio.run(_server().list_tools())
    assert {tool.name for tool in oauth} == LEGACY | NEW.keys()
    monkeypatch.setenv("WFC_AUTH_MODE", "bearer")
    legacy = asyncio.run(_server().list_tools())
    assert {tool.name for tool in legacy} == LEGACY
    assert {tool.name: tool.inputSchema for tool in legacy} == {
        tool.name: tool.inputSchema for tool in oauth if tool.name in LEGACY
    }
    for tool in oauth:
        if tool.name in NEW:
            assert set(tool.inputSchema["properties"]) == set(NEW[tool.name]) | (
                {"repository"} if tool.name.startswith("tl_github_") else set()
            )
            assert tool.meta == {
                "securitySchemes": [
                    {"type": "oauth2", "scopes": ["wfc:workflow", "wfc:techlead"]}
                ]
            }
        else:
            assert tool.meta is None


@pytest.mark.parametrize(
    "case, message",
    [
        ("missing_identity", "OAuth authorization required"),
        ("wrong_scope", "OAuth authorization required"),
        ("wrong_subject", "OAuth authorization required"),
        ("scope_collision", "OAuth authorization required"),
        ("bearer", "require Auth0"),
        ("disabled", "connection disabled or invalid"),
    ],
)
def test_every_tool_checks_auth0_and_config_before_io(
    auth_env, monkeypatch, case, message
):
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

    def denied_provider():
        pytest.fail("unauthorized invocation must not resolve a provider")

    server = (
        _server()
        if case == "disabled"
        else _server(
            github_provider=denied_provider,
            notion_provider=denied_provider,
            backlog_provider=denied_provider,
        )
    )
    scopes = ["wfc:workflow", "wfc:techlead"]
    subject = "auth0|test"
    if case == "wrong_scope":
        scopes = ["wfc:workflow", "wfc:techlead:other"]
    if case == "scope_collision":
        monkeypatch.setenv("WFC_AUTH0_SCOPE", "wfc:techlead")
    if case == "wrong_subject":
        subject = "auth0|someone"
    if case == "bearer":
        monkeypatch.setenv("WFC_AUTH_MODE", "bearer")
    verified = AccessToken(
        token="synthetic", client_id="test", scopes=scopes, subject=subject
    )

    async def exercise():
        reset = auth_context_var.set(
            None if case == "missing_identity" else AuthenticatedUser(verified)
        )
        try:
            for tool, args in NEW.items():
                if case == "wrong_scope":
                    denied = await server.call_tool(tool, args)
                    assert isinstance(denied, CallToolResult)
                    assert denied.isError
                    assert (
                        "insufficient_scope" in denied.meta["mcp/www_authenticate"][0]
                    )
                else:
                    with pytest.raises(ToolError, match=message):
                        await server.call_tool(tool, args)
        finally:
            auth_context_var.reset(reset)

    def no_http(*args, **kwargs):
        pytest.fail("rejected invocation must not create any HTTP client")

    monkeypatch.setattr(httpx, "AsyncClient", no_http)
    asyncio.run(exercise())


def test_git_config_does_not_accept_coder_or_controller(tmp_path):
    values = {
        "TECHLEAD_GITHUB_APP_ID": "11",
        "TECHLEAD_GITHUB_INSTALLATION_ID": "22",
        "TECHLEAD_GITHUB_APP_SLUG": "fixture-techlead",
        "TECHLEAD_GITHUB_BOT_ID": "33",
        "TECHLEAD_GITHUB_KEY_FILE": str(tmp_path / "key.pem"),
        "TECHLEAD_GITHUB_TEST_PRS": "not-a-pr",
    }
    assert AppConfig.techlead_github(values).bot_id == 33
    for changes in (
        {"TECHLEAD_GITHUB_APP_SLUG": "builacviet-wfc-coder"},
        {"WFC_CONTROLLER_INSTALLATION_ID": "22"},
        {"TECHLEAD_GITHUB_INSTALLATION_ID": "0"},
        {"TECHLEAD_GITHUB_KEY_FILE": "relative.pem"},
    ):
        with pytest.raises(ValueError, match="connection disabled or invalid"):
            AppConfig.techlead_github(values | changes)


def test_notion_config_ignores_removed_page_allowlists(tmp_path):
    values = {
        "TECHLEAD_NOTION_BOT_ID": BOT_ID,
        "TECHLEAD_NOTION_TOKEN_FILE": str(tmp_path / "token"),
        "TECHLEAD_NOTION_TASK_PAGES": "not-a-uuid",
        "TECHLEAD_NOTION_TEST_PAGES": f"https://notion.so/{PAGE}",
    }
    assert AppConfig.techlead_notion(values).bot_id == BOT_ID
    for changes in (
        {"TECHLEAD_NOTION_BOT_ID": ""},
        {"TECHLEAD_NOTION_TOKEN_FILE": "relative"},
    ):
        with pytest.raises(ValueError, match="connection disabled or invalid"):
            AppConfig.techlead_notion(values | changes)


@pytest.fixture
def github(tmp_path):
    pem = tmp_path / "fixture.pem"
    pem.write_bytes(b"synthetic PEM fixture")
    config = TechLeadGitHubConfig(11, 22, "fixture-techlead", 33, pem)
    bot = {"id": 33, "login": config.bot_login, "type": "Bot"}
    app = {"id": 11, "slug": config.app_slug, "permissions": PERMISSIONS}
    installation = {
        "id": 22,
        "app_id": 11,
        "app_slug": config.app_slug,
        "suspended_at": None,
        "permissions": PERMISSIONS,
    }
    scoped = {"repositories": [{"full_name": REPO}]}
    issued = {
        **scoped,
        "token": GH_TOKEN,
        "expires_at": "2023-11-14T22:30:00Z",
        "permissions": PERMISSIONS,
    }
    pr = {
        "number": 42,
        "base": {"repo": {"full_name": REPO}},
        "head": {"sha": HEAD},
        "state": "open",
        "draft": True,
        "body": GH_TOKEN,
    }
    paths = {
        "/app": httpx.Response(200, json=app),
        f"/repos/{REPO}/installation": httpx.Response(200, json=installation),
        "/app/installations/22/access_tokens": httpx.Response(201, json=issued),
        "/installation/repositories": httpx.Response(
            200, json={**scoped, "total_count": 1}
        ),
        "/users/fixture-techlead[bot]": httpx.Response(200, json=bot),
        PULL: httpx.Response(200, json=pr),
        f"{PULL}/reviews": httpx.Response(
            200, json={"id": 50, "commit_id": HEAD, "state": "COMMENTED", "user": bot}
        ),
    }
    calls = []

    def handle(request):
        assert request.url.scheme == "https" and request.url.host == "api.github.com"
        calls.append(request)
        path = request.url.path
        expected = (
            APP_ASSERTION
            if path.startswith("/app") or path.endswith("/installation")
            else GH_TOKEN
        )
        assert request.headers["Authorization"] == f"Bearer {expected}"
        return paths[path]

    def signer(claims, key, *, algorithm):
        assert key == b"synthetic PEM fixture"
        assert claims == {"iat": 1_699_999_940, "exp": 1_700_000_480, "iss": "11"}
        assert algorithm == "RS256"
        return APP_ASSERTION

    client = TechLeadGitHub(
        config,
        transport=httpx.MockTransport(handle),
        signer=signer,
        clock=lambda: 1_700_000_000,
    )
    return client, paths, calls


def test_github_identity_and_minimal_pr_projection(github):
    client, _, calls = github
    actor = asdict(asyncio.run(client.identity()))
    assert actor == {
        "app_id": 11,
        "app_slug": "fixture-techlead",
        "installation_id": 22,
        "login": "fixture-techlead[bot]",
        "id": 33,
        "type": "Bot",
    }
    assert json.loads(calls[2].content) == {
        "repositories": ["agent-workflow"],
        "permissions": PERMISSIONS,
    }
    calls.clear()
    assert asdict(asyncio.run(client.get_pr(42))) == {
        "repository": REPO,
        "number": 42,
        "head_sha": HEAD,
        "state": "open",
        "draft": True,
        "url": f"https://github.com/{REPO}/pull/42",
    }
    assert calls[-1].url.path == PULL


def test_github_review_only_comment_pinned_to_fresh_head(github):
    client, _, calls = github
    result = asyncio.run(_comment_review(client, 42, HEAD, "fixture comment"))
    assert [request.method for request in calls[-2:]] == ["GET", "POST"]
    assert [request.url.path for request in calls[-2:]] == [PULL, f"{PULL}/reviews"]
    assert json.loads(calls[-1].content) == {
        "event": "COMMENT",
        "commit_id": HEAD,
        "body": "fixture comment",
    }
    assert result == {
        "id": 50,
        "commit_id": HEAD,
        "author": "fixture-techlead[bot]",
        "url": f"https://github.com/{REPO}/pull/42#pullrequestreview-50",
    }


@pytest.mark.parametrize(
    "event,state",
    [
        ("COMMENT", "COMMENTED"),
        ("APPROVE", "APPROVED"),
        ("REQUEST_CHANGES", "CHANGES_REQUESTED"),
    ],
)
def test_submit_review_verifies_native_state(github, event, state):
    client, paths, calls = github
    response = paths[f"{PULL}/reviews"].json() | {"state": state}
    paths[f"{PULL}/reviews"] = httpx.Response(200, json=response)
    result = asdict(asyncio.run(client.submit_review(42, HEAD, event, "fixture")))
    assert result == {
        "id": 50,
        "commit_id": HEAD,
        "author": "fixture-techlead[bot]",
        "url": f"https://github.com/{REPO}/pull/42#pullrequestreview-50",
        "state": state,
    }
    assert json.loads(calls[-1].content) == {
        "event": event,
        "commit_id": HEAD,
        "body": "fixture",
    }


@pytest.mark.parametrize("event", ["approve", "DISMISS", "", None, 1, []])
def test_submit_review_rejects_invalid_event_before_provider(github, event):
    client, _, calls = github
    with pytest.raises(TechLeadError):
        asyncio.run(client.submit_review(42, HEAD, event, "fixture"))
    assert calls == []


@pytest.mark.parametrize(
    "patch",
    [
        {"state": "COMMENTED"},
        {"id": True},
        {"commit_id": "b" * 40},
        {"user": {"login": "other", "id": 33, "type": "Bot"}},
    ],
)
def test_submit_review_rejects_unverified_mutation(github, patch):
    client, paths, calls = github
    response = paths[f"{PULL}/reviews"].json() | {"state": "APPROVED"} | patch
    paths[f"{PULL}/reviews"] = httpx.Response(200, json=response)
    with pytest.raises(TechLeadError, match="BLOCKED.*reconcile"):
        asyncio.run(client.submit_review(42, HEAD, "APPROVE", "fixture"))
    assert sum(request.url.path.endswith("/reviews") for request in calls) == 1


@pytest.mark.parametrize("status", [403, 422, 502])
def test_submit_review_provider_error_no_retry(github, status):
    client, paths, calls = github
    paths[f"{PULL}/reviews"] = httpx.Response(status, text=GH_TOKEN)
    with pytest.raises(TechLeadError) as failure:
        asyncio.run(client.submit_review(42, HEAD, "REQUEST_CHANGES", "fixture"))
    assert GH_TOKEN not in str(failure.value)
    assert ("reconcile" in str(failure.value)) == (status == 502)
    assert sum(request.url.path.endswith("/reviews") for request in calls) == 1


@pytest.mark.parametrize("patch", [{"state": "closed"}, {"head": {"sha": "b" * 40}}])
def test_submit_review_stale_or_closed_pr(github, patch):
    client, paths, calls = github
    paths[PULL] = httpx.Response(200, json=paths[PULL].json() | patch)
    with pytest.raises(TechLeadError, match="HEAD changed"):
        asyncio.run(client.submit_review(42, HEAD, "APPROVE", "fixture"))
    assert all(not request.url.path.endswith("/reviews") for request in calls)


@pytest.mark.parametrize(
    "number,sha,body",
    [
        (0, HEAD, "x"),
        (42, "bad", "x"),
        (42, HEAD, " "),
        (42, HEAD, "x" * 2001),
        (42, HEAD, "\0"),
    ],
)
def test_submit_review_invalid_arguments(github, number, sha, body):
    client, _, calls = github
    with pytest.raises(TechLeadError):
        asyncio.run(client.submit_review(number, sha, "APPROVE", body))
    assert calls == []


def test_github_review_accepts_any_pr_in_fixed_repository(github):
    client, paths, calls = github
    pr_number = 84
    pull = f"/repos/{REPO}/pulls/{pr_number}"
    paths[pull] = httpx.Response(200, json=paths[PULL].json() | {"number": pr_number})
    paths[f"{pull}/reviews"] = paths[f"{PULL}/reviews"]

    asyncio.run(_comment_review(client, pr_number, HEAD, "fixture comment"))

    assert calls[-2].url.path == pull
    assert calls[-1].url.path == f"{pull}/reviews"
    assert json.loads(calls[-1].content)["event"] == "COMMENT"


@pytest.mark.parametrize(
    "path, patch, error",
    [
        ("/app", {"id": 12}, "App identity"),
        ("/app", {"permissions": {**PERMISSIONS, "contents": "write"}}, "permissions"),
        (f"/repos/{REPO}/installation", {"id": 23}, "installation identity"),
        (
            f"/repos/{REPO}/installation",
            {"suspended_at": "2026-01-01"},
            "installation identity",
        ),
        (
            "/app/installations/22/access_tokens",
            {"token": ""},
            "Invalid Tech Lead token",
        ),
        (
            "/app/installations/22/access_tokens",
            {"expires_at": "2023-11-01T00:00:00Z"},
            "expired",
        ),
        (
            "/app/installations/22/access_tokens",
            {"permissions": {"metadata": "read"}},
            "scope mismatch",
        ),
        (
            "/app/installations/22/access_tokens",
            {"repositories": [{"full_name": "another/repo"}]},
            "scope mismatch",
        ),
        ("/installation/repositories", {"total_count": 2}, "repository mismatch"),
        ("/users/fixture-techlead[bot]", {"type": "User"}, "bot identity"),
        ("/users/fixture-techlead[bot]", {"id": 34}, "bot identity"),
    ],
)
def test_github_fails_closed_before_review(github, path, patch, error):
    client, paths, calls = github
    original = paths[path]
    paths[path] = httpx.Response(original.status_code, json=original.json() | patch)
    with pytest.raises(TechLeadError, match=error):
        asyncio.run(_comment_review(client, 42, HEAD, "fixture comment"))
    assert all(not request.url.path.endswith("/reviews") for request in calls)


@pytest.mark.parametrize(
    "patch, error",
    [
        ({"head": {"sha": "b" * 40}}, "HEAD changed"),
        ({"state": "closed"}, "HEAD changed"),
        ({"base": {"repo": {"full_name": "unapproved/repo"}}}, "Unexpected GitHub"),
    ],
)
def test_invalid_or_stale_pr_prevents_write(github, patch, error):
    client, paths, calls = github
    paths[PULL] = httpx.Response(200, json=paths[PULL].json() | patch)
    with pytest.raises(TechLeadError, match=error):
        asyncio.run(_comment_review(client, 42, HEAD, "fixture comment"))
    assert calls[-1].url.path == PULL


@pytest.mark.parametrize(
    "number, sha, body",
    [
        (0, HEAD, "x"),
        (-1, HEAD, "x"),
        (2**63, HEAD, "x"),
        (True, HEAD, "x"),
        ("42", HEAD, "x"),
        (42, "main", "x"),
        (42, HEAD, " "),
        (42, HEAD, "x" * 2001),
        (42, HEAD, "\0"),
    ],
)
def test_invalid_review_arguments_never_contact_provider(github, number, sha, body):
    client, _, calls = github
    with pytest.raises(TechLeadError):
        asyncio.run(_comment_review(client, number, sha, body))
    assert calls == []


@pytest.fixture
def notion(tmp_path):
    secret = tmp_path / "notion"
    secret.write_text(NOTION_TOKEN, encoding="ascii")
    config = TechLeadNotionConfig(BOT_ID, secret)
    user = {
        "object": "user",
        "id": BOT_ID,
        "type": "bot",
        "bot": {"owner": {"type": "workspace"}},
    }
    text = [{"plain_text": "Example task"}]
    paths = {
        "/v1/users/me": httpx.Response(200, json=user),
        f"/v1/pages/{PAGE}": httpx.Response(
            200,
            json={
                "object": "page",
                "id": PAGE,
                "properties": {"Name": {"type": "title", "title": text}},
            },
        ),
        f"/v1/blocks/{PAGE}/children": httpx.Response(
            200,
            json={
                "object": "list",
                "has_more": True,
                "next_cursor": "discard",
                "results": [
                    {
                        "type": "paragraph",
                        "has_children": False,
                        "paragraph": {
                            "rich_text": [{"plain_text": NOTION_TOKEN + " test"}]
                        },
                    }
                ],
            },
        ),
        "/v1/comments": httpx.Response(
            200,
            json={
                "object": "comment",
                "id": COMMENT,
                "created_by": {"object": "user", "id": BOT_ID},
                "parent": {"type": "page_id", "page_id": PAGE},
            },
        ),
    }
    calls = []

    async def handle(request):
        assert request.url.scheme == "https" and request.url.host == "api.notion.com"
        assert request.headers["Authorization"] == f"Bearer {NOTION_TOKEN}"
        calls.append(request)
        response = paths[request.url.path]
        if isinstance(response, Exception):
            raise response
        return response

    client = TechLeadNotion(config, transport=httpx.MockTransport(handle))
    return client, paths, calls


def test_notion_identity_and_task_projection(notion):
    client, _, calls = notion
    assert asdict(asyncio.run(client.identity())) == {"id": BOT_ID, "type": "bot"}
    task = asdict(asyncio.run(client.get_task(PAGE.replace("-", "").upper())))
    task["blocks"] = list(task["blocks"])
    assert task == {
        "id": PAGE,
        "title": "Example task",
        "truncated": True,
        "blocks": [{"type": "paragraph", "text": "[redacted] test"}],
    }
    assert dict(calls[-1].url.params) == {"page_size": "20"}
    assert len(calls) == 4


def test_notion_comment_returns_bound_author_and_parent(notion):
    client, _, calls = notion
    assert asdict(asyncio.run(client.comment(PAGE, "test comment"))) == {
        "id": COMMENT,
        "page_id": PAGE,
        "author_id": BOT_ID,
    }
    assert [request.method for request in calls] == ["GET", "POST"]
    assert json.loads(calls[-1].content) == {
        "parent": {"page_id": PAGE},
        "rich_text": [{"type": "text", "text": {"content": "test comment"}}],
    }


def test_notion_access_uses_native_connection_permissions(notion):
    client, paths, calls = notion
    paths[f"/v1/pages/{OTHER}"] = httpx.Response(
        200,
        json={
            "object": "page",
            "id": OTHER,
            "properties": {"Name": {"type": "title", "title": []}},
        },
    )
    paths[f"/v1/blocks/{OTHER}/children"] = httpx.Response(
        200, json={"object": "list", "has_more": False, "results": []}
    )
    paths["/v1/comments"] = httpx.Response(
        200,
        json={
            "object": "comment",
            "id": COMMENT,
            "created_by": {"object": "user", "id": BOT_ID},
            "parent": {"type": "page_id", "page_id": OTHER},
        },
    )

    assert asyncio.run(client.get_task(OTHER)).id == OTHER
    assert asyncio.run(client.comment(OTHER, "test comment")).page_id == OTHER
    assert calls[-1].url.path == "/v1/comments"


@pytest.mark.parametrize("operation", ["get_task", "comment"])
def test_notion_denies_pages_not_shared_with_integration(notion, operation):
    client, paths, calls = notion
    denied_path = f"/v1/pages/{OTHER}" if operation == "get_task" else "/v1/comments"
    paths[denied_path] = httpx.Response(404, text="not found")

    with pytest.raises(TechLeadError, match="HTTP 404"):
        if operation == "get_task":
            asyncio.run(client.get_task(OTHER))
        else:
            asyncio.run(client.comment(OTHER, "test comment"))

    assert calls[-1].url.path == denied_path


@pytest.mark.parametrize(
    "patch", [{"id": OTHER}, {"type": "person"}, {"bot": {"owner": None}}]
)
def test_wrong_notion_identity_prevents_comment(notion, patch):
    client, paths, calls = notion
    paths["/v1/users/me"] = httpx.Response(
        200, json=paths["/v1/users/me"].json() | patch
    )
    with pytest.raises(TechLeadError, match="bot identity mismatch"):
        asyncio.run(client.comment(PAGE, "x"))
    assert [call.url.path for call in calls] == ["/v1/users/me"]


def test_notion_input_and_secret_checks_precede_io(notion, tmp_path):
    client, _, calls = notion
    for page_id in ("https://notion.so/" + PAGE, "z" * 32):
        with pytest.raises(TechLeadError, match="Invalid Notion page ID"):
            asyncio.run(client.get_task(page_id))
    with pytest.raises(TechLeadError, match="Invalid Notion page ID"):
        asyncio.run(client.comment("invalid", "x"))
    with pytest.raises(TechLeadError, match="body"):
        asyncio.run(client.comment(PAGE, ""))
    with pytest.raises(TechLeadError, match="secret file"):
        asyncio.run(
            TechLeadNotion(
                replace(client.config, token_file=tmp_path / "missing"),
                transport=client.transport,
            ).identity()
        )
    client.config.token_file.write_bytes(b"")
    with pytest.raises(TechLeadError, match="secret file"):
        asyncio.run(client.identity())
    assert calls == []


@pytest.mark.parametrize(
    "response, message",
    [
        (
            httpx.Response(302, headers={"Location": "https://another.example"}),
            "HTTP 302",
        ),
        (httpx.Response(401, text=NOTION_TOKEN), "HTTP 401"),
        (httpx.Response(429, text=NOTION_TOKEN), "HTTP 429"),
        (httpx.Response(503, text=NOTION_TOKEN), "HTTP 503"),
        (httpx.ReadTimeout(NOTION_TOKEN), "unavailable or invalid"),
        (httpx.Response(200, content=b"x" * 256_001), "unavailable or invalid"),
        (
            httpx.Response(
                200,
                headers={"Content-Encoding": "gzip"},
                stream=httpx.ByteStream(b"{}"),
            ),
            "unavailable or invalid",
        ),
    ],
)
def test_transport_rejects_and_sanitizes_failures(notion, response, message):
    client, paths, calls = notion
    paths["/v1/users/me"] = response
    with pytest.raises(TechLeadError, match=message) as failure:
        asyncio.run(client.identity())
    assert NOTION_TOKEN not in str(failure.value)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "response",
    [
        httpx.ReadTimeout(NOTION_TOKEN),
        httpx.Response(503, text=NOTION_TOKEN),
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json={"id": COMMENT, "created_by": {"id": OTHER}}),
    ],
)
def test_uncertain_notion_write_requires_reconciliation_without_retry(notion, response):
    client, paths, calls = notion
    paths["/v1/comments"] = response
    with pytest.raises(TechLeadError, match="BLOCKED.*reconcile") as failure:
        asyncio.run(client.comment(PAGE, "fixture"))
    assert NOTION_TOKEN not in str(failure.value)
    assert [request.method for request in calls] == ["GET", "POST"]


def test_uncertain_github_review_requires_reconciliation_without_retry(github):
    client, paths, calls = github
    paths[f"{PULL}/reviews"] = httpx.Response(502, text=GH_TOKEN)
    with pytest.raises(TechLeadError, match="BLOCKED.*reconcile") as failure:
        asyncio.run(_comment_review(client, 42, HEAD, "fixture"))
    assert GH_TOKEN not in str(failure.value)
    assert [request.url.path for request in calls].count(f"{PULL}/reviews") == 1


def test_verified_scope_can_call_notion_tool(auth_env, monkeypatch, notion):
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

    client, _, calls = notion
    monkeypatch.setenv("TECHLEAD_NOTION_BOT_ID", BOT_ID)
    monkeypatch.setenv("TECHLEAD_NOTION_TOKEN_FILE", str(client.config.token_file))
    monkeypatch.setattr(
        "agent_workflow.composition.techlead_deps.TechLeadNotion",
        lambda config: TechLeadNotion(config, transport=client.transport),
    )
    server = _server()
    assert calls == []

    async def exercise():
        verified = AccessToken(
            token="synthetic",
            client_id="test",
            scopes=["wfc:workflow", "wfc:techlead"],
            subject="auth0|test",
        )
        reset = auth_context_var.set(AuthenticatedUser(verified))
        try:
            output = await server.call_tool("tl_notion_identity", {})
            assert json.loads(output[0].text) == {"id": BOT_ID, "type": "bot"}
        finally:
            auth_context_var.reset(reset)

    asyncio.run(exercise())
    assert [request.url.path for request in calls] == ["/v1/users/me"]


def test_auth0_scope_discovery_and_authentication(auth_env, monkeypatch, tmp_path):
    import time

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from mcp.client.auth.utils import (
        extract_resource_metadata_from_www_auth,
        extract_scope_from_www_auth,
        get_client_metadata_scopes,
    )
    from mcp.shared.auth import ProtectedResourceMetadata
    from starlette.testclient import TestClient

    from agent_workflow.interfaces.mcp.auth0_oauth import Auth0TokenVerifier

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    scope = "wfc:workflow"
    both_scopes = "wfc:workflow wfc:techlead"
    resource = "https://test.example.org/mcp"
    issuer = "https://example.us.auth0.com/"
    metadata_url = "https://test.example.org/.well-known/oauth-protected-resource/mcp"
    now = int(time.time())
    upstream_calls = []

    async def fake_jwks(self):
        return {"fixture": key.public_key()}

    class FakeNotion:
        def __init__(self, config):
            upstream_calls.append(config.bot_id)

        async def identity(self):
            return NotionIdentity(BOT_ID, "bot")

    monkeypatch.setattr(Auth0TokenVerifier, "_fetch_jwks", fake_jwks)
    monkeypatch.setattr(
        "agent_workflow.composition.techlead_deps.TechLeadNotion", FakeNotion
    )
    monkeypatch.setenv("TECHLEAD_NOTION_BOT_ID", BOT_ID)
    monkeypatch.setenv("TECHLEAD_NOTION_TOKEN_FILE", str(tmp_path / "unused"))

    def token(**overrides):
        claims = {
            "iss": issuer,
            "aud": resource,
            "sub": "auth0|test",
            "azp": "https://chatgpt.com/oauth/client.json",
            "scope": scope,
            "iat": now,
            "exp": now + 300,
        }
        return jwt.encode(
            claims | overrides, key, algorithm="RS256", headers={"kid": "fixture"}
        )

    item = ReviewQueueItem("fixture", "Fixture", REPO, "task/test", HEAD, "medium", 1)

    def list_queue(requested_effort):
        assert requested_effort == "medium"
        return (item,)

    server = _server(lambda: nullcontext(SimpleNamespace(execute=list_queue)))
    assert server.settings.auth.required_scopes == [scope]
    server.settings.json_response = True
    server.settings.stateless_http = True

    with TestClient(
        server.streamable_http_app(), base_url="https://test.example.org"
    ) as client:

        def rpc(method, access_token=None, params=None):
            headers = {
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-11-25",
            }
            if access_token:
                headers["Authorization"] = f"Bearer {access_token}"
            return client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": method,
                    "params": params or {},
                },
            )

        challenge = rpc("tools/list")
        assert challenge.status_code == 401
        assert extract_resource_metadata_from_www_auth(challenge) == metadata_url
        response = client.get(metadata_url)
        assert response.status_code == 200
        metadata = ProtectedResourceMetadata.model_validate(response.json())
        assert str(metadata.resource) == resource
        assert [str(url) for url in metadata.authorization_servers] == [issuer]
        assert metadata.scopes_supported == both_scopes.split()
        assert (
            get_client_metadata_scopes(extract_scope_from_www_auth(challenge), metadata)
            == both_scopes
        )

        for claims in (
            {"scope": "wfc:techlead"},
            {"sub": "auth0|different", "scope": both_scopes},
            {"aud": "https://wrong.example.org/mcp", "scope": both_scopes},
            {"azp": "different-client", "scope": both_scopes},
            {"iss": "https://wrong.example.org/", "scope": both_scopes},
            {"exp": now - 60, "scope": both_scopes},
        ):
            assert rpc("tools/list", token(**claims)).status_code == 401

        workflow_only = token()
        tools = rpc("tools/list", workflow_only)
        assert tools.status_code == 200
        assert {
            tool["name"] for tool in tools.json()["result"]["tools"]
        } == LEGACY | NEW.keys()
        for tool in tools.json()["result"]["tools"]:
            if tool["name"] in NEW:
                assert tool["_meta"]["securitySchemes"] == [
                    {"type": "oauth2", "scopes": both_scopes.split()}
                ]
            else:
                assert "_meta" not in tool
        ping_result = rpc("tools/call", workflow_only, {"name": "ping"}).json()[
            "result"
        ]
        assert ping_result["content"][0]["text"] == "pong"
        queue = rpc(
            "tools/call",
            workflow_only,
            {"name": "list_review_queue", "arguments": {"requested_effort": "medium"}},
        ).json()["result"]
        assert not queue.get("isError")
        assert json.loads(queue["content"][0]["text"]) == {
            "tasks": [asdict(item)],
        }
        denied = rpc(
            "tools/call", workflow_only, {"name": "tl_notion_identity"}
        ).json()["result"]
        assert denied["isError"]
        assert "Tech Lead OAuth authorization required" in denied["content"][0]["text"]
        challenge = denied["_meta"]["mcp/www_authenticate"]
        assert len(challenge) == 1
        assert 'error="insufficient_scope"' in challenge[0]
        assert f'resource_metadata="{metadata_url}"' in challenge[0]
        assert f'scope="{both_scopes}"' in challenge[0]
        assert upstream_calls == []

        accepted = rpc(
            "tools/call", token(scope=both_scopes), {"name": "tl_notion_identity"}
        ).json()["result"]
        assert not accepted.get("isError")
        assert json.loads(accepted["content"][0]["text"]) == {
            "id": BOT_ID,
            "type": "bot",
        }
        assert upstream_calls == [BOT_ID]


def test_bearer_mode_has_nine_tools_and_no_oauth_discovery(auth_env, monkeypatch):
    from starlette.testclient import TestClient

    monkeypatch.setenv("WFC_AUTH_MODE", "bearer")
    legacy = _server()
    assert {tool.name for tool in asyncio.run(legacy.list_tools())} == LEGACY
    with TestClient(legacy.streamable_http_app()) as client:
        assert (
            client.get("/.well-known/oauth-protected-resource/mcp").status_code == 404
        )


def test_workflow_scope_setting_still_requires_one_value(auth_env, monkeypatch):
    monkeypatch.setenv("WFC_AUTH0_SCOPE", "wfc:workflow wfc:techlead")
    with pytest.raises(ValueError, match="must be a single OAuth permission"):
        _server()


@pytest.mark.parametrize("repository", [REPO, "builacviet/agent-dev-commander"])
def test_selected_repository_end_to_end(github, monkeypatch, repository):
    client, paths, calls = github
    monkeypatch.setattr(
        "agent_workflow.infrastructure.techlead.github.read_secret",
        lambda *_: b"synthetic PEM fixture",
    )
    client = TechLeadGitHub(
        client.config,
        repository,
        transport=client.transport,
        signer=client.signer,
        clock=client.clock,
    )
    for path in list(paths):
        response = paths.pop(path)
        payload = json.loads(response.content.decode().replace(REPO, repository))
        paths[path.replace(REPO, repository)] = httpx.Response(
            response.status_code, json=payload
        )
    assert asyncio.run(client.identity()).type == "Bot"
    assert asyncio.run(client.get_pr(42)).repository == repository
    assert asyncio.run(_comment_review(client, 42, HEAD, "fixture"))["url"].startswith(
        f"https://github.com/{repository}/pull/42"
    )
    assert json.loads(
        next(c.content for c in calls if c.url.path.endswith("access_tokens"))
    ) == {"repositories": [repository.split("/")[1]], "permissions": PERMISSIONS}


@pytest.mark.parametrize("repository", [REPO, "builacviet/agent-dev-commander"])
def test_repository_validator_accepts_only_exact_allowed_names(repository):
    assert validate_github_repository(repository) == repository


@pytest.mark.parametrize(
    "repository",
    ["unapproved/repo", "", " ", REPO.upper(), REPO + " ", " " + REPO, REPO + "/"],
)
def test_invalid_repository_fails_before_configuration_or_provider(
    monkeypatch, repository
):
    def forbidden(*args, **kwargs):
        pytest.fail("credential configuration accessed")

    monkeypatch.setattr(AppConfig, "techlead_github", forbidden)
    with pytest.raises(ValueError, match="Invalid Tech Lead GitHub repository"):
        validate_github_repository(repository)
    with pytest.raises(ValueError, match="Invalid Tech Lead GitHub repository"):
        techlead_github_provider(repository)
    with pytest.raises(ValueError, match="Invalid Tech Lead GitHub repository"):
        TechLeadGitHub(None, repository)


@pytest.mark.parametrize("endpoint", ["issued", "accessible", "pr"])
def test_commander_rejects_cross_repository_metadata(github, monkeypatch, endpoint):
    client, paths, calls = github
    monkeypatch.setattr(
        "agent_workflow.infrastructure.techlead.github.read_secret",
        lambda *_: b"synthetic PEM fixture",
    )
    repository = "builacviet/agent-dev-commander"
    client = TechLeadGitHub(
        client.config,
        repository,
        transport=client.transport,
        signer=client.signer,
        clock=client.clock,
    )
    for path in list(paths):
        response = paths.pop(path)
        payload = json.loads(response.content.decode().replace(REPO, repository))
        paths[path.replace(REPO, repository)] = httpx.Response(
            response.status_code, json=payload
        )
    path = {
        "issued": "/app/installations/22/access_tokens",
        "accessible": "/installation/repositories",
        "pr": f"/repos/{repository}/pulls/42",
    }[endpoint]
    response = paths[path]
    paths[path] = httpx.Response(
        response.status_code,
        content=response.content.replace(repository.encode(), REPO.encode()),
    )
    with pytest.raises(TechLeadError):
        asyncio.run(_comment_review(client, 42, HEAD, "fixture"))
    assert all(not call.url.path.endswith("/reviews") for call in calls)


@pytest.mark.parametrize(
    "tool", [name for name in NEW if name.startswith("tl_github_")]
)
def test_github_tools_select_repository_and_reject_invalid(auth_env, tool):
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

    seen = []

    from agent_workflow.application.techlead.dtos import (
        GitHubIdentity,
        GitHubPullRequest,
        GitHubReview,
    )
    from agent_workflow.application.techlead.use_cases.get_github_pr import (
        GetGitHubPRUseCase,
    )
    from agent_workflow.application.techlead.use_cases.submit_github_review import (
        SubmitGitHubReviewUseCase,
    )
    from agent_workflow.application.techlead.use_cases.verify_github_identity import (
        VerifyGitHubIdentityUseCase,
    )

    class FakeGitHub:
        async def identity(self):
            return GitHubIdentity(1, "bot", 2, "bot", 3, "Bot")

        async def get_pr(self, number):
            return GitHubPullRequest(REPO, number, HEAD, "open", False, "url")

        async def submit_review(self, number, sha, event, body):
            return GitHubReview(1, sha, "bot", "url", "COMMENTED")

    def provider(repository):
        seen.append(repository)
        port = FakeGitHub()
        return (
            VerifyGitHubIdentityUseCase(port),
            GetGitHubPRUseCase(port),
            SubmitGitHubReviewUseCase(port),
        )

    server = _server(github_provider=provider)
    token = AccessToken(
        token="synthetic",
        client_id="test",
        scopes=["wfc:workflow", "wfc:techlead"],
        subject="auth0|test",
    )

    async def exercise():
        reset = auth_context_var.set(AuthenticatedUser(token))
        try:
            for repository in (None, REPO, "builacviet/agent-dev-commander"):
                args = dict(NEW[tool])
                if repository is not None:
                    args["repository"] = repository
                await server.call_tool(tool, args)
            with pytest.raises(ToolError):
                await server.call_tool(
                    tool, dict(NEW[tool], repository="unapproved/repo")
                )
        finally:
            auth_context_var.reset(reset)

    asyncio.run(exercise())
    assert seen == [REPO, REPO, "builacviet/agent-dev-commander"]


def test_review_tools_share_use_case_and_preserve_wire_shape(auth_env):
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

    from agent_workflow.application.techlead.dtos import GitHubReview
    from agent_workflow.application.techlead.use_cases.submit_github_review import (
        SubmitGitHubReviewUseCase,
    )

    calls = []

    class FakeGitHub:
        async def submit_review(self, number, sha, event, body):
            calls.append((number, sha, event, body))
            return GitHubReview(50, sha, "bot", "url", "COMMENTED")

    def provider(repository):
        return (None, None, SubmitGitHubReviewUseCase(FakeGitHub()))

    server = _server(github_provider=provider)
    token = AccessToken(
        token="synthetic",
        client_id="test",
        scopes=["wfc:workflow", "wfc:techlead"],
        subject="auth0|test",
    )

    async def exercise():
        reset = auth_context_var.set(AuthenticatedUser(token))
        try:
            args = {"pr_number": 42, "expected_head_sha": HEAD, "body": "fixture"}
            legacy = await server.call_tool("tl_github_comment_review", args)
            native = await server.call_tool(
                "tl_github_submit_review", dict(args, event="COMMENT")
            )
            return json.loads(legacy[0].text), json.loads(native[0].text)
        finally:
            auth_context_var.reset(reset)

    legacy, native = asyncio.run(exercise())
    assert legacy == {"id": 50, "commit_id": HEAD, "author": "bot", "url": "url"}
    assert native == {**legacy, "state": "COMMENTED"}
    assert calls == [(42, HEAD, "COMMENT", "fixture")] * 2


@pytest.mark.parametrize("repository", [REPO, "builacviet/agent-dev-commander"])
def test_all_techlead_tool_success_wire_projections(auth_env, repository):
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

    from agent_workflow.application.techlead.dtos import (
        GitHubIdentity,
        GitHubPullRequest,
        GitHubReview,
        NotionBlock,
        NotionComment,
        NotionTask,
    )
    from agent_workflow.application.techlead.use_cases.comment_notion_task import (
        CommentNotionTaskUseCase,
    )
    from agent_workflow.application.techlead.use_cases.get_github_pr import (
        GetGitHubPRUseCase,
    )
    from agent_workflow.application.techlead.use_cases.get_notion_task import (
        GetNotionTaskUseCase,
    )
    from agent_workflow.application.techlead.use_cases.submit_github_review import (
        SubmitGitHubReviewUseCase,
    )
    from agent_workflow.application.techlead.use_cases.verify_github_identity import (
        VerifyGitHubIdentityUseCase,
    )
    from agent_workflow.application.techlead.use_cases.verify_notion_identity import (
        VerifyNotionIdentityUseCase,
    )

    class GitHubPort:
        def __init__(self, repo):
            self.repo = repo

        async def identity(self):
            return GitHubIdentity(11, "app", 22, "bot", 33, "Bot")

        async def get_pr(self, number):
            return GitHubPullRequest(
                self.repo,
                number,
                HEAD,
                "open",
                True,
                f"https://github.com/{self.repo}/pull/{number}",
            )

        async def submit_review(self, number, sha, event, body):
            assert (number, sha, body) == (42, HEAD, "x")
            state = {"COMMENT": "COMMENTED", "APPROVE": "APPROVED"}[event]
            return GitHubReview(50, sha, "bot", "review-url", state)

    class NotionPort:
        async def identity(self):
            return NotionIdentity(BOT_ID, "bot")

        async def get_task(self, page_id):
            assert page_id == PAGE
            return NotionTask(PAGE, "Task", (NotionBlock("paragraph", "Text"),), True)

        async def comment(self, page_id, body):
            assert (page_id, body) == (PAGE, "x")
            return NotionComment(COMMENT, PAGE, BOT_ID)

    def github_provider(repo):
        port = GitHubPort(repo)
        return (
            VerifyGitHubIdentityUseCase(port),
            GetGitHubPRUseCase(port),
            SubmitGitHubReviewUseCase(port),
        )

    def notion_provider():
        port = NotionPort()
        return (
            VerifyNotionIdentityUseCase(port),
            GetNotionTaskUseCase(port),
            CommentNotionTaskUseCase(port),
        )

    def backlog_provider():
        from agent_workflow.application.techlead.dtos import (
            ApprovalSnapshot,
            ApprovedIntent,
            TaskWriteResult,
        )

        created = TaskWriteResult(
            task_id="LEAN-03",
            page_id=PAGE,
            url="https://www.notion.so/test",
            status="Backlog",
            owner_gate="Pending",
            revision="0" * 64,
            created=True,
            changed=True,
            duplicate=False,
            dispatch=None,
        )
        updated = replace(created, status="In Progress", created=False)
        snapshot = ApprovalSnapshot(
            task="LEAN-03",
            page=PAGE,
            revision="0" * 64,
            base=HEAD,
            approved_intent=ApprovedIntent(
                task="LEAN-03",
                repository="builacviet/agent-dev-commander",
                base=HEAD,
                branch="codex/lean-03",
                model="gpt-5.4",
                effort="medium",
                network="false",
                reviewer="auto_review",
                operation="start",
            ),
            approved_blocks=(),
        )

        async def _ret(value):
            return value

        return (
            SimpleNamespace(execute=lambda _cmd: _ret(created)),
            SimpleNamespace(execute=lambda _cmd: _ret(updated)),
            SimpleNamespace(execute=lambda _cmd: _ret(snapshot)),
        )

    server = _server(
        github_provider=github_provider,
        notion_provider=notion_provider,
        backlog_provider=backlog_provider,
    )
    token = AccessToken(
        token="synthetic",
        client_id="test",
        scopes=["wfc:workflow", "wfc:techlead"],
        subject="auth0|test",
    )

    async def exercise():
        reset = auth_context_var.set(AuthenticatedUser(token))
        try:
            outputs = {}
            for name, arguments in NEW.items():
                args = dict(arguments)
                if name.startswith("tl_github_"):
                    args["repository"] = repository
                result = await server.call_tool(name, args)
                outputs[name] = json.loads(result[0].text)
            return outputs
        finally:
            auth_context_var.reset(reset)

    outputs = asyncio.run(exercise())
    assert outputs["tl_github_identity"] == {
        "app_id": 11,
        "app_slug": "app",
        "installation_id": 22,
        "login": "bot",
        "id": 33,
        "type": "Bot",
    }
    assert outputs["tl_github_get_pr"] == {
        "repository": repository,
        "number": 42,
        "head_sha": HEAD,
        "state": "open",
        "draft": True,
        "url": f"https://github.com/{repository}/pull/42",
    }
    review = {"id": 50, "commit_id": HEAD, "author": "bot", "url": "review-url"}
    assert outputs["tl_github_comment_review"] == review
    assert outputs["tl_github_submit_review"] == {**review, "state": "APPROVED"}
    assert outputs["tl_notion_identity"] == {"id": BOT_ID, "type": "bot"}
    assert outputs["tl_notion_get_task"] == {
        "id": PAGE,
        "title": "Task",
        "blocks": [{"type": "paragraph", "text": "Text"}],
        "truncated": True,
    }
    assert outputs["tl_notion_comment"] == {
        "id": COMMENT,
        "page_id": PAGE,
        "author_id": BOT_ID,
    }
    assert outputs["tl_notion_create_task"]["created"] is True
    assert outputs["tl_notion_update_task"]["status"] == "In Progress"
    assert outputs["tl_notion_approval_snapshot"]["approved_blocks"] == []
