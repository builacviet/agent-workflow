"""Layer: Application
Responsibility: Publish tested changes with fail-closed Git and PR guards.
Dependencies: Typed worker contracts and injected narrow operations only.
"""

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.workers.trusted_git.application.contracts import (
    Change,
    PublicationClient,
    PublicationWorkspace,
    PublishRequest,
    PublishResult,
    VerifyOperation,
    WritableOperation,
)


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

    def execute(self, request: PublishRequest) -> PublishResult:
        request.validate()
        context = request.context
        client, workspace = self._client, self._workspace
        entries = workspace.collect(request.input_sha, request.write_paths)
        handoff = request.handoff_path
        if handoff not in context.context_paths or not self._writable(
            handoff, request.write_paths
        ):
            raise RuntimeAdmissionError("unauthorized handoff path")
        entries = tuple(entry for entry in entries if entry.path != handoff) + (
            Change(
                handoff,
                (
                    f"Task: {context.task_id}\nBase: {context.base_sha}\n"
                    f"Branch: {context.branch}\nTests: {request.test_summary}\n"
                    "Head: resolve containing commit; awaiting Tech Lead review, no approval/merge.\n"
                ).encode(),
                "100644",
            ),
        )
        workspace.stage(entries)
        selected = client.select(context.branch)
        if selected is None and not (
            context.current_head_sha is None
            and context.status == "AWAITING_HANDOFF"
            and type(context.completed_review_rounds) is int
            and context.completed_review_rounds == 0
            and request.input_sha == context.base_sha
        ):
            raise RuntimeContractError("missing corrective PR")
        sha = workspace.commit(context.task_id)
        verify = self._verify
        verify(REPOSITORY, context.branch, context.base_sha, request.input_sha)
        workspace.push(context.branch)
        verify(REPOSITORY, context.branch, context.base_sha, sha)
        if client.select(context.branch) != selected:
            raise RuntimeContractError(
                "PR selection changed; operator reconciliation required"
            )
        body = f"Worker handoff SHA: {sha}\n{request.test_summary}\nAwaiting Tech Lead; no merge authorization."
        receipt = client.publish(selected, context.branch, context.task_id, body)
        return PublishResult(
            context.task_id,
            context.repository,
            context.branch,
            context.base_sha,
            sha,
            request.input_sha,
            receipt.url,
        )
