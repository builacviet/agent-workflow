from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from starlette.testclient import TestClient

from agent_workflow.application.exceptions import PersistenceUnavailableError
from agent_workflow.composition.web_api_deps import (
    CISummary,
    DispatchBannerDetail,
    LogEntry,
    TaskLogReader,
)
from agent_workflow.interfaces.web_api.app import create_web_api_app
from agent_workflow.interfaces.web_api.phases import (
    PIPELINE_PHASES,
    aggregate_phase_telemetry,
)


def _basic_auth_header(user: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


class _PhasesFakeBackend:
    def __init__(
        self,
        *,
        task_detail: Any | None = None,
        log_reader: TaskLogReader | None = None,
        raise_on_logs: Exception | None = None,
    ) -> None:
        self._task_detail = task_detail
        self._log_reader = log_reader
        self._raise_on_logs = raise_on_logs

    def get_task_detail(self, task_id: str) -> Any | None:
        if self._task_detail is not None and self._task_detail.task_id == task_id:
            return self._task_detail
        return None

    def read_task_logs(self, task_id: str, *, limit: int = 100) -> list[Any]:
        if self._raise_on_logs is not None:
            raise self._raise_on_logs
        if self._log_reader is not None:
            return self._log_reader.read_task_logs(task_id, limit=limit)
        return []


def test_aggregate_phase_telemetry_empty_returns_six_pending() -> None:
    result = aggregate_phase_telemetry("SH-05-2C", [])
    assert result["task_id"] == "SH-05-2C"
    assert [p["phase"] for p in result["phases"]] == list(PIPELINE_PHASES)
    assert all(p["status"] == "pending" for p in result["phases"])
    assert result["total_duration_ms"] == 0.0
    assert result["total_tokens"] == 0


def test_aggregate_phase_telemetry_parses_completed_started_and_retries() -> None:
    entries = [
        LogEntry(
            ts="2026-12-23T01:00:00Z",
            level="INFO",
            phase="prepare",
            event="phase_completed",
            message=(
                "phase_completed task_id=SH-05-2C phase=prepare "
                "duration_ms=1200.5 outcome=success prompt_chars=500 total_tokens=0"
            ),
        ),
        LogEntry(
            ts="2026-12-23T01:01:00Z",
            level="WARNING",
            phase="code",
            event="phase_completed",
            message=(
                "phase_completed task_id=SH-05-2C phase=code "
                "duration_ms=10000 outcome=timeout prompt_chars=4000 "
                "input_tokens=800 output_tokens=200"
            ),
        ),
        LogEntry(
            ts="2026-12-23T01:02:00Z",
            level="INFO",
            phase="code",
            event="phase_completed",
            message=(
                "phase_completed task_id=SH-05-2C phase=code "
                "duration_ms=15000 outcome=success prompt_chars=4200 total_tokens=1500"
            ),
        ),
        LogEntry(
            ts="2026-12-23T01:03:00Z",
            level="INFO",
            phase="test",
            event="phase_started",
            message="phase_started task_id=SH-05-2C phase=test prompt_chars=1200",
        ),
    ]

    result = aggregate_phase_telemetry("SH-05-2C", entries)
    by_phase = {item["phase"]: item for item in result["phases"]}

    assert by_phase["prepare"]["status"] == "done"
    assert by_phase["prepare"]["duration_ms"] == 1200.5
    assert by_phase["prepare"]["total_tokens"] == 0
    assert by_phase["prepare"]["prompt_chars"] == 500
    assert by_phase["prepare"]["outcome"] == "success"

    assert by_phase["code"]["status"] == "done"
    assert by_phase["code"]["duration_ms"] == 25000.0
    assert by_phase["code"]["total_tokens"] == 2500
    assert by_phase["code"]["prompt_chars"] == 4200
    assert by_phase["code"]["outcome"] == "success"

    assert by_phase["test"]["status"] == "active"
    assert by_phase["test"]["prompt_chars"] == 1200
    assert by_phase["test"]["outcome"] is None

    assert by_phase["publish"]["status"] == "pending"
    assert result["total_duration_ms"] == 26200.5
    assert result["total_tokens"] == 2500


def test_aggregate_phase_telemetry_infers_active_from_detail() -> None:
    detail = SimpleNamespace(
        task_id="SH-05-2C",
        status="AWAITING_HANDOFF",
        latest_dispatch=DispatchBannerDetail(
            dispatch_id="d-1",
            role="dev",
            phase="publish",
            status="DISPATCHED",
            round_number=1,
            input_sha="a" * 40,
            result_sha=None,
            deadline=9999.0,
            detail="running",
        ),
    )
    result = aggregate_phase_telemetry("SH-05-2C", [], task_detail=detail)
    by_phase = {item["phase"]: item for item in result["phases"]}
    assert by_phase["publish"]["status"] == "active"


def test_web_api_get_task_phases_endpoint_and_fail_safe(tmp_path: Path) -> None:
    env = {"ADMIN_UI_USER": "admin", "ADMIN_UI_PASSWORD": "secret"}
    log_file = tmp_path / "controller.jsonl"
    log_file.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "ts": "2026-12-23T02:00:00Z",
                        "level": "INFO",
                        "task_id": "SH-05-2C",
                        "phase": "prepare",
                        "event": "phase_completed",
                        "message": (
                            "phase_completed task_id=SH-05-2C phase=prepare "
                            "duration_ms=850 outcome=success prompt_chars=300 total_tokens=0"
                        ),
                    }
                ),
                json.dumps(
                    {
                        "ts": "2026-12-23T02:01:00Z",
                        "level": "WARNING",
                        "task_id": "SH-05-2C",
                        "phase": "test",
                        "event": "phase_completed",
                        "message": (
                            "phase_completed task_id=SH-05-2C phase=test "
                            "duration_ms=3400 outcome=failed prompt_chars=900 total_tokens=120"
                        ),
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    detail = SimpleNamespace(
        task_id="SH-05-2C",
        status="AWAITING_HANDOFF",
        latest_dispatch=None,
    )
    backend = _PhasesFakeBackend(
        task_detail=detail,
        log_reader=TaskLogReader(controller_log_path=log_file),
    )
    app = create_web_api_app(backend, environ=env)  # type: ignore[arg-type]
    client = TestClient(app)

    # Requires Basic Auth
    assert client.get("/api/tasks/SH-05-2C/phases").status_code == 401

    headers = _basic_auth_header("admin", "secret")
    assert client.get("/api/tasks/UNKNOWN/phases", headers=headers).status_code == 404

    resp = client.get("/api/tasks/SH-05-2C/phases", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["task_id"] == "SH-05-2C"
    assert body["total_duration_ms"] == 4250.0
    assert body["total_tokens"] == 120
    by_phase = {item["phase"]: item for item in body["phases"]}
    assert by_phase["prepare"]["status"] == "done"
    assert by_phase["test"]["status"] == "failed"
    assert by_phase["test"]["outcome"] == "failed"

    # Fail-safe when log backend is unavailable
    degraded_backend = _PhasesFakeBackend(
        task_detail=detail,
        raise_on_logs=PersistenceUnavailableError("loki down"),
    )
    degraded_client = TestClient(create_web_api_app(degraded_backend, environ=env))  # type: ignore[arg-type]
    degraded_resp = degraded_client.get("/api/tasks/SH-05-2C/phases", headers=headers)
    assert degraded_resp.status_code == 200
    degraded_body = degraded_resp.json()
    assert all(item["status"] == "pending" for item in degraded_body["phases"])


def test_aggregate_phase_telemetry_maps_ci_verdict_from_task_detail() -> None:
    success_detail = SimpleNamespace(
        task_id="SH-05-2D",
        status="READY_IN_REVIEW",
        latest_dispatch=None,
        ci_summary=CISummary(
            pr_number=42,
            head_sha="a" * 40,
            verdict="SUCCESS",
            repair_heads=0,
            pr_checked_at=1700000000.0,
            latest_observation_reason="all checks passed",
            latest_observation_at="2026-12-23T02:00:00Z",
        ),
    )
    success_res = aggregate_phase_telemetry("SH-05-2D", [], task_detail=success_detail)
    success_ci = {p["phase"]: p for p in success_res["phases"]}["ci"]
    assert success_ci["status"] == "done"
    assert success_ci["outcome"] == "PASS"

    failure_detail = SimpleNamespace(
        task_id="SH-05-2D",
        status="AWAITING_HANDOFF",
        latest_dispatch=None,
        ci_summary=CISummary(
            pr_number=42,
            head_sha="a" * 40,
            verdict="FAILURE",
            repair_heads=1,
            pr_checked_at=1700000000.0,
            latest_observation_reason="pytest failed",
            latest_observation_at="2026-12-23T02:00:00Z",
        ),
    )
    failure_res = aggregate_phase_telemetry("SH-05-2D", [], task_detail=failure_detail)
    failure_ci = {p["phase"]: p for p in failure_res["phases"]}["ci"]
    assert failure_ci["status"] == "failed"
    assert failure_ci["outcome"] == "FAIL"

    waiting_detail = SimpleNamespace(
        task_id="SH-05-2D",
        status="AWAITING_HANDOFF",
        latest_dispatch=None,
        ci_summary={"verdict": "BLOCKED"},
    )
    waiting_res = aggregate_phase_telemetry("SH-05-2D", [], task_detail=waiting_detail)
    waiting_ci = {p["phase"]: p for p in waiting_res["phases"]}["ci"]
    assert waiting_ci["status"] == "active"
    assert waiting_ci["outcome"] == "WAIT"

    escalated_detail = SimpleNamespace(
        task_id="SH-05-2D",
        status="ESCALATED",
        latest_dispatch=None,
        ci_summary={"verdict": "BLOCKED"},
    )
    escalated_res = aggregate_phase_telemetry(
        "SH-05-2D", [], task_detail=escalated_detail
    )
    escalated_ci = {p["phase"]: p for p in escalated_res["phases"]}["ci"]
    assert escalated_ci["status"] == "pending"
    assert escalated_ci["outcome"] == "WAIT"


def test_web_api_get_task_phases_includes_ci_verdict() -> None:
    env = {"ADMIN_UI_USER": "admin", "ADMIN_UI_PASSWORD": "secret"}
    headers = _basic_auth_header("admin", "secret")
    detail = SimpleNamespace(
        task_id="SH-05-2D",
        status="READY_IN_REVIEW",
        latest_dispatch=None,
        ci_summary=CISummary(
            pr_number=99,
            head_sha="b" * 40,
            verdict="SUCCESS",
            repair_heads=0,
            pr_checked_at=1700000000.0,
            latest_observation_reason=None,
            latest_observation_at=None,
        ),
    )
    backend = _PhasesFakeBackend(task_detail=detail)
    client = TestClient(create_web_api_app(backend, environ=env))  # type: ignore[arg-type]

    resp = client.get("/api/tasks/SH-05-2D/phases", headers=headers)
    assert resp.status_code == 200
    by_phase = {item["phase"]: item for item in resp.json()["phases"]}
    assert by_phase["ci"]["status"] == "done"
    assert by_phase["ci"]["outcome"] == "PASS"
