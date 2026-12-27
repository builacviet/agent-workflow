"""Layer: Application
Responsibility: Publish tested changes with fail-closed Git and PR guards.
Dependencies: Typed worker contracts and injected narrow operations only.
"""

import time

from agent_workflow.contracts.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.contracts.workflow_identity import REPOSITORY
from agent_workflow.contracts.workflow_states import WorkflowStatus
from agent_workflow.workers.trusted_git.application.contracts import (
    Change,
    Missing,
    PublicationClient,
    PublicationWorkspace,
    PublishRequest,
    PublishResult,
    VerifyOperation,
    WritableOperation,
)

_MAX_HANDOFF_EXCERPT_CHARS = 1500


def _format_pr_title(task_id: str, raw_title: str | Missing) -> str:
    if raw_title is Missing.VALUE:
        return task_id
    title = raw_title.strip()
    if not title:
        return task_id
    if title.startswith(task_id):
        return title
    return f"{task_id}: {title}"


def _build_handoff_bytes(
    *,
    existing_content: bytes | None,
    task_id: str,
    base_sha: str,
    branch: str,
    input_sha: str,
    test_summary: str,
) -> bytes:
    if existing_content is not None:
        existing_text = existing_content.decode("utf-8", errors="replace").rstrip()
        if existing_text:
            appended = (
                f"{existing_text}\n\n---\n"
                "## Controller Verification\n"
                f"- Worker handoff SHA: {input_sha}\n"
                f"- Branch: {branch}\n"
                f"- Tests: {test_summary}\n"
            )
            return appended.encode("utf-8")
    return (
        f"Task: {task_id}\nBase: {base_sha}\n"
        f"Branch: {branch}\nTests: {test_summary}\n"
        "Head: resolve containing commit; awaiting Tech Lead review, no approval/merge.\n"
    ).encode("utf-8")


def _build_pr_body(
    *,
    task_id: str,
    title: str | Missing,
    base_sha: str,
    branch: str,
    head_sha: str,
    test_summary: str,
    handoff_excerpt: str,
) -> str:
    lines = [
        f"Task: {task_id}",
        f"Base: {base_sha}",
        f"Branch: {branch}",
        f"Worker handoff SHA: {head_sha}",
        f"Tests: {test_summary}",
    ]
    if title is not Missing.VALUE and title.strip():
        lines.insert(1, f"Title: {title.strip()}")
    if handoff_excerpt:
        lines.extend(["", "## Handoff Summary", handoff_excerpt])
    lines.extend(["", "Awaiting Tech Lead; no merge authorization."])
    return "\n".join(lines)


class PublishUseCase:
    def __init__(
        self,
        *,
        client: PublicationClient,
        workspace: PublicationWorkspace,
        writable: WritableOperation,
        verify: VerifyOperation,
    ) -> None:
        self._client = client
        self._workspace = workspace
        self._writable, self._verify = writable, verify
        self.last_timings: dict[str, float] = {}

    def execute(self, request: PublishRequest) -> PublishResult:
        self.last_timings = {}
        request.validate()
        context = request.context
        client, workspace = self._client, self._workspace
        try:
            t_collect = time.monotonic()
            entries = workspace.collect(request.input_sha, request.write_paths)
            self.last_timings["collect_ms"] = round(
                (time.monotonic() - t_collect) * 1000, 1
            )
            handoff = request.handoff_path
            if not self._writable(handoff, request.write_paths):
                raise RuntimeAdmissionError("unauthorized handoff path")
            existing_handoff = next(
                (entry for entry in entries if entry.path == handoff), None
            )
            existing_content: bytes | None = None
            if existing_handoff is not None:
                existing_content = existing_handoff.content
            else:
                read_source_file = getattr(workspace, "read_source_file", None)
                if callable(read_source_file):
                    existing_content = read_source_file(handoff)
            handoff_excerpt = ""
            if existing_content is not None:
                raw_handoff = existing_content.decode("utf-8", errors="replace").strip()
                handoff_excerpt = raw_handoff[:_MAX_HANDOFF_EXCERPT_CHARS]
            entries = tuple(entry for entry in entries if entry.path != handoff) + (
                Change(
                    handoff,
                    _build_handoff_bytes(
                        existing_content=existing_content,
                        task_id=context.task_id,
                        base_sha=context.base_sha,
                        branch=context.branch,
                        input_sha=request.input_sha,
                        test_summary=request.test_summary,
                    ),
                    "100644",
                ),
            )
            t_stage = time.monotonic()
            workspace.stage(entries)
            self.last_timings["stage_ms"] = round(
                (time.monotonic() - t_stage) * 1000, 1
            )
            t_select = time.monotonic()
            selected = client.select(context.branch)
            self.last_timings["pr_select_ms"] = round(
                (time.monotonic() - t_select) * 1000, 1
            )
            if selected is None and not (
                context.current_head_sha is None
                and context.status in {WorkflowStatus.READY, WorkflowStatus.IN_PROGRESS}
                and type(context.completed_review_rounds) is int
                and context.completed_review_rounds == 0
                and request.input_sha == context.base_sha
            ):
                raise RuntimeContractError("missing corrective PR")
            verify = self._verify
            remote_head_fn = getattr(workspace, "remote_head", None)
            matches_tree_fn = getattr(workspace, "matches_staged_tree", None)

            t_verify_pre = time.monotonic()
            reconciled_sha: str | None = None
            try:
                verify(REPOSITORY, context.branch, context.base_sha, request.input_sha)
            except Exception:
                if not callable(remote_head_fn):
                    raise
                remote_sha = remote_head_fn(context.branch)
                if remote_sha is None or remote_sha == request.input_sha:
                    raise
                if not (callable(matches_tree_fn) and matches_tree_fn(remote_sha)):
                    raise RuntimeContractError(
                        "remote branch diverged from tested diff; operator reconciliation required"
                    ) from None
                reconciled_sha = remote_sha
            self.last_timings["verify_pre_push_ms"] = round(
                (time.monotonic() - t_verify_pre) * 1000, 1
            )

            if reconciled_sha is not None:
                sha = reconciled_sha
                t_verify_post = time.monotonic()
                verify(REPOSITORY, context.branch, context.base_sha, sha)
                self.last_timings["verify_post_push_ms"] = round(
                    (time.monotonic() - t_verify_post) * 1000, 1
                )
            else:
                t_commit = time.monotonic()
                sha = workspace.commit(context.task_id)
                self.last_timings["commit_ms"] = round(
                    (time.monotonic() - t_commit) * 1000, 1
                )
                t_push = time.monotonic()
                workspace.push(context.branch)
                self.last_timings["push_ms"] = round(
                    (time.monotonic() - t_push) * 1000, 1
                )
                t_verify_post = time.monotonic()
                verify(REPOSITORY, context.branch, context.base_sha, sha)
                self.last_timings["verify_post_push_ms"] = round(
                    (time.monotonic() - t_verify_post) * 1000, 1
                )
            t_pr = time.monotonic()
            if client.select(context.branch) != selected:
                raise RuntimeContractError(
                    "PR selection changed; operator reconciliation required"
                )
            pr_title = _format_pr_title(context.task_id, context.title)
            body = _build_pr_body(
                task_id=context.task_id,
                title=context.title,
                base_sha=context.base_sha,
                branch=context.branch,
                head_sha=sha,
                test_summary=request.test_summary,
                handoff_excerpt=handoff_excerpt,
            )
            receipt = client.publish(selected, context.branch, pr_title, body)
            self.last_timings["pr_ms"] = round((time.monotonic() - t_pr) * 1000, 1)
            return PublishResult(
                context.task_id,
                context.repository,
                context.branch,
                context.base_sha,
                sha,
                request.input_sha,
                receipt.url,
            )
        finally:
            ws_timings = getattr(workspace, "last_timings", None)
            if isinstance(ws_timings, dict):
                self.last_timings.update(ws_timings)
