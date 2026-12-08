
# Tech Lead MCP integrations

The existing FastMCP server registers ten additional tools in Auth0 mode. Its
protected-resource metadata advertises the configured workflow scope and
`wfc:techlead`. Keep `WFC_AUTH0_SCOPE` set to a single workflow permission,
normally `wfc:workflow`. A workflow-only access token still works for the nine
legacy tools. The Tech Lead tools require both scopes in the signed access
token's `scope` claim. Bearer and anonymous modes expose the original nine tools.

Grant both permissions to the authorized subject and existing ChatGPT client
for the same Auth0 MCP audience. After deploying this change, reconnect the
ChatGPT MCP connection to start a fresh OAuth authorization flow. A cached
workflow-only grant may still serve legacy calls. During the separately
authorized E2E check, verify that the fresh access token includes both scopes
without copying or logging the token. A permission grant in the Auth0 console
alone does not verify what the client requested or what Auth0 issued.

Each integration loads its own settings after the Auth0 check. Unset or invalid
settings disable calls for that integration. Store each credential in a
server-readable, read-only secret mount outside every Git checkout. Limit
filesystem access to the MCP service account.

## GitHub App

Use a new dedicated Tech Lead App and installation for
`builacviet/agent-workflow` and `builacviet/agent-dev-commander`. Grant repository **Metadata: read** and **Pull
requests: write** only. Install it only on the approved repositories. Keep the App and its
key separate from the Controller, Coder Worker, and Owner connections.

| Setting | Value |
| --- | --- |
| `TECHLEAD_GITHUB_APP_ID` | Numeric GitHub App ID |
| `TECHLEAD_GITHUB_INSTALLATION_ID` | Numeric installation ID shared by the approved repositories |
| `TECHLEAD_GITHUB_APP_SLUG` | App slug without the `[bot]` suffix |
| `TECHLEAD_GITHUB_BOT_ID` | Numeric ID of the App's bot user |
| `TECHLEAD_GITHUB_KEY_FILE` | Absolute path to the mounted App PEM |

All four GitHub tools accept `repository`, restricted to the two names above;
its default is `builacviet/agent-workflow` for existing callers. Automation must
explicitly supply the repository, PR number and exact HEAD when reading and
reviewing. Each invocation requests and verifies a token scoped to that one
repository; it never requests a broad installation token.

`tl_github_identity` checks the App, installation, scoped token and associated
bot account. `tl_github_get_pr(pr_number)` returns minimal PR metadata and
HEAD. `tl_github_comment_review(pr_number, expected_head_sha, body)` accepts
any open PR in the selected repository, re-reads it, and submits only a `COMMENT`
review if its current HEAD exactly matches the expected SHA. A concurrent push
after the HEAD read can make the review outdated. The review remains pinned to
the requested commit. GitHub repository access and the App's existing
repository-scoped permissions remain the authorization boundary.

`tl_github_submit_review(pr_number, expected_head_sha, event, body)` uses the
same checks and accepts only `COMMENT`, `APPROVE`, or `REQUEST_CHANGES`.
It returns the verified review ID, commit, author, URL and native state
(`COMMENTED`, `APPROVED`, or `CHANGES_REQUESTED`, respectively). All events,
including `APPROVE`, require a nonblank body of 1–2,000 characters under the
existing comment body validation contract. An unverified mutation requires
reconciliation before retrying; the tool does not retry automatically.

## Notion integration

Use a dedicated internal workspace integration. Grant **Read content** and
**Insert comments** capabilities, and connect only the pages that this bot
needs to access. When `TECHLEAD_NOTION_BACKLOG_DATABASE_ID` is configured for
backlog task creation/updates, also grant **Insert content** and **Update
content** on that backlog database. Notion's native connection permissions
determine which pages can be read, commented on or updated. Use a token mount
unique to this bot.

| Setting | Value |
| --- | --- |
| `TECHLEAD_NOTION_BOT_ID` | Exact bot user UUID reported by `/v1/users/me` |
| `TECHLEAD_NOTION_TOKEN_FILE` | Absolute path to the mounted integration token |
| `TECHLEAD_NOTION_BACKLOG_DATABASE_ID` | Optional fixed Notion backlog database UUID for task create/update and snapshot tools |

`tl_notion_identity` checks the workspace bot against the configured UUID.
`tl_notion_get_task(page_id)` returns a title and text from up to 20 top-level
blocks and marks clipped or omitted content. `tl_notion_comment(page_id, body)`
adds a page-level comment if the page is accessible to the integration. Both
tools validate UUIDs; Notion enforces connection access and inaccessible pages
fail closed. Comment bodies must contain 1–2,000 characters.

## Backlog writes, approval snapshots and Commander dispatch

When `TECHLEAD_NOTION_BACKLOG_DATABASE_ID` is configured, three additional
dual-scope Auth0 tools operate strictly inside that fixed backlog database:

- `tl_notion_create_task(request)` creates a task page with `Owner Gate = Pending`
  and uses `task_id` as the idempotency key so retries do not create duplicates.
- `tl_notion_update_task(request)` updates selected properties and/or replaces
  top-level contract blocks under optimistic `expected_revision` concurrency,
  preserving unrelated fields and `child_page` history blocks. Any contract
  rewrite sets `Owner Gate = Pending` before modifying content so stale
  approvals cannot be reused.
- `tl_notion_approval_snapshot(request)` verifies an explicit Owner-approved
  `approved_revision` digest against the complete canonical contract block tree
  (compatible with Commander LEAN-01/02) and emits the deterministic
  `ApprovalSnapshot` JSON document without writing or dispatching.

Optional dispatch on `tl_notion_create_task` and `tl_notion_update_task` is off
by default (`dispatch = null`) and requires explicit Owner-approved intent
matching the live `Approved` + `In Progress` contract. Because no trusted
cross-container MCP-to-Commander transport is activated yet, the default
`UnactivatedCommanderDispatch` adapter returns `status = "unavailable"` without
shell execution, Docker socket access or credential forwarding. Live dispatch
activation remains a separate deployment decision.

## Manual DEVELOPMENT identity references

The following nonsecret identifiers are historical verification evidence, not credentials, access grants or proof of current identity:

- Dedicated TL GitHub bot `wf-teamlead[bot]`, numeric bot ID `356641672`, and TL Notion bot `416f9201-4abd-81fe-89a8-00271ffec7fb`: verified 2026-12-03.
- AW Coder Notion bot `416f9201-4abd-81be-9dff-00276707fc9e`: verified during PERF-02. Coder GitHub identity is verified using the configured [github-coder skill](https://github.com/builacviet/codex-skills).

Verify the actual actor and repository/page permission at use; follow the governing role instructions. Owner-connected documentation publication requires explicit Owner approval and actual actor attribution; it is not independent review.

The historical Owner-approved diagnostic exception of 2026-11-16 is retained in the [Notion decision record](https://app.notion.com/p/418f92014abd815facdfd7642941e019). It does not grant general sandbox or network access. Any applicable narrow diagnostic authorization must be recorded in the current task and accepted by the supported native approval mechanism. A denial is binding; no retry, credential substitution, widened privilege or alternate execution. A timeout, OAuth warning or unavailable connector alone does not establish invalid Coder credentials.

## Separately authorized end-to-end verification

After the Owner merges and separately authorizes a test under
[OPS-TL-ID-01](https://app.notion.com/p/418f92014abd815c961de5bda67b7536):

1. Verify both identity tools and read an approved test PR and shared task page.
   Confirm that a workflow-only OAuth token fails the Tech Lead scope check.
2. Use an Owner-designated open test PR and connected Notion test page. Submit
   a single review pinned to the just-read HEAD and a single page comment with
   known test text.
3. Re-read the two artifacts independently. Confirm the actual GitHub App
   bot login, numeric ID, review state and commit, and the Notion comment's
   recorded creator bot ID. Record links and actor evidence in the parent task.
4. If a write returns `BLOCKED`, inspect the destination for the intended
   artifact and verify its author before considering another attempt. The
   server sends each POST at most once per call.

Provider references: [GitHub App tokens](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app),
[GitHub PR reviews](https://docs.github.com/en/rest/pulls/reviews?apiVersion=2022-11-28#create-a-review-for-a-pull-request),
[Notion bot identity](https://developers.notion.com/reference/get-self), and
[Notion comments](https://developers.notion.com/reference/create-a-comment).

## Owner local activation

The checked-in `compose.yaml` leaves both Tech Lead mounts commented. Default
startup and CI therefore need neither `TECHLEAD_SECRETS_DIR` nor TL secrets.
Compose v5.6.0 cannot conditionally omit individual mounts; activation is an
intentional local edit in this same file, not an overlay or another service.

After merge and separate deployment authorization, the Owner:

1. Keeps these operator-managed files outside every checkout/build context:
   `D:\WORK\secrets\agent-workflow\wf-teamlead.pem` and
   `D:\WORK\secrets\agent-workflow\notion-tl.token`.
   Never print their contents, copy them into an image, or commit them.
2. Sets the interpolation input in the host PowerShell session:
   `$env:TECHLEAD_SECRETS_DIR = 'D:/WORK/secrets/agent-workflow'`.
   An ignored root `.env` may instead contain
   `TECHLEAD_SECRETS_DIR=D:/WORK/secrets/agent-workflow`.
   The service `env_file` does not supply Compose interpolation variables.
   Before enabling either mount or running Docker, require both leaf checks:

   ```powershell
   foreach ($name in @('wf-teamlead.pem', 'notion-tl.token')) {
       if (-not (Test-Path -LiteralPath (Join-Path $env:TECHLEAD_SECRETS_DIR $name) -PathType Leaf)) {
           throw "Required Tech Lead secret file is missing or is not a file: $name"
       }
   }
   ```
3. Fills the six nonsecret settings in the Owner-managed ignored
   `.runtime/controller-mcp.env`, using the existing template as reference
   without overwriting working Auth0 values. Preserve `WFC_AUTH_MODE=auth0`
   and `WFC_AUTH0_SCOPE=wfc:workflow`.
4. Removes only the `# ` prefix from the twelve mount-declaration lines under
   `services.mcp.volumes`, preserving indentation and leaving the explanatory
   comments intact. Both mounts remain read-only, MCP-only, with
   `create_host_path: false` and the required nonempty directory guard.
5. Runs `docker compose -f compose.yaml config --quiet`. This checks syntax and
   the directory variable, **not file existence or readability**. Confirm Docker
   Desktop can share the directory and host ACLs permit the unprivileged MCP
   UID 10001 to read both regular files. A content-free container check is:
   `docker compose -f compose.yaml run --rm --no-deps --entrypoint python mcp -c
   "import os; from pathlib import Path; assert os.getuid() == 10001; paths =
   [Path('/run/secrets/wf-teamlead.pem'), Path('/run/secrets/notion-tl.token')];
   assert all(p.is_file() for p in paths); [p.open('rb').close() for p in paths]"`.
   Enter that command on one line. It opens/closes files without reading or
   printing contents. Known platform limitation: Compose v5.6.0 / Engine 29.8.2 created a missing Windows fixture
   source as a directory despite `create_host_path: false`. Do not assume
   config validation or that flag proves missing-file rejection. Unreadable
   files fail this check. Existing `read_secret()` validation, shared by the
   GitHub and Notion adapters, rejects missing paths, directories, empty or
   oversized files and read failures at TL call time. This is not a global MCP
   startup guard; the nine legacy workflow tools retain their existing behavior.
   Do not fix access failures by running MCP as root or broadening permissions.
6. Only after these checks, recreates MCP with
   `docker compose -f compose.yaml up -d --no-deps mcp`. OAuth reconnection and
   provider identity/write E2E remain separately authorized work.

This intentionally leaves `compose.yaml` locally modified. Do not commit or
push the activation edit. Before future pulls inspect `git diff -- compose.yaml`,
restore only these comment prefixes if necessary, pull, then deliberately
reapply and revalidate activation. Do not discard unrelated local changes.
