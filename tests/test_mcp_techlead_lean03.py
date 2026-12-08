"""Fake-provider targeted tests for LEAN-03 Tech Lead MCP integration."""

import asyncio
import hashlib
import json
from dataclasses import replace

import httpx
import pytest
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.provider import AccessToken

from agent_workflow.app_config import AppConfig, TechLeadNotionConfig
from agent_workflow.application.techlead.approval import (
    build_snapshot,
    contract_digest,
    snapshot_document,
)
from agent_workflow.application.techlead.dtos import (
    ApprovalCommand,
    ApprovalSnapshot,
    BacklogTaskRef,
    BacklogTaskState,
    ContractBlock,
    CreateTaskCommand,
    DispatchOutcome,
    TaskFields,
    UpdateTaskCommand,
)
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.use_cases.create_backlog_task import (
    CreateBacklogTaskUseCase,
)
from agent_workflow.application.techlead.use_cases.dispatch_approved_task import (
    DispatchApprovedTaskUseCase,
)
from agent_workflow.application.techlead.use_cases.generate_approval_snapshot import (
    GenerateApprovalSnapshotUseCase,
)
from agent_workflow.application.techlead.use_cases.update_backlog_task import (
    UpdateBacklogTaskUseCase,
)
from agent_workflow.composition.mcp_deps import techlead_backlog_provider
from agent_workflow.infrastructure.techlead.commander_dispatch import (
    InProcessDispatchLedger,
    InProcessTaskGuard,
    UnactivatedCommanderDispatch,
)
from agent_workflow.infrastructure.techlead.notion_backlog import TechLeadNotionBacklog
from agent_workflow.interfaces.mcp.server import (
    build_mcp_server,
    create_mcp_server,
    get_server_info,
    ping,
)
from agent_workflow.interfaces.mcp.tools import register_tools

BOT_ID = "29a9989d-472f-4470-a550-d67a62b63cc3"
DB_ID = "7bc87555-6feb-45ae-ab7d-759a5ac66bb7"
OTHER_DB = "11111111-2222-3333-4444-555555555555"
PAGE_ID = "430f9201-4abd-8169-b7b1-c56b560498c9"
BLOCK_1 = "10000000-0000-4000-8000-000000000001"
BLOCK_2 = "10000000-0000-4000-8000-000000000002"
CHILD_1 = "10000000-0000-4000-8000-000000000003"
HISTORY_PAGE = "10000000-0000-4000-8000-000000000004"
BASE_SHA = "19acc287ffd3b98f3f8f040870750ddc30ae0ffa"
NOTION_TOKEN = "synthetic_notion_secret_token"


def _raw_block(block_id: str, kind: str, text: str, children: list[dict] | None = None):
    block: dict = {
        "id": block_id,
        "type": kind,
        "has_children": children is not None,
        kind: {"rich_text": [{"plain_text": text}]}
        if kind != "child_page"
        else {"title": text},
    }
    if children is not None:
        block["children"] = children
    return block


def _sample_blocks() -> tuple[dict, ...]:
    return (
        _raw_block(BLOCK_1, "heading_2", "Current Execution Contract — r1"),
        _raw_block(
            BLOCK_2,
            "bulleted_list_item",
            f"Repository: builacviet/agent-dev-commander | BASE: {BASE_SHA} | Branch: codex/lean-03",
            children=[_raw_block(CHILD_1, "paragraph", "Nested AC detail")],
        ),
        _raw_block(HISTORY_PAGE, "child_page", "Decision History"),
    )


def _approval(revision: str, **overrides) -> ApprovalCommand:
    values = {
        "approved_revision": revision,
        "base": BASE_SHA,
        "branch": "codex/lean-03",
        "model": "gpt-5.4",
        "effort": "medium",
        "network": False,
        "repository": "builacviet/agent-dev-commander",
    }
    return ApprovalCommand(**(values | overrides))


class FakeBacklog:
    def __init__(self, pages: dict[str, BacklogTaskState] | None = None):
        self.pages: dict[str, BacklogTaskState] = dict(pages or {})
        self.create_calls = 0
        self.property_updates: list[tuple[str, TaskFields, str | None]] = []
        self.contract_replacements: list[
            tuple[str, tuple[str, ...], tuple[ContractBlock, ...]]
        ] = []
        self.extra_duplicates: dict[str, list[BacklogTaskRef]] = {}

    async def find_tasks(self, task_id: str) -> tuple[BacklogTaskRef, ...]:
        if task_id in self.extra_duplicates:
            return tuple(self.extra_duplicates[task_id])
        return tuple(
            BacklogTaskRef(state.page_id, state.url, state.task_id)
            for state in self.pages.values()
            if state.task_id == task_id
        )

    async def create_task(
        self,
        task_id: str,
        fields: TaskFields,
        owner_gate: str,
        contract: tuple[ContractBlock, ...],
    ) -> BacklogTaskRef:
        self.create_calls += 1
        blocks = tuple(
            _raw_block(f"20000000-0000-4000-8000-{idx:012d}", block.type, block.text)
            for idx, block in enumerate(contract, start=1)
        )
        state = BacklogTaskState(
            page_id=PAGE_ID,
            url=f"https://www.notion.so/{PAGE_ID.replace('-', '')}",
            task_id=task_id,
            status=fields.status,
            owner_gate=owner_gate,
            archived=False,
            blocks=blocks,
        )
        self.pages[PAGE_ID] = state
        return BacklogTaskRef(state.page_id, state.url, state.task_id)

    async def read_task(self, page_id: str) -> BacklogTaskState:
        return self.pages[page_id]

    async def update_properties(
        self, page_id: str, fields: TaskFields, owner_gate: str | None
    ) -> None:
        self.property_updates.append((page_id, fields, owner_gate))
        state = self.pages[page_id]
        self.pages[page_id] = replace(
            state,
            status=fields.status if fields.status is not None else state.status,
            owner_gate=owner_gate if owner_gate is not None else state.owner_gate,
        )

    async def replace_contract(
        self,
        page_id: str,
        remove: tuple[str, ...],
        contract: tuple[ContractBlock, ...],
    ) -> None:
        self.contract_replacements.append((page_id, remove, contract))
        state = self.pages[page_id]
        kept = tuple(block for block in state.blocks if block["id"] not in remove)
        new_blocks = tuple(
            _raw_block(f"30000000-0000-4000-8000-{idx:012d}", block.type, block.text)
            for idx, block in enumerate(contract, start=1)
        )
        self.pages[page_id] = replace(state, blocks=kept + new_blocks)


class FakeCommander:
    def __init__(self, outcome: DispatchOutcome | Exception):
        self.outcome = outcome
        self.snapshots: list[ApprovalSnapshot] = []

    async def start(self, snapshot: ApprovalSnapshot) -> DispatchOutcome:
        self.snapshots.append(snapshot)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def test_canonical_digest_matches_lean01_algorithm_and_ignores_child_pages():
    blocks = _sample_blocks()
    expected_projection = [blocks[0], blocks[1]]
    expected_digest = hashlib.sha256(
        json.dumps(
            expected_projection,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
    ).hexdigest()

    assert contract_digest(blocks) == expected_digest

    # Changing child_page title or metadata must not alter the contract digest.
    modified_history = (
        blocks[0],
        blocks[1],
        _raw_block(HISTORY_PAGE, "child_page", "Decision History (edited)"),
    )
    assert contract_digest(modified_history) == expected_digest


def test_approval_snapshot_binds_explicit_owner_pin_and_rejects_stale_or_unapproved():
    blocks = _sample_blocks()
    digest = contract_digest(blocks)
    state = BacklogTaskState(
        page_id=PAGE_ID,
        url="https://www.notion.so/test",
        task_id="LEAN-03",
        status="In Progress",
        owner_gate="Approved",
        archived=False,
        blocks=blocks,
    )

    snapshot = build_snapshot(state, "LEAN-03", _approval(digest))
    doc = snapshot_document(snapshot)
    assert doc == {
        "task": "LEAN-03",
        "page": PAGE_ID,
        "revision": digest,
        "base": BASE_SHA,
        "approved_intent": {
            "task": "LEAN-03",
            "repository": "builacviet/agent-dev-commander",
            "base": BASE_SHA,
            "branch": "codex/lean-03",
            "model": "gpt-5.4",
            "effort": "medium",
            "network": "false",
            "reviewer": "auto_review",
            "operation": "start",
            "session": None,
            "prior_invocation": None,
        },
        "approved_blocks": [BLOCK_2],
    }

    with pytest.raises(TechLeadError, match="Owner approval is not recorded"):
        build_snapshot(
            replace(state, owner_gate="Pending"), "LEAN-03", _approval(digest)
        )

    with pytest.raises(TechLeadError, match="stale"):
        build_snapshot(state, "LEAN-03", _approval("f" * 64))

    with pytest.raises(TechLeadError, match="Approved BASE"):
        build_snapshot(state, "LEAN-03", _approval(digest, base="b" * 40))

    with pytest.raises(TechLeadError, match="Approved branch"):
        build_snapshot(state, "LEAN-03", _approval(digest, branch="codex/other"))

    with pytest.raises(TechLeadError, match="Archived"):
        build_snapshot(replace(state, archived=True), "LEAN-03", _approval(digest))

    for bad_status in ("Backlog", "Review", "Blocked", "Done"):
        with pytest.raises(TechLeadError, match="status is not eligible"):
            build_snapshot(
                replace(state, status=bad_status), "LEAN-03", _approval(digest)
            )

    with pytest.raises(TechLeadError, match="Commander repository"):
        build_snapshot(
            state,
            "LEAN-03",
            _approval(digest, repository="builacviet/agent-workflow"),
        )


def test_approval_snapshot_labeled_parsing_handles_backticks_punctuation_and_fail_closed():
    def _state_with(text: str) -> tuple[BacklogTaskState, str]:
        blocks = (_raw_block(BLOCK_1, "paragraph", text),)
        return (
            BacklogTaskState(
                page_id=PAGE_ID,
                url="https://www.notion.so/test",
                task_id="LEAN-03",
                status="In Progress",
                owner_gate="Approved",
                archived=False,
                blocks=blocks,
            ),
            contract_digest(blocks),
        )

    # Backticks and trailing punctuation are accepted cleanly.
    ok_state, ok_digest = _state_with(
        f"- Repository: `builacviet/agent-dev-commander`.\n"
        f"- BASE: `{BASE_SHA}`.\n"
        f"- Branch: `codex/lean-03`."
    )
    snap = build_snapshot(ok_state, "LEAN-03", _approval(ok_digest))
    assert snap.approved_intent.branch == "codex/lean-03"

    # Plain branch with trailing sentence period does not swallow the period.
    dot_state, dot_digest = _state_with(
        f"Repository: builacviet/agent-dev-commander.\nBASE: {BASE_SHA}.\nBranch: codex/lean-03."
    )
    assert build_snapshot(dot_state, "LEAN-03", _approval(dot_digest)).base == BASE_SHA

    # Missing Branch: fails closed (no fail-open).
    no_branch, nb_digest = _state_with(
        f"Repository: builacviet/agent-dev-commander\nBASE: {BASE_SHA}"
    )
    with pytest.raises(TechLeadError, match="Approved branch"):
        build_snapshot(no_branch, "LEAN-03", _approval(nb_digest))

    # Mismatched Repository: (shared backlog task for agent-workflow) fails closed.
    wrong_repo, wr_digest = _state_with(
        f"Repository: builacviet/agent-workflow\nBASE: {BASE_SHA}\nBranch: codex/lean-03"
    )
    with pytest.raises(TechLeadError, match="Approved repository"):
        build_snapshot(wrong_repo, "LEAN-03", _approval(wr_digest))

    # Uppercase BASE hex is rejected.
    upper_base, ub_digest = _state_with(
        f"Repository: builacviet/agent-dev-commander\nBASE: {BASE_SHA.upper()}\nBranch: codex/lean-03"
    )
    with pytest.raises(TechLeadError, match="Approved BASE"):
        build_snapshot(upper_base, "LEAN-03", _approval(ub_digest))


def test_create_task_is_idempotent_and_defaults_to_pending_without_dispatch():
    backlog = FakeBacklog()
    commander = FakeCommander(DispatchOutcome("running", invocation="run-000001"))
    use_case = CreateBacklogTaskUseCase(
        backlog,
        InProcessTaskGuard(),
        DispatchApprovedTaskUseCase(commander, InProcessDispatchLedger()),
    )
    cmd = CreateTaskCommand(
        task_id="LEAN-03",
        fields=TaskFields(title="LEAN-03 — MCP", priority="P0", milestone="Optimize"),
        contract=(
            ContractBlock("heading_2", "Current Execution Contract — r1"),
            ContractBlock("paragraph", f"BASE: {BASE_SHA} Branch: codex/lean-03"),
        ),
    )

    first = asyncio.run(use_case.execute(cmd))
    assert first.created is True
    assert first.duplicate is False
    assert first.status == "Backlog"
    assert first.owner_gate == "Pending"
    assert first.dispatch is None
    assert backlog.create_calls == 1
    assert commander.snapshots == []

    # Retrying with the same task_id returns the existing task without creating a duplicate.
    second = asyncio.run(use_case.execute(cmd))
    assert second.created is False
    assert second.duplicate is True
    assert second.page_id == first.page_id
    assert second.revision == first.revision
    assert backlog.create_calls == 1

    # Retrying with the same task_id but different contract fails closed.
    different_cmd = replace(
        cmd, contract=(ContractBlock("paragraph", "Completely different contract"),)
    )
    with pytest.raises(TechLeadError, match="different contract"):
        asyncio.run(use_case.execute(different_cmd))

    # Retrying against an archived existing task fails closed.
    backlog.pages[PAGE_ID] = replace(backlog.pages[PAGE_ID], archived=True)
    with pytest.raises(TechLeadError, match="archived"):
        asyncio.run(use_case.execute(cmd))
    backlog.pages[PAGE_ID] = replace(backlog.pages[PAGE_ID], archived=False)

    # Multiple existing pages for the same task_id fail closed.
    backlog.extra_duplicates["LEAN-03"] = [
        BacklogTaskRef(PAGE_ID, "https://www.notion.so/1", "LEAN-03"),
        BacklogTaskRef(OTHER_DB, "https://www.notion.so/2", "LEAN-03"),
    ]
    with pytest.raises(TechLeadError, match="Duplicate backlog tasks"):
        asyncio.run(use_case.execute(cmd))


def test_update_task_enforces_revision_revokes_approval_and_preserves_history():
    blocks = _sample_blocks()
    initial_digest = contract_digest(blocks)
    backlog = FakeBacklog(
        {
            PAGE_ID: BacklogTaskState(
                page_id=PAGE_ID,
                url="https://www.notion.so/test",
                task_id="LEAN-03",
                status="Backlog",
                owner_gate="Approved",
                archived=False,
                blocks=blocks,
            )
        }
    )
    commander = FakeCommander(DispatchOutcome("running", invocation="run-000001"))
    use_case = UpdateBacklogTaskUseCase(
        backlog,
        InProcessTaskGuard(),
        DispatchApprovedTaskUseCase(commander, InProcessDispatchLedger()),
    )

    # Stale expected_revision fails closed without touching Notion.
    with pytest.raises(TechLeadError, match="revision conflict"):
        asyncio.run(
            use_case.execute(
                UpdateTaskCommand(
                    page_id=PAGE_ID,
                    task_id="LEAN-03",
                    expected_revision="0" * 64,
                    fields=TaskFields(status="In Progress"),
                )
            )
        )
    assert backlog.property_updates == []

    # Metadata-only update preserves Owner Gate and blocks.
    meta_res = asyncio.run(
        use_case.execute(
            UpdateTaskCommand(
                page_id=PAGE_ID,
                task_id="LEAN-03",
                expected_revision=initial_digest,
                fields=TaskFields(status="In Progress"),
            )
        )
    )
    assert meta_res.status == "In Progress"
    assert meta_res.owner_gate == "Approved"
    assert meta_res.revision == initial_digest
    assert backlog.contract_replacements == []

    # Contract rewrite revokes Owner Gate to Pending and preserves child_page history.
    new_contract = (
        ContractBlock("heading_2", "Current Execution Contract — r2"),
        ContractBlock("paragraph", f"BASE: {BASE_SHA} Branch: codex/lean-03"),
    )
    rewrite_res = asyncio.run(
        use_case.execute(
            UpdateTaskCommand(
                page_id=PAGE_ID,
                task_id="LEAN-03",
                expected_revision=initial_digest,
                contract=new_contract,
                dispatch=_approval(initial_digest),
            )
        )
    )
    assert rewrite_res.owner_gate == "Pending"
    assert rewrite_res.revision != initial_digest
    # Old approval cannot dispatch the rewritten contract.
    assert rewrite_res.dispatch is not None
    assert rewrite_res.dispatch.status == "refused"
    assert commander.snapshots == []
    # History child_page was excluded from removal.
    _, removed, _ = backlog.contract_replacements[0]
    assert HISTORY_PAGE not in removed
    assert set(removed) == {BLOCK_1, BLOCK_2}
    assert any(b["id"] == HISTORY_PAGE for b in backlog.pages[PAGE_ID].blocks)

    # Retrying the same contract rewrite recognizes already_applied without error.
    retry_res = asyncio.run(
        use_case.execute(
            UpdateTaskCommand(
                page_id=PAGE_ID,
                task_id="LEAN-03",
                expected_revision=initial_digest,
                contract=new_contract,
            )
        )
    )
    assert retry_res.changed is False
    assert len(backlog.contract_replacements) == 1

    # BLOCKER-02 regression: stale expected_revision on an Approved flat task
    # MUST fail closed even when the supplied contract matches live plain text.
    backlog.pages[PAGE_ID] = replace(backlog.pages[PAGE_ID], owner_gate="Approved")
    with pytest.raises(TechLeadError, match="revision conflict"):
        asyncio.run(
            use_case.execute(
                UpdateTaskCommand(
                    page_id=PAGE_ID,
                    task_id="LEAN-03",
                    expected_revision="0" * 64,
                    fields=TaskFields(qc_policy="skip"),
                    contract=new_contract,
                )
            )
        )


def test_dispatch_partial_failure_does_not_retry_and_sanitizes_errors():
    blocks = _sample_blocks()
    digest = contract_digest(blocks)
    state = BacklogTaskState(
        page_id=PAGE_ID,
        url="https://www.notion.so/test",
        task_id="LEAN-03",
        status="In Progress",
        owner_gate="Approved",
        archived=False,
        blocks=blocks,
    )
    backlog = FakeBacklog({PAGE_ID: state})
    ledger = InProcessDispatchLedger()
    commander = FakeCommander(RuntimeError(f"secret leak {NOTION_TOKEN}"))
    use_case = UpdateBacklogTaskUseCase(
        backlog,
        InProcessTaskGuard(),
        DispatchApprovedTaskUseCase(commander, ledger),
    )

    first = asyncio.run(
        use_case.execute(
            UpdateTaskCommand(
                page_id=PAGE_ID,
                task_id="LEAN-03",
                expected_revision=digest,
                dispatch=_approval(digest),
            )
        )
    )
    assert first.url == state.url
    assert first.dispatch is not None
    assert first.dispatch.status == "reconcile_required"
    assert NOTION_TOKEN not in (first.dispatch.error or "")
    assert len(commander.snapshots) == 1

    # Second attempt with the same approval is blocked by ledger without calling commander.
    second = asyncio.run(
        use_case.execute(
            UpdateTaskCommand(
                page_id=PAGE_ID,
                task_id="LEAN-03",
                expected_revision=digest,
                dispatch=_approval(digest),
            )
        )
    )
    assert second.dispatch is not None
    assert second.dispatch.status == "reconcile_required"
    assert len(commander.snapshots) == 1


def test_unactivated_dispatch_reports_unavailable_and_releases_ledger():
    blocks = _sample_blocks()
    digest = contract_digest(blocks)
    state = BacklogTaskState(
        page_id=PAGE_ID,
        url="https://www.notion.so/test",
        task_id="LEAN-03",
        status="In Progress",
        owner_gate="Approved",
        archived=False,
        blocks=blocks,
    )
    ledger = InProcessDispatchLedger()
    dispatcher = DispatchApprovedTaskUseCase(UnactivatedCommanderDispatch(), ledger)

    first = asyncio.run(dispatcher.execute(state, "LEAN-03", _approval(digest)))
    second = asyncio.run(dispatcher.execute(state, "LEAN-03", _approval(digest)))
    assert first.status == "unavailable"
    assert second.status == "unavailable"


def test_task_guard_blocks_concurrent_writes_for_same_task():
    guard = InProcessTaskGuard()
    assert guard.acquire("LEAN-03") is True
    backlog = FakeBacklog()
    use_case = CreateBacklogTaskUseCase(
        backlog,
        guard,
        DispatchApprovedTaskUseCase(
            UnactivatedCommanderDispatch(), InProcessDispatchLedger()
        ),
    )
    with pytest.raises(TechLeadError, match="in progress"):
        asyncio.run(
            use_case.execute(
                CreateTaskCommand(
                    task_id="LEAN-03",
                    fields=TaskFields(title="Title"),
                    contract=(ContractBlock("paragraph", "Body"),),
                )
            )
        )
    guard.release("LEAN-03")


def test_notion_backlog_http_adapter_binds_database_paginates_and_fails_closed(
    tmp_path,
):
    secret = tmp_path / "notion"
    secret.write_text(NOTION_TOKEN, encoding="ascii")
    config = TechLeadNotionConfig(BOT_ID, secret, backlog_database_id=DB_ID)
    assert (
        AppConfig.techlead_notion(
            {
                "TECHLEAD_NOTION_BOT_ID": BOT_ID,
                "TECHLEAD_NOTION_TOKEN_FILE": str(secret),
                "TECHLEAD_NOTION_BACKLOG_DATABASE_ID": DB_ID,
            }
        ).backlog_database_id
        == DB_ID
    )
    with pytest.raises(ValueError, match="connection disabled or invalid"):
        AppConfig.techlead_notion(
            {
                "TECHLEAD_NOTION_BOT_ID": BOT_ID,
                "TECHLEAD_NOTION_TOKEN_FILE": str(secret),
                "TECHLEAD_NOTION_BACKLOG_DATABASE_ID": "not-a-uuid",
            }
        )

    calls: list[httpx.Request] = []
    page_parent = {"type": "database_id", "database_id": DB_ID}

    def page_json(parent=None):
        return {
            "object": "page",
            "id": PAGE_ID,
            "url": f"https://www.notion.so/{PAGE_ID.replace('-', '')}",
            "parent": parent or page_parent,
            "archived": False,
            "in_trash": False,
            "created_by": {"object": "user", "id": BOT_ID},
            "properties": {
                "Task ID": {"rich_text": [{"plain_text": "LEAN-03"}]},
                "Status": {"status": {"name": "In Progress"}},
                "Owner Gate": {"select": {"name": "Approved"}},
            },
        }

    fail_create = False
    wrong_db = False

    async def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path == "/v1/users/me":
            return httpx.Response(
                200,
                json={
                    "object": "user",
                    "id": BOT_ID,
                    "type": "bot",
                    "bot": {"owner": {"type": "workspace"}},
                },
            )
        if path == "/v1/pages" and request.method == "POST":
            if fail_create:
                return httpx.Response(503, text=NOTION_TOKEN)
            return httpx.Response(200, json=page_json())
        if path == f"/v1/pages/{PAGE_ID}" and request.method == "GET":
            parent = (
                {"type": "database_id", "database_id": OTHER_DB}
                if wrong_db
                else page_parent
            )
            return httpx.Response(200, json=page_json(parent))
        if path == f"/v1/blocks/{PAGE_ID}/children":
            cursor = request.url.params.get("start_cursor")
            if cursor is None:
                return httpx.Response(
                    200,
                    json={
                        "object": "list",
                        "results": [
                            {
                                "id": BLOCK_1,
                                "type": "heading_2",
                                "has_children": False,
                                "heading_2": {
                                    "rich_text": [{"plain_text": "Contract"}]
                                },
                            }
                        ],
                        "has_more": True,
                        "next_cursor": "c2",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "results": [
                        {
                            "id": BLOCK_2,
                            "type": "paragraph",
                            "has_children": True,
                            "paragraph": {
                                "rich_text": [{"plain_text": f"BASE: {BASE_SHA}"}]
                            },
                        }
                    ],
                    "has_more": False,
                    "next_cursor": None,
                },
            )
        if path == f"/v1/blocks/{BLOCK_2}/children":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "results": [
                        {
                            "id": CHILD_1,
                            "type": "paragraph",
                            "has_children": False,
                            "paragraph": {"rich_text": [{"plain_text": "Nested"}]},
                        }
                    ],
                    "has_more": False,
                    "next_cursor": None,
                },
            )
        raise AssertionError(f"Unexpected path {request.method} {path}")

    adapter = TechLeadNotionBacklog(config, transport=httpx.MockTransport(handle))

    # Paginated + nested read succeeds.
    state = asyncio.run(adapter.read_task(PAGE_ID))
    assert state.task_id == "LEAN-03"
    assert len(state.blocks) == 2
    assert state.blocks[1]["children"][0]["id"] == CHILD_1

    # Page outside the fixed backlog database is rejected.
    wrong_db = True
    with pytest.raises(TechLeadError, match="Unexpected Notion backlog page"):
        asyncio.run(adapter.read_task(PAGE_ID))
    wrong_db = False

    # Uncertain mutation (HTTP 503) fails closed without retry or token leak.
    fail_create = True
    calls.clear()
    with pytest.raises(TechLeadError, match="BLOCKED.*reconcile") as exc:
        asyncio.run(
            adapter.create_task(
                "LEAN-03",
                TaskFields(title="Test"),
                "Pending",
                (ContractBlock("paragraph", "Body"),),
            )
        )
    assert NOTION_TOKEN not in str(exc.value)
    assert [req.method for req in calls] == ["GET", "POST"]


def test_mcp_tools_wire_create_update_and_snapshot_under_auth0(monkeypatch):
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser

    for setting, value in {
        "WFC_AUTH_MODE": "auth0",
        "WFC_PUBLIC_HOST": "test.example.org",
        "WFC_AUTH0_ISSUER": "https://example.us.auth0.com/",
        "WFC_AUTH0_ALLOWED_SUB": "auth0|test",
        "WFC_AUTH0_CLIENT_ID": "https://chatgpt.com/oauth/client.json",
        "WFC_AUTH0_SCOPE": "wfc:workflow",
    }.items():
        monkeypatch.setenv(setting, value)

    blocks = _sample_blocks()
    digest = contract_digest(blocks)
    backlog = FakeBacklog(
        {
            PAGE_ID: BacklogTaskState(
                page_id=PAGE_ID,
                url="https://www.notion.so/test",
                task_id="LEAN-03",
                status="In Progress",
                owner_gate="Approved",
                archived=False,
                blocks=blocks,
            )
        }
    )
    commander = FakeCommander(DispatchOutcome("running", invocation="run-000042"))
    dispatch = DispatchApprovedTaskUseCase(commander, InProcessDispatchLedger())
    guard = InProcessTaskGuard()

    def fake_backlog_provider():
        return (
            CreateBacklogTaskUseCase(backlog, guard, dispatch),
            UpdateBacklogTaskUseCase(backlog, guard, dispatch),
            GenerateApprovalSnapshotUseCase(backlog),
        )

    mcp = create_mcp_server()
    mcp.tool()(ping)
    mcp.tool()(get_server_info)
    register_tools(
        mcp,
        lambda: None,
        lambda: None,
        lambda: None,
        lambda: None,
        lambda _repo: None,
        lambda: None,
        fake_backlog_provider,
    )

    async def exercise():
        token = AccessToken(
            token="synthetic",
            client_id="test",
            scopes=["wfc:workflow", "wfc:techlead"],
            subject="auth0|test",
        )
        reset = auth_context_var.set(AuthenticatedUser(token))
        try:
            snap_out = await mcp.call_tool(
                "tl_notion_approval_snapshot",
                {
                    "request": {
                        "page_id": PAGE_ID,
                        "task_id": "LEAN-03",
                        "approval": {
                            "approved_revision": digest,
                            "base": BASE_SHA,
                            "branch": "codex/lean-03",
                            "model": "gpt-5.4",
                            "effort": "medium",
                            "network": False,
                        },
                    }
                },
            )
            snap = json.loads(snap_out[0].text)
            assert snap["revision"] == digest
            assert snap["approved_blocks"] == [BLOCK_2]

            upd_out = await mcp.call_tool(
                "tl_notion_update_task",
                {
                    "request": {
                        "page_id": PAGE_ID,
                        "task_id": "LEAN-03",
                        "expected_revision": digest,
                        "dispatch": {
                            "approved_revision": digest,
                            "base": BASE_SHA,
                            "branch": "codex/lean-03",
                            "model": "gpt-5.4",
                            "effort": "medium",
                            "network": False,
                        },
                    }
                },
            )
            upd = json.loads(upd_out[0].text)
            assert upd["url"] == "https://www.notion.so/test"
            assert upd["dispatch"] == {
                "status": "running",
                "invocation": "run-000042",
                "error": None,
            }
        finally:
            auth_context_var.reset(reset)

    asyncio.run(exercise())
    assert len(commander.snapshots) == 1


def test_build_mcp_server_auth0_and_real_techlead_backlog_provider_wiring(
    monkeypatch, tmp_path
):
    secret = tmp_path / "notion.token"
    secret.write_text(NOTION_TOKEN, encoding="ascii")
    for setting, value in {
        "WFC_AUTH_MODE": "auth0",
        "WFC_PUBLIC_HOST": "test.example.org",
        "WFC_AUTH0_ISSUER": "https://example.us.auth0.com/",
        "WFC_AUTH0_ALLOWED_SUB": "auth0|test",
        "WFC_AUTH0_CLIENT_ID": "https://chatgpt.com/oauth/client.json",
        "WFC_AUTH0_SCOPE": "wfc:workflow",
        "TECHLEAD_NOTION_BOT_ID": BOT_ID,
        "TECHLEAD_NOTION_TOKEN_FILE": str(secret),
    }.items():
        monkeypatch.setenv(setting, value)
    monkeypatch.delenv("TECHLEAD_NOTION_BACKLOG_DATABASE_ID", raising=False)

    server = build_mcp_server()
    tools = {tool.name for tool in asyncio.run(server.list_tools())}
    assert len(tools) == 19
    assert {
        "tl_notion_create_task",
        "tl_notion_update_task",
        "tl_notion_approval_snapshot",
    } <= tools

    with pytest.raises(ValueError, match="connection disabled or invalid"):
        techlead_backlog_provider()

    monkeypatch.setenv("TECHLEAD_NOTION_BACKLOG_DATABASE_ID", DB_ID)
    create_uc, update_uc, snapshot_uc = techlead_backlog_provider()
    assert isinstance(create_uc, CreateBacklogTaskUseCase)
    assert isinstance(update_uc, UpdateBacklogTaskUseCase)
    assert isinstance(snapshot_uc, GenerateApprovalSnapshotUseCase)

    blocks = _sample_blocks()
    digest = contract_digest(blocks)
    state = BacklogTaskState(
        page_id=PAGE_ID,
        url="https://www.notion.so/test",
        task_id="LEAN-03",
        status="In Progress",
        owner_gate="Approved",
        archived=False,
        blocks=blocks,
    )
    outcome = asyncio.run(
        update_uc._dispatch.execute(state, "LEAN-03", _approval(digest))
    )
    assert outcome.status == "unavailable"


def test_notion_backlog_http_adapter_writes_and_query(tmp_path):
    secret = tmp_path / "notion"
    secret.write_text(NOTION_TOKEN, encoding="ascii")
    config = TechLeadNotionConfig(BOT_ID, secret, backlog_database_id=DB_ID)

    page_parent = {"type": "database_id", "database_id": DB_ID}
    wrong_creator = False
    fail_delete = False
    wrong_db_on_replace = False
    calls: list[tuple[str, str]] = []

    def page_json(creator_id=BOT_ID, parent=None):
        return {
            "object": "page",
            "id": PAGE_ID,
            "url": f"https://www.notion.so/{PAGE_ID.replace('-', '')}",
            "parent": parent or page_parent,
            "archived": False,
            "in_trash": False,
            "created_by": {"object": "user", "id": creator_id},
            "properties": {
                "Task ID": {"rich_text": [{"plain_text": "LEAN-03"}]},
                "Status": {"status": {"name": "In Progress"}},
                "Owner Gate": {"select": {"name": "Pending"}},
            },
        }

    async def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append((request.method, path))
        if path == "/v1/users/me":
            return httpx.Response(
                200,
                json={
                    "object": "user",
                    "id": BOT_ID,
                    "type": "bot",
                    "bot": {"owner": {"type": "workspace"}},
                },
            )
        if path == f"/v1/databases/{DB_ID}/query" and request.method == "POST":
            return httpx.Response(
                200,
                json={"object": "list", "results": [page_json()], "has_more": False},
            )
        if path == "/v1/pages" and request.method == "POST":
            return httpx.Response(
                200, json=page_json(creator_id=OTHER_DB if wrong_creator else BOT_ID)
            )
        if path == f"/v1/pages/{PAGE_ID}" and request.method == "PATCH":
            return httpx.Response(200, json=page_json())
        if path == f"/v1/pages/{PAGE_ID}" and request.method == "GET":
            parent = (
                {"type": "database_id", "database_id": OTHER_DB}
                if wrong_db_on_replace
                else page_parent
            )
            return httpx.Response(200, json=page_json(parent=parent))
        if path == f"/v1/blocks/{PAGE_ID}/children" and request.method == "PATCH":
            return httpx.Response(
                200,
                json={
                    "object": "list",
                    "results": [{"object": "block", "id": BLOCK_2}],
                },
            )
        if path == f"/v1/blocks/{BLOCK_1}" and request.method == "DELETE":
            if fail_delete:
                return httpx.Response(503, text=NOTION_TOKEN)
            return httpx.Response(
                200, json={"object": "block", "id": BLOCK_1, "archived": True}
            )
        raise AssertionError(f"Unexpected {request.method} {path}")

    adapter = TechLeadNotionBacklog(config, transport=httpx.MockTransport(handle))

    # find_tasks queries the configured backlog database.
    found = asyncio.run(adapter.find_tasks("LEAN-03"))
    assert len(found) == 1 and found[0].page_id == PAGE_ID

    # create_task succeeds when created_by matches BOT_ID, fails closed otherwise.
    created = asyncio.run(
        adapter.create_task(
            "LEAN-03",
            TaskFields(title="Task"),
            "Pending",
            (ContractBlock("paragraph", "Body"),),
        )
    )
    assert created.page_id == PAGE_ID

    wrong_creator = True
    with pytest.raises(TechLeadError, match="BLOCKED.*reconcile"):
        asyncio.run(
            adapter.create_task(
                "LEAN-03",
                TaskFields(title="Task"),
                "Pending",
                (ContractBlock("paragraph", "Body"),),
            )
        )
    wrong_creator = False

    # update_properties sends PATCH /v1/pages/{PAGE_ID}.
    asyncio.run(
        adapter.update_properties(PAGE_ID, TaskFields(status="In Progress"), None)
    )
    assert ("PATCH", f"/v1/pages/{PAGE_ID}") in calls

    # replace_contract verifies database membership, appends, then deletes old blocks.
    asyncio.run(
        adapter.replace_contract(
            PAGE_ID, (BLOCK_1,), (ContractBlock("paragraph", "New"),)
        )
    )
    assert ("PATCH", f"/v1/blocks/{PAGE_ID}/children") in calls
    assert ("DELETE", f"/v1/blocks/{BLOCK_1}") in calls

    # Partial failure during delete returns MUTATION_UNVERIFIED without token leak.
    fail_delete = True
    with pytest.raises(TechLeadError, match="BLOCKED.*reconcile") as exc:
        asyncio.run(
            adapter.replace_contract(
                PAGE_ID, (BLOCK_1,), (ContractBlock("paragraph", "New"),)
            )
        )
    assert NOTION_TOKEN not in str(exc.value)
    fail_delete = False

    # Page outside the configured database is rejected before any block mutation.
    wrong_db_on_replace = True
    calls.clear()
    with pytest.raises(TechLeadError, match="Unexpected Notion backlog page"):
        asyncio.run(
            adapter.replace_contract(
                PAGE_ID, (BLOCK_1,), (ContractBlock("paragraph", "New"),)
            )
        )
    assert all(method == "GET" for method, _ in calls)
