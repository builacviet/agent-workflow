"""Layer: Infrastructure
Responsibility: Notion backlog task writes and complete contract reads for the TL bot.
Dependencies: AppConfig, HTTPX, Tech Lead application contracts and TL HTTP helpers.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

import httpx

from agent_workflow.app_config import TechLeadNotionConfig
from agent_workflow.application.techlead.dtos import (
    BacklogTaskRef,
    BacklogTaskState,
    ContractBlock,
    TaskFields,
)
from agent_workflow.application.techlead.exceptions import TechLeadError
from agent_workflow.application.techlead.validators import (
    notion_uuid,
    validate_page_id,
    validate_task_id,
)
from agent_workflow.infrastructure.techlead.github import (
    MUTATION_UNVERIFIED,
    object_field,
    request_json,
)
from agent_workflow.infrastructure.techlead.notion import TechLeadNotion

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_MAX_BLOCKS = 500
_MAX_DEPTH = 4
_MAX_PAGES = 10


def _rich(text: str) -> list[dict]:
    return [{"type": "text", "text": {"content": text}}] if text else []


def _plain(value: object, token: str) -> str:
    if not isinstance(value, list):
        raise TechLeadError("Unexpected Notion rich text")
    parts = []
    for item in value:
        text = object_field(item).get("plain_text")
        if not isinstance(text, str):
            raise TechLeadError("Unexpected Notion rich text")
        parts.append(text)
    return "".join(parts).replace(token, "[redacted]")


def _properties(fields: TaskFields, owner_gate: str | None) -> dict:
    result: dict = {}
    if fields.title is not None:
        result["Task"] = {"title": _rich(fields.title)}
    if fields.status is not None:
        result["Status"] = {"status": {"name": fields.status}}
    for name, value in (
        ("Priority", fields.priority),
        ("Milestone", fields.milestone),
        ("QC Policy", fields.qc_policy),
        ("Owner Gate", owner_gate),
    ):
        if value is not None:
            result[name] = {"select": {"name": value}}
    if fields.depends_on is not None:
        result["Depends On"] = {"rich_text": _rich(fields.depends_on)}
    return result


def _block(block: ContractBlock) -> dict:
    return {
        "object": "block",
        "type": block.type,
        block.type: {"rich_text": _rich(block.text)},
    }


def _option(properties: dict, name: str, kind: str) -> str | None:
    value = properties.get(name)
    if value is None:
        return None
    option = object_field(value).get(kind)
    if option is None:
        return None
    name_value = object_field(option).get("name")
    if not isinstance(name_value, str):
        raise TechLeadError("Unexpected Notion backlog page")
    return name_value


class TechLeadNotionBacklog(TechLeadNotion):
    """Every page operation is bound to the single configured backlog database."""

    def __init__(
        self,
        config: TechLeadNotionConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if config.backlog_database_id is None:
            raise TechLeadError("Tech Lead Notion backlog connection disabled")
        super().__init__(config, transport=transport)
        self.database_id = config.backlog_database_id

    def _in_backlog(self, page: dict) -> bool:
        parent = page.get("parent")
        return (
            isinstance(parent, dict)
            and parent.get("type") == "database_id"
            and notion_uuid(parent.get("database_id")) == self.database_id
        )

    def _ref(self, page: dict, token: str) -> BacklogTaskRef:
        page_id = notion_uuid(page.get("id"))
        url = page.get("url")
        properties = object_field(page.get("properties"))
        task_id = _plain(
            object_field(properties.get("Task ID")).get("rich_text"), token
        )
        if (
            page.get("object") != "page"
            or page_id is None
            or not self._in_backlog(page)
            or not isinstance(url, str)
            or not url.startswith("https://")
            or len(url) > 2048
        ):
            raise TechLeadError("Unexpected Notion backlog page")
        return BacklogTaskRef(page_id, url, task_id)

    async def find_tasks(self, task_id: str) -> tuple[BacklogTaskRef, ...]:
        task_id = validate_task_id(task_id)
        async with self._client() as client:
            token = await self._authenticate(client)
            result = await request_json(
                client,
                "POST",
                f"/v1/databases/{self.database_id}/query",
                token,
                payload={
                    "filter": {"property": "Task ID", "rich_text": {"equals": task_id}},
                    "page_size": 10,
                },
            )
        pages = result.get("results")
        if (
            result.get("object") != "list"
            or not isinstance(pages, list)
            or result.get("has_more") is not False
        ):
            raise TechLeadError("Unexpected Notion backlog query")
        refs = tuple(self._ref(object_field(page), token) for page in pages)
        return tuple(ref for ref in refs if ref.task_id == task_id)

    async def create_task(
        self,
        task_id: str,
        fields: TaskFields,
        owner_gate: str,
        contract: tuple[ContractBlock, ...],
    ) -> BacklogTaskRef:
        task_id = validate_task_id(task_id)
        properties = _properties(fields, owner_gate)
        properties["Task ID"] = {"rich_text": _rich(task_id)}
        async with self._client() as client:
            token = await self._authenticate(client)
            page = await request_json(
                client,
                "POST",
                "/v1/pages",
                token,
                payload={
                    "parent": {"database_id": self.database_id},
                    "properties": properties,
                    "children": [_block(block) for block in contract],
                },
                mutation=True,
            )
        try:
            creator = object_field(page.get("created_by"))
            ref = self._ref(page, token)
        except TechLeadError:
            raise TechLeadError(MUTATION_UNVERIFIED) from None
        if (
            notion_uuid(creator.get("id")) != self.config.bot_id
            or ref.task_id != task_id
        ):
            raise TechLeadError(MUTATION_UNVERIFIED)
        return ref

    async def _children(
        self, client, token: str, parent: str, seen: set[str], depth: int = 0
    ) -> list[dict]:
        """Mirror Commander's complete, bounded and paginated contract read."""
        if depth > _MAX_DEPTH:
            raise TechLeadError("Contract nesting limit exceeded")
        result: list[dict] = []
        cursors: set[str] = set()
        cursor = None
        for _ in range(_MAX_PAGES):
            query: dict = {"page_size": 100}
            if cursor is not None:
                query["start_cursor"] = cursor
            page = await request_json(
                client, "GET", f"/v1/blocks/{parent}/children?{urlencode(query)}", token
            )
            items = page.get("results")
            if page.get("object") != "list" or not isinstance(items, list):
                raise TechLeadError("Unexpected Notion contract blocks")
            if len(items) > 100:
                raise TechLeadError("Contract page limit exceeded")
            for value in items:
                block = object_field(value).copy()
                identity = block.get("id")
                if (
                    not isinstance(identity, str)
                    or not re.fullmatch(_UUID, identity)
                    or identity in seen
                ):
                    raise TechLeadError("Ambiguous contract block identity")
                seen.add(identity)
                kind = block.get("type")
                if (
                    len(seen) > _MAX_BLOCKS
                    or type(block.get("has_children")) is not bool
                    or not isinstance(kind, str)
                ):
                    raise TechLeadError("Incomplete or oversized contract")
                if block["has_children"] and kind != "child_page":
                    block["children"] = await self._children(
                        client, token, identity, seen, depth + 1
                    )
                result.append(block)
            if page.get("has_more") is False and page.get("next_cursor") is None:
                return result
            next_cursor = page.get("next_cursor")
            if (
                page.get("has_more") is not True
                or not items
                or not isinstance(next_cursor, str)
                or next_cursor in cursors
            ):
                raise TechLeadError("Incomplete contract pagination")
            cursors.add(next_cursor)
            cursor = next_cursor
        raise TechLeadError("Contract pagination limit exceeded")

    async def read_task(self, page_id: str) -> BacklogTaskState:
        page_id = validate_page_id(page_id)
        async with self._client() as client:
            token = await self._authenticate(client)
            page = await request_json(client, "GET", f"/v1/pages/{page_id}", token)
            ref = self._ref(page, token)
            if ref.page_id != page_id:
                raise TechLeadError("Unexpected Notion task identity")
            blocks = await self._children(client, token, page_id, set())
        properties = object_field(page.get("properties"))
        archived = page.get("archived")
        in_trash = page.get("in_trash", False)
        if type(archived) is not bool or type(in_trash) is not bool:
            raise TechLeadError("Unexpected Notion backlog page")
        return BacklogTaskState(
            page_id=page_id,
            url=ref.url,
            task_id=ref.task_id,
            status=_option(properties, "Status", "status"),
            owner_gate=_option(properties, "Owner Gate", "select"),
            archived=archived or in_trash,
            blocks=tuple(blocks),
        )

    async def update_properties(
        self, page_id: str, fields: TaskFields, owner_gate: str | None
    ) -> None:
        page_id = validate_page_id(page_id)
        properties = _properties(fields, owner_gate)
        if not properties:
            return
        async with self._client() as client:
            token = await self._authenticate(client)
            page = await request_json(
                client,
                "PATCH",
                f"/v1/pages/{page_id}",
                token,
                payload={"properties": properties},
                mutation=True,
            )
        if (
            page.get("object") != "page"
            or notion_uuid(page.get("id")) != page_id
            or not self._in_backlog(page)
        ):
            raise TechLeadError(MUTATION_UNVERIFIED)

    async def replace_contract(
        self,
        page_id: str,
        remove: tuple[str, ...],
        contract: tuple[ContractBlock, ...],
    ) -> None:
        """Append first, then remove old blocks, so content is never lost."""
        page_id = validate_page_id(page_id)
        if any(not re.fullmatch(_UUID, block) for block in remove):
            raise TechLeadError("Invalid contract block ID")
        async with self._client() as client:
            token = await self._authenticate(client)
            page = await request_json(client, "GET", f"/v1/pages/{page_id}", token)
            if (
                page.get("object") != "page"
                or notion_uuid(page.get("id")) != page_id
                or not self._in_backlog(page)
            ):
                raise TechLeadError("Unexpected Notion backlog page")
            appended = await request_json(
                client,
                "PATCH",
                f"/v1/blocks/{page_id}/children",
                token,
                payload={"children": [_block(block) for block in contract]},
                mutation=True,
            )
            results = appended.get("results")
            if (
                appended.get("object") != "list"
                or not isinstance(results, list)
                or len(results) != len(contract)
            ):
                raise TechLeadError(MUTATION_UNVERIFIED)
            for block_id in remove:
                deleted = await request_json(
                    client, "DELETE", f"/v1/blocks/{block_id}", token, mutation=True
                )
                if (
                    deleted.get("object") != "block"
                    or notion_uuid(deleted.get("id")) != block_id
                    or not (deleted.get("archived") or deleted.get("in_trash"))
                ):
                    raise TechLeadError(MUTATION_UNVERIFIED)
