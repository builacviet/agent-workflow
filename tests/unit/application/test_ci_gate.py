"""V1-03A exact-SHA CI gate: deterministic read-only fixtures only."""

from datetime import datetime, timezone

import pytest

from agent_workflow.application.ci.dtos import CiRequest
from agent_workflow.application.ci.verification import verify_ci
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.domain.ci_evidence import REQUIRED_CI_JOBS

REPO = "builacviet/agent-workflow"
HEAD = "a" * 40
OLD = "b" * 40
WHEN = datetime(2026, 11, 10, tzinfo=timezone.utc)


def request(**changes):
    return CiRequest(
        **(
            {
                "task_id": "V1-03A",
                "repository": REPO,
                "installation_id": 17,
                "pr_number": 55,
                "expected_head_sha": HEAD,
                "check_name": "Python tests",
            }
            | changes
        )
    )


def run(conclusion="success", **changes):
    return {
        "id": 19,
        "name": "Python tests",
        "head_sha": HEAD,
        "app": {"slug": "github-actions"},
        "status": "completed",
        "conclusion": conclusion,
        "completed_at": "2026-11-10T00:01:00Z",
        "event": "push",
        "workflow_path": ".github/workflows/v1-ci.yml",
        "tested_sha": HEAD,
        "workflow_run_id": 123,
        "run_attempt": 1,
    } | changes


def all_runs(conclusion="success", **changes):
    return [
        run(conclusion=conclusion, id=19 + idx, name=job_name, **changes)
        for idx, job_name in enumerate(REQUIRED_CI_JOBS)
    ]


class FakeGitHub:
    installation_id = 17

    def __init__(self, runs=None, head=HEAD):
        self.runs = all_runs() if runs is None else runs
        self.head = head
        self.calls = []

    def get_pull_request(self, repo, number):
        self.calls.append("pr")
        return {
            "number": number,
            "base": {"repo": {"full_name": repo}},
            "head": {"sha": self.head},
        }

    def list_check_runs(self, repo, sha):
        self.calls.append(("checks", sha))
        return {"total_count": len(self.runs), "check_runs": self.runs}


def verdict(client=None, **kwargs):
    options = dict(
        allowed_repository=REPO,
        allowed_check_names=frozenset({"Python tests"}),
        failure_history_complete=True,
        previous_failure_for_sha=False,
        observed_at=WHEN,
    )
    options.update(kwargs)
    return verify_ci(request(), client or FakeGitHub(), **options)


def test_c01_true_head_success_and_serializable_evidence():
    client = FakeGitHub()
    ev = verdict(client)
    assert ev.verdict == "SUCCESS" and ev.tested_sha == HEAD
    assert ev.check_run_id == 22 and ev.check_name == "Python tests"
    assert ev.as_dict()["observed_at"] == WHEN.isoformat()
    assert client.calls == ["pr", ("checks", HEAD), "pr"]


@pytest.mark.parametrize(
    "runs,reason",
    [
        ([], "REQUIRED_CHECK_MISSING"),
        (
            [
                run(id=19, name="Python tests"),
                run(id=20, name="PostgreSQL Alembic migration"),
            ],
            "REQUIRED_CHECK_MISSING",
        ),
        ([run(status="queued", conclusion=None)], "CHECK_PENDING"),
        ([run(status="in_progress", conclusion=None)], "CHECK_PENDING"),
        (
            [
                run(id=19, name="Python tests"),
                run(id=20, name="PostgreSQL Alembic migration"),
                run(id=21, name="PostgreSQL dev Compose smoke"),
            ],
            "REQUIRED_CHECK_MISSING",
        ),
        (
            [
                run(id=19, name="Python tests"),
                run(
                    id=20,
                    name="PostgreSQL Alembic migration",
                    status="in_progress",
                    conclusion=None,
                ),
                run(id=21, name="PostgreSQL dev Compose smoke"),
                run(id=22, name="Frontend build & typecheck"),
            ],
            "CHECK_PENDING",
        ),
        (
            [
                run(id=19, name="Python tests"),
                run(id=20, name="PostgreSQL Alembic migration", conclusion="neutral"),
                run(id=21, name="PostgreSQL dev Compose smoke"),
                run(id=22, name="Frontend build & typecheck"),
            ],
            "CHECK_CONCLUSION_UNVERIFIED",
        ),
        (
            [
                run(id=19, name="Python tests"),
                run(id=20, name="PostgreSQL Alembic migration", conclusion=None),
                run(id=21, name="PostgreSQL dev Compose smoke"),
                run(id=22, name="Frontend build & typecheck"),
            ],
            "CHECK_CONCLUSION_UNVERIFIED",
        ),
    ],
)
def test_c02_c07_missing_pending_unaccepted_conclusion(runs, reason):
    ev = verdict(FakeGitHub(runs))
    assert (ev.verdict, ev.reason) == ("BLOCKED", reason)


@pytest.mark.parametrize("bad_conclusion", ["failure", "cancelled", "timed_out"])
@pytest.mark.parametrize("failing_job", REQUIRED_CI_JOBS)
def test_any_required_job_failure_cancelled_or_timed_out_returns_failure(
    bad_conclusion, failing_job
):
    runs = [
        run(
            id=19 + idx,
            name=job_name,
            conclusion=bad_conclusion if job_name == failing_job else "success",
        )
        for idx, job_name in enumerate(REQUIRED_CI_JOBS)
    ]
    ev = verdict(FakeGitHub(runs))
    assert (ev.verdict, ev.reason) == ("FAILURE", "REQUIRED_CHECK_FAILED")


def test_c03_stale_pr_head_blocks_before_check_query():
    client = FakeGitHub(head=OLD)
    ev = verdict(client)
    assert ev.verdict == "BLOCKED" and ev.reason == "PR_HEAD_CHANGED"
    assert client.calls == ["pr"]


def test_c04_only_merge_sha_success_cannot_pass():
    ev = verdict(FakeGitHub([run(head_sha=OLD)]))
    assert ev.verdict == "BLOCKED" and ev.reason == "REQUIRED_CHECK_MISSING"


def test_c05_completed_failure_returned_without_review_count():
    ev = verdict(FakeGitHub([run("failure")]))
    assert ev.verdict == "FAILURE" and ev.reason == "REQUIRED_CHECK_FAILED"
    assert "review" not in ev.as_dict() and "repair" not in ev.as_dict()


def test_c06_failed_then_passed_rerun_on_same_sha_requires_owner():
    ev = verdict(FakeGitHub(all_runs("success")), previous_failure_for_sha=True)
    assert ev.verdict == "BLOCKED" and ev.reason == "SAME_SHA_FAILURE_CONFLICT"
    ev2 = verdict(
        FakeGitHub(
            [
                *all_runs("failure"),
                *[
                    run(conclusion="success", id=30 + idx, name=job_name)
                    for idx, job_name in enumerate(REQUIRED_CI_JOBS)
                ],
            ]
        )
    )
    assert ev2.verdict == "BLOCKED" and ev2.reason == "SAME_SHA_FAILURE_CONFLICT"


def test_c06_unknown_durable_history_is_not_accepted():
    ev = verdict(FakeGitHub(), failure_history_complete=False)
    assert ev.verdict == "BLOCKED" and ev.reason == "DURABLE_HISTORY_UNVERIFIED"


def test_c08_webhook_says_success_but_api_evidence_missing():
    # The verifier intentionally has no webhook argument or interpretation.
    webhook_payload = {"conclusion": "success", "head_sha": HEAD}
    ev = verdict(FakeGitHub([]))
    assert webhook_payload["conclusion"] == "success"
    assert ev.verdict == "BLOCKED"


def test_enriched_actions_provenance_is_recorded():
    ev = verdict(FakeGitHub(all_runs(workflow_run_id=123, run_attempt=2)))
    assert ev.verdict == "SUCCESS"
    assert (ev.workflow_run_id, ev.run_attempt) == (123, 2)


def test_partial_actions_provenance_blocks():
    ev = verdict(FakeGitHub([run(run_attempt=None)]))
    assert (ev.verdict, ev.reason) == ("BLOCKED", "REQUIRED_CHECK_MISSING")


def test_pull_request_check_with_matching_head_passes_and_enforces_strict_binding():
    ev = verdict(FakeGitHub(all_runs(event="pull_request", tested_sha=None)))
    assert (ev.verdict, ev.reason) == ("SUCCESS", "REQUIRED_CHECK_PASSED")
    assert ev.tested_sha == HEAD

    ev_stale = verdict(FakeGitHub([run(event="pull_request", head_sha=OLD)]))
    assert (ev_stale.verdict, ev_stale.reason) == ("BLOCKED", "REQUIRED_CHECK_MISSING")

    ev_wrong_wf = verdict(
        FakeGitHub(
            [run(event="pull_request", workflow_path=".github/workflows/other.yml")]
        )
    )
    assert (ev_wrong_wf.verdict, ev_wrong_wf.reason) == (
        "BLOCKED",
        "REQUIRED_CHECK_MISSING",
    )

    ev_wrong_event = verdict(FakeGitHub([run(event="workflow_dispatch")]))
    assert (ev_wrong_event.verdict, ev_wrong_event.reason) == (
        "BLOCKED",
        "REQUIRED_CHECK_MISSING",
    )

    ev_bad_tested = verdict(FakeGitHub([run(event="pull_request", tested_sha=OLD)]))
    assert (ev_bad_tested.verdict, ev_bad_tested.reason) == (
        "BLOCKED",
        "REQUIRED_CHECK_MISSING",
    )

    ev_conflict = verdict(
        FakeGitHub(all_runs(event="pull_request", conclusion="success")),
        previous_failure_for_sha=True,
    )
    assert (ev_conflict.verdict, ev_conflict.reason) == (
        "BLOCKED",
        "SAME_SHA_FAILURE_CONFLICT",
    )


def test_self_asserted_tested_sha_cannot_pass():
    ev = verdict(FakeGitHub([run(tested_sha=OLD)]))
    assert (ev.verdict, ev.reason) == ("BLOCKED", "REQUIRED_CHECK_MISSING")


def test_check_source_is_pinned_and_cannot_be_spoofed_by_other_app():
    ev = verdict(FakeGitHub([run(app={"slug": "untrusted-bot"})]))
    assert ev.verdict == "BLOCKED"


def test_mismatched_installation_is_rejected():
    client = FakeGitHub()
    client.installation_id = 99
    with pytest.raises(InvalidApplicationRequestError, match="installation mismatch"):
        verdict(client)


def test_unapproved_named_check_or_repo_is_rejected():
    with pytest.raises(InvalidApplicationRequestError, match="unapproved"):
        verify_ci(
            request(check_name="Fake success"),
            FakeGitHub(),
            allowed_repository=REPO,
            allowed_check_names=frozenset({"Python tests"}),
            failure_history_complete=True,
            previous_failure_for_sha=False,
        )


def test_partial_paginated_check_history_blocks():
    class Incomplete(FakeGitHub):
        def list_check_runs(self, repo, sha):
            return {"total_count": 2, "check_runs": [run()]}

    ev = verdict(Incomplete())
    assert ev.verdict == "BLOCKED" and ev.reason == "CHECK_HISTORY_INCOMPLETE"


def test_pr_head_changed_while_querying_prevents_stale_pass():
    class Racy(FakeGitHub):
        def get_pull_request(self, repo, number):
            result = super().get_pull_request(repo, number)
            if self.calls.count("pr") == 2:
                result["head"]["sha"] = OLD
            return result

    ev = verdict(Racy())
    assert ev.verdict == "BLOCKED" and ev.reason == "PR_HEAD_CHANGED_DURING_QUERY"


def test_github_errors_fail_closed():
    class Offline(FakeGitHub):
        def list_check_runs(self, repo, sha):
            raise TimeoutError("unavailable")

    ev = verdict(Offline())
    assert ev.verdict == "BLOCKED" and ev.reason == "GITHUB_READ_UNAVAILABLE"


def test_invalid_sha_rejected():
    with pytest.raises(InvalidApplicationRequestError):
        request(expected_head_sha="main")
