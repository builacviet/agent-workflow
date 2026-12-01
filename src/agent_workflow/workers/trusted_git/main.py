"""Layer: Interfaces/CLI
Responsibility: Decode worker wire requests, invoke use cases and serialize receipts.
Dependencies: Typed worker contracts and explicit scoped Composition factories.
"""

from __future__ import annotations

import json
import math
import re
import sys
from dataclasses import asdict
from pathlib import Path

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.workers.trusted_git.application.contracts import (
    Missing,
    PrepareContext,
    PrepareRequest,
    PublishContext,
    PublishRequest,
)
from agent_workflow.workers.trusted_git.composition import (
    WorkerSettings,
    create_prepare,
    create_publish,
    worker_scope,
)

ROOT = Path("/workspace")


def _mapping(value: object) -> dict:
    if not isinstance(value, dict):
        raise RuntimeContractError("worker object required")
    return value


def _paths(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise RuntimeContractError("worker string list required")
    return tuple(value)


def decode_prepare(data: object) -> PrepareRequest:
    data = _mapping(data)
    context = _mapping(data.get("context"))
    request = PrepareRequest(
        PrepareContext(
            context.get("repository"), context.get("branch"), context.get("base_sha")
        ),
        data.get("input_sha"),
    )
    request.validate()
    return request


def decode_publish(data: object) -> PublishRequest:
    data = _mapping(data)
    prepared = decode_prepare(data)
    context = data["context"]
    request = PublishRequest(
        PublishContext(
            prepared.context.repository,
            prepared.context.branch,
            prepared.context.base_sha,
            context.get("task_id"),
            _paths(context.get("context_paths")),
            context.get("current_head_sha", Missing.VALUE),
            context.get("status", Missing.VALUE),
            context.get("completed_review_rounds", Missing.VALUE),
        ),
        prepared.input_sha,
        _paths(data.get("write_paths")),
        data.get("handoff_path"),
        data.get("test_summary"),
    )
    request.validate()
    return request


def _settings(data: dict) -> WorkerSettings:
    ids = tuple(data.get(key) for key in ("app_id", "installation_id", "bot_id"))
    if any(type(value) is not int or value <= 0 for value in ids):
        raise RuntimeContractError("positive integer worker identities required")
    slug, deadline = data.get("app_slug"), data.get("deadline")
    if (
        not isinstance(slug, str)
        or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug)
        or len(slug) > 100
    ):
        raise RuntimeContractError("valid worker App slug required")
    if type(deadline) not in (int, float) or not math.isfinite(deadline):
        raise RuntimeContractError("finite worker deadline required")
    return WorkerSettings(ids[0], ids[1], slug, ids[2], deadline)


def main() -> None:
    phase = sys.argv[1] if len(sys.argv) == 2 else None
    if phase not in {"prepare", "publish"}:
        raise RuntimeContractError("unknown worker phase")
    data = _mapping(json.load(sys.stdin))
    request = decode_prepare(data) if phase == "prepare" else decode_publish(data)
    settings = _settings(data)
    with worker_scope(settings) as app:
        if phase == "prepare":
            create_prepare(app, ROOT).execute(request)
        else:
            result = create_publish(app, ROOT).execute(request)
            (ROOT / "result.json").write_text(json.dumps(asdict(result)))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("worker failed; operator reconciliation required") from None
