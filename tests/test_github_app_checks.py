"""Offline V1-03C GitHub App adapter and exact-SHA pagination checks."""

import pytest

from agent_workflow.application.ci.dtos import CiRequest
from agent_workflow.application.ci.verification import verify_ci
from agent_workflow.domain.ci_evidence import REQUIRED_CI_JOBS
from agent_workflow.infrastructure.ci.github_checks import ControllerChecksClient
from agent_workflow.infrastructure.ci.github_ci_types import (
    DECISIVE_CONCLUSIONS,
    GitHubCheckConclusion,
    GitHubRunStatus,
)
from agent_workflow.infrastructure.github.app_token import ControllerAppToken
from agent_workflow.infrastructure.github.client import GitHubClient

SHA = "a" * 40
REPO = "builacviet/agent-workflow"


def test_controller_app_config_requires_ids_and_absolute_pem(tmp_path):
    request_json = GitHubClient().request_json
    with pytest.raises(ValueError):
        ControllerAppToken(
            app_id=0,
            installation_id=12,
            pem_path=tmp_path / "key.pem",
            request_json=request_json,
        )
    with pytest.raises(ValueError):
        ControllerAppToken(
            app_id=1, installation_id=12, pem_path="key.pem", request_json=request_json
        )


def test_app_adapter_paginates_all_checks_before_verdict():
    calls = []

    def api(method, path, token):
        assert token == "installation-token"
        calls.append((method, path))
        if "/pulls/" in path:
            return {
                "number": 3,
                "base": {"repo": {"full_name": REPO}},
                "head": {"sha": SHA},
            }
        if "/actions/runs?" in path:
            return {
                "total_count": 1,
                "workflow_runs": [
                    {
                        "id": 456,
                        "check_suite_id": 456,
                        "run_attempt": 1,
                        "event": "push",
                        "head_sha": SHA,
                        "name": "V1 CI",
                        "path": ".github/workflows/v1-ci.yml",
                        "repository": {"full_name": REPO},
                        "status": "completed",
                        "conclusion": "success",
                    }
                ],
            }
        page = int(path.split("page=")[-1])
        chunk = list(range(100)) if page == 1 else [100]
        if "/actions/runs/456/jobs?" in path:
            jobs = [
                {
                    "id": n + 1,
                    "name": "Python tests" if n == 0 else f"Extra job {n}",
                    "head_sha": SHA,
                    "run_id": 456,
                    "run_attempt": 1,
                    "workflow_name": "V1 CI",
                    "status": "completed",
                    "conclusion": "success",
                }
                for n in chunk
            ]
            if page == 2:
                jobs.extend(
                    [
                        {
                            "id": 201,
                            "name": "PostgreSQL Alembic migration",
                            "head_sha": SHA,
                            "run_id": 456,
                            "run_attempt": 1,
                            "workflow_name": "V1 CI",
                            "status": "completed",
                            "conclusion": "success",
                        },
                        {
                            "id": 202,
                            "name": "PostgreSQL dev Compose smoke",
                            "head_sha": SHA,
                            "run_id": 456,
                            "run_attempt": 1,
                            "workflow_name": "V1 CI",
                            "status": "completed",
                            "conclusion": "success",
                        },
                        {
                            "id": 203,
                            "name": "Frontend build & typecheck",
                            "head_sha": SHA,
                            "run_id": 456,
                            "run_attempt": 1,
                            "workflow_name": "V1 CI",
                            "status": "completed",
                            "conclusion": "success",
                        },
                    ]
                )
            return {
                "total_count": 104,
                "jobs": jobs,
            }
        assert "/check-runs?" in path and "filter=all" in path
        check_runs = [
            {
                "id": n + 1,
                "name": "Python tests" if n == 0 else f"Extra job {n}",
                "head_sha": SHA,
                "check_suite": {"id": 456},
                "app": {"slug": "github-actions"},
                "status": "completed",
                "conclusion": "success",
                "completed_at": "2026-11-10T00:00:00Z",
            }
            for n in chunk
        ]
        if page == 2:
            check_runs.extend(
                [
                    {
                        "id": 201,
                        "name": "PostgreSQL Alembic migration",
                        "head_sha": SHA,
                        "check_suite": {"id": 456},
                        "app": {"slug": "github-actions"},
                        "status": "completed",
                        "conclusion": "success",
                        "completed_at": "2026-11-10T00:00:00Z",
                    },
                    {
                        "id": 202,
                        "name": "PostgreSQL dev Compose smoke",
                        "head_sha": SHA,
                        "check_suite": {"id": 456},
                        "app": {"slug": "github-actions"},
                        "status": "completed",
                        "conclusion": "success",
                        "completed_at": "2026-11-10T00:00:00Z",
                    },
                    {
                        "id": 203,
                        "name": "Frontend build & typecheck",
                        "head_sha": SHA,
                        "check_suite": {"id": 456},
                        "app": {"slug": "github-actions"},
                        "status": "completed",
                        "conclusion": "success",
                        "completed_at": "2026-11-10T00:00:00Z",
                    },
                ]
            )
        return {
            "total_count": 104,
            "check_runs": check_runs,
        }

    checks = ControllerChecksClient(
        installation_id=17,
        token_provider=lambda: "installation-token",
        request_json=api,
    )
    evidence = verify_ci(
        CiRequest("task-1", REPO, 17, 3, SHA, "Python tests"),
        checks,
        allowed_repository=REPO,
        allowed_check_names=frozenset({"Python tests"}),
        failure_history_complete=True,
        previous_failure_for_sha=False,
    )
    assert evidence.verdict == "SUCCESS"
    assert len([path for _, path in calls if "/check-runs?" in path]) == 2
    assert len([path for _, path in calls if "/jobs?" in path]) == 2
    assert evidence.workflow_run_id == 456 and evidence.run_attempt == 1


def test_incomplete_page_cannot_mark_ci_success():
    calls = []

    def api(method, path, token):
        calls.append(path)
        if "/pulls/" in path:
            return {
                "number": 3,
                "base": {"repo": {"full_name": REPO}},
                "head": {"sha": SHA},
            }
        return {"total_count": 101, "check_runs": []}

    checks = ControllerChecksClient(
        installation_id=17,
        token_provider=lambda: "tok",
        request_json=api,
    )
    evidence = verify_ci(
        CiRequest("task-1", REPO, 17, 3, SHA, "Python tests"),
        checks,
        allowed_repository=REPO,
        allowed_check_names=frozenset({"Python tests"}),
        failure_history_complete=True,
        previous_failure_for_sha=False,
    )
    assert (evidence.verdict, evidence.reason) == ("BLOCKED", "GITHUB_READ_UNAVAILABLE")


def test_wrong_repository_and_untrusted_installation_rejected():
    request_json = GitHubClient().request_json
    checks = ControllerChecksClient(
        installation_id=17, token_provider=lambda: "tok", request_json=request_json
    )
    with pytest.raises(OSError):
        checks.get_pull_request("wrong/repo", 1)
    with pytest.raises(OSError):
        checks.list_check_runs("wrong/repo", SHA)
    with pytest.raises(ValueError):
        ControllerChecksClient(
            installation_id=17,
            token_provider=lambda: "tok",
            repository="wrong/repo",
            request_json=request_json,
        )


def test_token_provider_missing_pem_fails_closed(tmp_path):
    tokens = ControllerAppToken(
        app_id=1,
        installation_id=2,
        pem_path=tmp_path / "absent.pem",
        request_json=GitHubClient().request_json,
    )
    with pytest.raises(OSError, match="authentication unavailable"):
        tokens()


def test_push_run_missing_and_merge_only_checks_cannot_open_gate():
    def api(method, path, token):
        if "/actions/runs?" in path:
            return {"total_count": 0, "workflow_runs": []}
        if "/check-runs?" in path:
            return {
                "total_count": 1,
                "check_runs": [
                    {
                        "id": 20,
                        "name": "Python tests",
                        "head_sha": SHA,
                        "check_suite": {"id": 22},
                        "app": {"slug": "github-actions"},
                        "status": "completed",
                        "conclusion": "success",
                        "completed_at": "2026-11-10T00:00:00Z",
                    }
                ],
            }
        return {
            "number": 3,
            "base": {"repo": {"full_name": REPO}},
            "head": {"sha": SHA},
        }

    checks = ControllerChecksClient(
        installation_id=17,
        token_provider=lambda: "tok",
        request_json=api,
    )
    ev = verify_ci(
        CiRequest("task-1", REPO, 17, 3, SHA, "Python tests"),
        checks,
        allowed_repository=REPO,
        allowed_check_names=frozenset({"Python tests"}),
        failure_history_complete=True,
        previous_failure_for_sha=False,
    )
    assert (ev.verdict, ev.reason) == ("BLOCKED", "REQUIRED_CHECK_MISSING")


def _n1_history_verdict(history):
    """Exercise real Actions↔Checks adapter joins, including old rerun attempts."""

    def api(method, path, token):
        assert method == "GET" and token == "tok"
        if "/pulls/" in path:
            return {
                "number": 3,
                "base": {"repo": {"full_name": REPO}},
                "head": {"sha": SHA},
            }
        if "/commits/" in path and "/check-runs?" in path:
            checks = []
            for run in history:
                for job_id, job_attempt, conclusion in run["jobs"]:
                    for idx, job_name in enumerate(REQUIRED_CI_JOBS):
                        checks.append(
                            {
                                "id": job_id * 10 + idx,
                                "name": job_name,
                                "head_sha": SHA,
                                "check_suite": {"id": run["id"] + 1000},
                                "app": {"slug": "github-actions"},
                                "status": "completed",
                                "conclusion": conclusion,
                                "completed_at": "2026-11-11T00:00:00Z",
                            }
                        )
            return {"total_count": len(checks), "check_runs": checks}
        if "/actions/runs?" in path:
            runs = []
            for run in history:
                runs.append(
                    {
                        "id": run["id"],
                        "check_suite_id": run["id"] + 1000,
                        "run_attempt": run["attempt"],
                        "event": "push",
                        "head_sha": SHA,
                        "name": "V1 CI",
                        "path": ".github/workflows/v1-ci.yml",
                        "repository": {"full_name": REPO},
                        "status": run.get("status", "completed"),
                        "conclusion": run["conclusion"],
                    }
                )
            return {"total_count": len(runs), "workflow_runs": runs}
        if "/actions/runs/" in path and "/jobs?" in path:
            run_id = int(path.split("/actions/runs/")[1].split("/")[0])
            run = next(r for r in history if r["id"] == run_id)
            jobs = [
                {
                    "id": job_id * 10 + idx,
                    "name": job_name,
                    "head_sha": SHA,
                    "run_id": run_id,
                    "run_attempt": job_attempt,
                    "workflow_name": "V1 CI",
                    "status": "completed",
                    "conclusion": conclusion,
                }
                for job_id, job_attempt, conclusion in run["jobs"]
                for idx, job_name in enumerate(REQUIRED_CI_JOBS)
            ]
            return {"total_count": len(jobs), "jobs": jobs}
        raise AssertionError("unexpected trusted API path: " + path)

    client = ControllerChecksClient(
        installation_id=17,
        token_provider=lambda: "tok",
        request_json=api,
    )
    return verify_ci(
        CiRequest("task-n1", REPO, 17, 3, SHA, "Python tests"),
        client,
        allowed_repository=REPO,
        allowed_check_names=frozenset({"Python tests"}),
        failure_history_complete=True,
        previous_failure_for_sha=False,
    )


@pytest.mark.parametrize("cancel_conclusion", ["cancelled", "timed_out"])
def test_n1_cancelled_or_timed_out_job_recovers_on_green_rerun(cancel_conclusion):
    # GitHub Actions re-runs reuse a run id but increment run_attempt.
    run = {
        "id": 501,
        "attempt": 1,
        "conclusion": cancel_conclusion,
        "jobs": [(601, 1, cancel_conclusion)],
    }
    ev = _n1_history_verdict([run])
    assert (ev.verdict, ev.reason) == ("BLOCKED", "REQUIRED_CHECK_MISSING")
    run["attempt"] = 2
    run["conclusion"] = "success"
    run["jobs"].append((602, 2, "success"))
    recovered = _n1_history_verdict([run])
    assert (recovered.verdict, recovered.reason) == ("SUCCESS", "REQUIRED_CHECK_PASSED")
    assert (recovered.check_run_id, recovered.run_attempt) == (6023, 2)


def test_n1_cancelled_run_without_allocated_job_does_not_wedge_other_run():
    cancelled = {"id": 501, "attempt": 1, "conclusion": "cancelled", "jobs": []}
    green = {
        "id": 502,
        "attempt": 1,
        "conclusion": "success",
        "jobs": [(603, 1, "success")],
    }
    ev = _n1_history_verdict([cancelled, green])
    assert (ev.verdict, ev.reason) == ("SUCCESS", "REQUIRED_CHECK_PASSED")


def test_n1_failed_job_plus_green_rerun_is_still_same_sha_conflict():
    run = {
        "id": 501,
        "attempt": 2,
        "conclusion": "success",
        "jobs": [(601, 1, "failure"), (602, 2, "success")],
    }
    ev = _n1_history_verdict([run])
    assert (ev.verdict, ev.reason) == ("BLOCKED", "SAME_SHA_FAILURE_CONFLICT")


def test_n1_failed_job_remains_sticky_after_newer_cancelled_attempt():
    # A cancelled latest run must never erase a verified earlier test failure.
    run = {
        "id": 501,
        "attempt": 2,
        "conclusion": "cancelled",
        "jobs": [(601, 1, "failure"), (602, 2, "cancelled")],
    }
    ev = _n1_history_verdict([run])
    assert (ev.verdict, ev.reason) == ("FAILURE", "REQUIRED_CHECK_FAILED")


def test_n1_unfinished_workflow_still_blocks_even_with_old_green_evidence():
    green = {
        "id": 501,
        "attempt": 1,
        "conclusion": "success",
        "jobs": [(601, 1, "success")],
    }
    pending = {
        "id": 502,
        "attempt": 1,
        "status": "in_progress",
        "conclusion": None,
        "jobs": [],
    }
    ev = _n1_history_verdict([green, pending])
    assert (ev.verdict, ev.reason) == ("BLOCKED", "GITHUB_READ_UNAVAILABLE")


@pytest.mark.parametrize("job_conclusion", ["cancelled", "timed_out", "skipped"])
def test_n1_latest_job_non_verdict_never_reuses_old_success(job_conclusion):
    # A 'success' workflow run is not proof that the latest required job ran.
    run = {
        "id": 501,
        "attempt": 2,
        "conclusion": "success",
        "jobs": [(601, 1, "success"), (602, 2, job_conclusion)],
    }
    ev = _n1_history_verdict([run])
    assert (ev.verdict, ev.reason) == ("BLOCKED", "GITHUB_READ_UNAVAILABLE")


@pytest.mark.parametrize(
    "workflow_conclusion,latest_job_conclusion",
    [
        ("success", "failure"),
        ("failure", "success"),
        ("failure", "cancelled"),
    ],
)
def test_n1_latest_job_workflow_conclusion_mismatch_blocks(
    workflow_conclusion,
    latest_job_conclusion,
):
    run = {
        "id": 501,
        "attempt": 2,
        "conclusion": workflow_conclusion,
        "jobs": [(601, 1, "success"), (602, 2, latest_job_conclusion)],
    }
    ev = _n1_history_verdict([run])
    assert (ev.verdict, ev.reason) == ("BLOCKED", "GITHUB_READ_UNAVAILABLE")


def test_n1_completed_success_without_latest_required_job_cannot_reuse_old():
    run = {
        "id": 501,
        "attempt": 2,
        "conclusion": "success",
        "jobs": [(601, 1, "success")],
    }
    ev = _n1_history_verdict([run])
    assert (ev.verdict, ev.reason) == ("BLOCKED", "GITHUB_READ_UNAVAILABLE")


def test_github_ci_wire_enum_contract_and_decisive_policy():
    # API fixtures deliberately use raw strings: production receives JSON text.
    assert isinstance(GitHubCheckConclusion.SUCCESS, str)
    assert GitHubCheckConclusion.SUCCESS == "success"
    assert GitHubCheckConclusion.FAILURE == "failure"
    assert GitHubRunStatus.COMPLETED == "completed"
    assert DECISIVE_CONCLUSIONS == {"success", "failure"}
    assert GitHubCheckConclusion.CANCELLED not in DECISIVE_CONCLUSIONS
    assert GitHubCheckConclusion.TIMED_OUT not in DECISIVE_CONCLUSIONS
    assert GitHubCheckConclusion.SKIPPED not in DECISIVE_CONCLUSIONS


def test_app_adapter_accepts_pull_request_event_with_exact_head_and_ignores_other_events():
    def api(method, path, token):
        assert method == "GET" and token == "tok"
        if "/pulls/" in path:
            return {
                "number": 3,
                "base": {"repo": {"full_name": REPO}},
                "head": {"sha": SHA},
            }
        if "/commits/" in path and "/check-runs?" in path:
            return {
                "total_count": len(REQUIRED_CI_JOBS),
                "check_runs": [
                    {
                        "id": 701 + idx,
                        "name": job_name,
                        "head_sha": SHA,
                        "check_suite": {"id": 801},
                        "app": {"slug": "github-actions"},
                        "status": "completed",
                        "conclusion": "success",
                        "completed_at": "2026-11-11T00:00:00Z",
                    }
                    for idx, job_name in enumerate(REQUIRED_CI_JOBS)
                ],
            }
        if "/actions/runs?" in path:
            return {
                "total_count": 2,
                "workflow_runs": [
                    {
                        "id": 900,
                        "check_suite_id": 800,
                        "run_attempt": 1,
                        "event": "workflow_dispatch",
                        "head_sha": SHA,
                        "name": "V1 CI",
                        "path": ".github/workflows/v1-ci.yml",
                        "repository": {"full_name": REPO},
                        "status": "completed",
                        "conclusion": "success",
                    },
                    {
                        "id": 901,
                        "check_suite_id": 801,
                        "run_attempt": 1,
                        "event": "pull_request",
                        "head_sha": SHA,
                        "name": "V1 CI",
                        "path": ".github/workflows/v1-ci.yml",
                        "repository": {"full_name": REPO},
                        "status": "completed",
                        "conclusion": "success",
                    },
                ],
            }
        if "/actions/runs/901/jobs?" in path:
            return {
                "total_count": len(REQUIRED_CI_JOBS),
                "jobs": [
                    {
                        "id": 701 + idx,
                        "name": job_name,
                        "head_sha": SHA,
                        "run_id": 901,
                        "run_attempt": 1,
                        "workflow_name": "V1 CI",
                        "status": "completed",
                        "conclusion": "success",
                    }
                    for idx, job_name in enumerate(REQUIRED_CI_JOBS)
                ],
            }
        raise AssertionError("unexpected trusted API path: " + path)

    client = ControllerChecksClient(
        installation_id=17,
        token_provider=lambda: "tok",
        request_json=api,
    )
    ev = verify_ci(
        CiRequest("task-pr", REPO, 17, 3, SHA, "Python tests"),
        client,
        allowed_repository=REPO,
        allowed_check_names=frozenset({"Python tests"}),
        failure_history_complete=True,
        previous_failure_for_sha=False,
    )
    assert (ev.verdict, ev.reason) == ("SUCCESS", "REQUIRED_CHECK_PASSED")
    assert ev.tested_sha == SHA
    assert (ev.workflow_run_id, ev.run_attempt) == (901, 1)


def test_app_adapter_reports_failure_when_postgres_job_fails_and_other_jobs_pass():
    conclusions = {
        "Python tests": "success",
        "PostgreSQL Alembic migration": "failure",
        "PostgreSQL dev Compose smoke": "success",
        "Frontend build & typecheck": "success",
    }

    def api(method, path, token):
        assert method == "GET" and token == "tok"
        if "/pulls/" in path:
            return {
                "number": 3,
                "base": {"repo": {"full_name": REPO}},
                "head": {"sha": SHA},
            }
        if "/commits/" in path and "/check-runs?" in path:
            return {
                "total_count": len(REQUIRED_CI_JOBS),
                "check_runs": [
                    {
                        "id": 701 + idx,
                        "name": job_name,
                        "head_sha": SHA,
                        "check_suite": {"id": 801},
                        "app": {"slug": "github-actions"},
                        "status": "completed",
                        "conclusion": conclusions[job_name],
                        "completed_at": "2026-11-11T00:00:00Z",
                    }
                    for idx, job_name in enumerate(REQUIRED_CI_JOBS)
                ],
            }
        if "/actions/runs?" in path:
            return {
                "total_count": 1,
                "workflow_runs": [
                    {
                        "id": 901,
                        "check_suite_id": 801,
                        "run_attempt": 1,
                        "event": "pull_request",
                        "head_sha": SHA,
                        "name": "V1 CI",
                        "path": ".github/workflows/v1-ci.yml",
                        "repository": {"full_name": REPO},
                        "status": "completed",
                        "conclusion": "failure",
                    }
                ],
            }
        if "/actions/runs/901/jobs?" in path:
            return {
                "total_count": len(REQUIRED_CI_JOBS),
                "jobs": [
                    {
                        "id": 701 + idx,
                        "name": job_name,
                        "head_sha": SHA,
                        "run_id": 901,
                        "run_attempt": 1,
                        "workflow_name": "V1 CI",
                        "status": "completed",
                        "conclusion": conclusions[job_name],
                        "steps": (
                            [
                                {
                                    "name": "Apply Alembic migrations",
                                    "conclusion": "failure",
                                }
                            ]
                            if conclusions[job_name] == "failure"
                            else [{"name": "Run", "conclusion": "success"}]
                        ),
                    }
                    for idx, job_name in enumerate(REQUIRED_CI_JOBS)
                ],
            }
        raise AssertionError("unexpected trusted API path: " + path)

    client = ControllerChecksClient(
        installation_id=17,
        token_provider=lambda: "tok",
        request_json=api,
    )
    ev = verify_ci(
        CiRequest("task-pg-fail", REPO, 17, 3, SHA, "Python tests"),
        client,
        allowed_repository=REPO,
        allowed_check_names=frozenset({"Python tests"}),
        failure_history_complete=True,
        previous_failure_for_sha=False,
    )
    assert (ev.verdict, ev.reason) == ("FAILURE", "REQUIRED_CHECK_FAILED")
    listed = client.list_check_runs(REPO, SHA)["check_runs"]
    failed = [r for r in listed if r["name"] == "PostgreSQL Alembic migration"]
    assert len(failed) == 1
    assert failed[0]["failed_steps"] == ["Apply Alembic migrations"]


def test_app_adapter_blocks_when_required_job_missing_from_success_workflow():
    partial_jobs = ("Python tests", "PostgreSQL Alembic migration")

    def api(method, path, token):
        if "/pulls/" in path:
            return {
                "number": 3,
                "base": {"repo": {"full_name": REPO}},
                "head": {"sha": SHA},
            }
        if "/commits/" in path and "/check-runs?" in path:
            return {
                "total_count": 2,
                "check_runs": [
                    {
                        "id": 701 + idx,
                        "name": job_name,
                        "head_sha": SHA,
                        "check_suite": {"id": 801},
                        "app": {"slug": "github-actions"},
                        "status": "completed",
                        "conclusion": "success",
                        "completed_at": "2026-11-11T00:00:00Z",
                    }
                    for idx, job_name in enumerate(partial_jobs)
                ],
            }
        if "/actions/runs?" in path:
            return {
                "total_count": 1,
                "workflow_runs": [
                    {
                        "id": 901,
                        "check_suite_id": 801,
                        "run_attempt": 1,
                        "event": "push",
                        "head_sha": SHA,
                        "name": "V1 CI",
                        "path": ".github/workflows/v1-ci.yml",
                        "repository": {"full_name": REPO},
                        "status": "completed",
                        "conclusion": "success",
                    }
                ],
            }
        if "/actions/runs/901/jobs?" in path:
            return {
                "total_count": 2,
                "jobs": [
                    {
                        "id": 701 + idx,
                        "name": job_name,
                        "head_sha": SHA,
                        "run_id": 901,
                        "run_attempt": 1,
                        "workflow_name": "V1 CI",
                        "status": "completed",
                        "conclusion": "success",
                    }
                    for idx, job_name in enumerate(partial_jobs)
                ],
            }
        raise AssertionError("unexpected trusted API path: " + path)

    client = ControllerChecksClient(
        installation_id=17,
        token_provider=lambda: "tok",
        request_json=api,
    )
    ev = verify_ci(
        CiRequest("task-missing", REPO, 17, 3, SHA, "Python tests"),
        client,
        allowed_repository=REPO,
        allowed_check_names=frozenset({"Python tests"}),
        failure_history_complete=True,
        previous_failure_for_sha=False,
    )
    assert (ev.verdict, ev.reason) == ("BLOCKED", "GITHUB_READ_UNAVAILABLE")


def test_main_head_reader_and_guard_fence_both_sides():
    from unittest.mock import Mock, call

    from agent_workflow.infrastructure.ci.guarded_adapters import GuardedCiChecks

    request = Mock(return_value={"object": {"sha": SHA}})
    client = ControllerChecksClient(
        installation_id=17, token_provider=lambda: "token", request_json=request
    )
    owner = Mock()
    guarded = GuardedCiChecks(client, owner)
    assert guarded.get_main_head_sha(REPO) == SHA
    request.assert_called_once_with("GET", f"/repos/{REPO}/git/ref/heads/main", "token")
    assert owner.call_args_list == [call(), call()]
    owner.side_effect = PermissionError("lost")
    with pytest.raises(PermissionError):
        guarded.get_main_head_sha(REPO)
    assert request.call_count == 1


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"object": None},
        {"object": {"sha": None}},
        {"object": {"sha": "A" * 40}},
        {"object": {"sha": "bad"}},
    ],
)
def test_main_head_reader_rejects_malformed_payload(payload):
    client = ControllerChecksClient(
        installation_id=17,
        token_provider=lambda: "token",
        request_json=lambda *_: payload,
    )
    with pytest.raises(OSError):
        client.get_main_head_sha(REPO)
    with pytest.raises(OSError):
        client.get_main_head_sha("other/repo")
