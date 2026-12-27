"""Typed boundary, wire compatibility and credential resource regressions."""

import json
from dataclasses import asdict, replace
from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_workflow.application.exceptions import (
    RuntimeAdmissionError,
    RuntimeContractError,
    RuntimeExecutionError,
)
from agent_workflow.domain.exceptions import BusinessRuleError, DomainError
from agent_workflow.domain.workflow_identity import REPOSITORY
from agent_workflow.workers.trusted_git import composition, main
from agent_workflow.workers.trusted_git.application.contracts import (
    Missing,
    PrepareContext,
    PrepareRequest,
    PrepareResult,
    PublishResult,
)
from agent_workflow.workers.trusted_git.application.prepare import PrepareUseCase
from agent_workflow.workers.trusted_git.application.publish import PublishUseCase


def prepare(worker, data, app):
    """Run a typed use case through the same decoder as Presentation."""
    return worker.create_prepare(app, worker.ROOT).execute(main.decode_prepare(data))


def publish(worker, data, app):
    result = worker.create_publish(app, worker.ROOT).execute(main.decode_publish(data))
    (worker.ROOT / "result.json").write_text(json.dumps(asdict(result)))
    return result


def envelope():
    return {
        "context": {
            "repository": REPOSITORY,
            "task_id": "TASK",
            "branch": "codex/test",
            "base_sha": "a" * 40,
            "context_paths": ["docs/handoff.md"],
            "current_head_sha": None,
            "status": "READY",
            "completed_review_rounds": 0,
        },
        "input_sha": "a" * 40,
        "write_paths": ["src", "docs"],
        "handoff_path": "docs/handoff.md",
        "test_summary": "pytest exit 0",
        "app_id": 1,
        "installation_id": 2,
        "bot_id": 123,
        "app_slug": "fixture-app",
        "deadline": 200.0,
    }


@pytest.mark.parametrize("phase", ["prepare", "publish"])
@pytest.mark.parametrize(
    "key,value",
    [
        ("context", None),
        ("context", []),
        ("input_sha", True),
        ("input_sha", "A" * 40),
        ("app_id", True),
        ("bot_id", 0),
        ("installation_id", "2"),
        ("app_slug", "Bad Slug"),
        ("deadline", True),
        ("deadline", float("nan")),
        ("deadline", "200"),
    ],
)
def test_malformed_wire_rejected_before_credentials(monkeypatch, phase, key, value):
    data = envelope() | {key: value}
    scope = Mock(side_effect=AssertionError("credential scope reached"))
    monkeypatch.setattr(main, "worker_scope", scope)
    monkeypatch.setattr(main.sys, "argv", ["trusted_git", phase])
    monkeypatch.setattr(main.sys, "stdin", StringIO(json.dumps(data)))
    with pytest.raises((RuntimeContractError, BusinessRuleError)):
        main.main()
    scope.assert_not_called()


@pytest.mark.parametrize(
    "key,value",
    [
        ("write_paths", "src"),
        ("write_paths", [True]),
        ("handoff_path", None),
        ("test_summary", 123),
        ("test_summary", " "),
    ],
)
def test_publish_wire_shape_rejected_before_credentials(monkeypatch, key, value):
    monkeypatch.setattr(main.sys, "argv", ["trusted_git", "publish"])
    monkeypatch.setattr(
        main.sys, "stdin", StringIO(json.dumps(envelope() | {key: value}))
    )
    scope = Mock()
    monkeypatch.setattr(main, "worker_scope", scope)
    with pytest.raises(RuntimeContractError):
        main.main()
    scope.assert_not_called()


@pytest.mark.parametrize("phase", ["prepare", "publish"])
def test_direct_typed_request_validates_before_any_effect(tmp_path, phase):
    effect = Mock(side_effect=AssertionError("effect reached"))
    if phase == "prepare":
        case = PrepareUseCase(
            identity=effect,
            prepare_source=effect,
            verify=effect,
        )
        request = PrepareRequest(
            PrepareContext(REPOSITORY, "codex/test", "bad"), "a" * 40
        )
    else:
        case = PublishUseCase(
            client=effect,
            workspace=effect,
            writable=effect,
            verify=effect,
        )
        request = replace(main.decode_publish(envelope()), write_paths=["src"])
    with pytest.raises((RuntimeContractError, BusinessRuleError)):
        case.execute(request)
    effect.assert_not_called()
    assert effect.mock_calls == []
    assert list(tmp_path.iterdir()) == []


def test_wire_decoding_is_immutable_and_preserves_missing_null_and_zero():
    data = envelope()
    request = main.decode_publish(data)
    data["context"]["context_paths"].append("other")
    data["write_paths"].append("other")
    assert request.write_paths == ("src", "docs")
    assert request.context.context_paths == ("docs/handoff.md",)
    assert request.context.current_head_sha is None
    assert type(request.context.completed_review_rounds) is int
    del data["context"]["current_head_sha"]
    assert main.decode_publish(data).context.current_head_sha is Missing.VALUE
    data["context"]["completed_review_rounds"] = False
    with pytest.raises(RuntimeContractError):
        main.decode_publish(data)


@pytest.mark.parametrize("phase", ["prepare", "publish"])
@pytest.mark.parametrize("failure", [None, "execute", "deadline", "serialize"])
def test_presentation_invokes_use_case_and_revokes_on_exit(
    monkeypatch, tmp_path, phase, failure
):
    events = []
    app = SimpleNamespace(revoke=lambda: events.append("revoke"))
    monkeypatch.setattr(
        composition, "GitHubApp", lambda *_: events.append("construct") or app
    )
    from contextlib import contextmanager

    @contextmanager
    def budget(deadline):
        assert deadline == 200
        events.append("budget")
        if failure == "deadline":
            raise TimeoutError("deadline")
        try:
            yield
        finally:
            events.append("budget-exit")

    monkeypatch.setattr(composition, "dispatch_budget", budget)
    result = PublishResult(
        "TASK",
        REPOSITORY,
        "codex/test",
        "a" * 40,
        "b" * 40,
        "a" * 40,
        f"https://github.com/{REPOSITORY}/pull/7",
    )

    def execute(request):
        events.append("execute")
        assert request == (
            main.decode_prepare(envelope())
            if phase == "prepare"
            else main.decode_publish(envelope())
        )
        if failure == "execute":
            raise RuntimeContractError("uncertain")
        return PrepareResult() if phase == "prepare" else result

    monkeypatch.setattr(
        main, "create_" + phase, lambda supplied, root: SimpleNamespace(execute=execute)
    )
    monkeypatch.setattr(main, "ROOT", tmp_path)
    monkeypatch.setattr(main.sys, "argv", ["trusted_git", phase])
    monkeypatch.setattr(main.sys, "stdin", StringIO(json.dumps(envelope())))
    if failure == "serialize" and phase == "publish":
        (tmp_path / "result.json").mkdir()
    if (
        failure in {"execute", "deadline"}
        or failure == "serialize"
        and phase == "publish"
    ):
        with pytest.raises((RuntimeContractError, TimeoutError, OSError)):
            main.main()
    else:
        main.main()
    assert events[-1] == "revoke"
    assert events.count("revoke") == 1
    if failure == "deadline":
        assert "execute" not in events
    if phase == "publish" and failure is None:
        assert json.loads((tmp_path / "result.json").read_text()) == asdict(result)
    elif failure != "serialize":
        assert not (tmp_path / "result.json").exists()


@pytest.mark.parametrize("phase", ["prepare", "publish"])
@pytest.mark.parametrize(
    "key",
    [
        "context",
        "input_sha",
        "app_id",
        "installation_id",
        "app_slug",
        "bot_id",
        "deadline",
    ],
)
def test_missing_required_wire_field_never_opens_credentials(monkeypatch, phase, key):
    data = envelope()
    del data[key]
    scope = Mock()
    monkeypatch.setattr(main, "worker_scope", scope)
    monkeypatch.setattr(main.sys, "argv", ["trusted_git", phase])
    monkeypatch.setattr(main.sys, "stdin", StringIO(json.dumps(data)))
    with pytest.raises((RuntimeContractError, BusinessRuleError)):
        main.main()
    scope.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("context_paths", "docs/handoff.md"),
        ("context_paths", [False]),
        ("task_id", None),
        ("branch", 123),
        ("base_sha", None),
        ("current_head_sha", True),
        ("status", False),
        ("completed_review_rounds", None),
        ("completed_review_rounds", False),
    ],
)
def test_malformed_publish_context_never_opens_credentials(monkeypatch, field, value):
    data = envelope()
    data["context"][field] = value
    scope = Mock()
    monkeypatch.setattr(main, "worker_scope", scope)
    monkeypatch.setattr(main.sys, "argv", ["trusted_git", "publish"])
    monkeypatch.setattr(main.sys, "stdin", StringIO(json.dumps(data)))
    with pytest.raises((RuntimeContractError, BusinessRuleError)):
        main.main()
    scope.assert_not_called()


def test_prepare_decoder_requires_only_prepare_context_fields():
    data = envelope()
    data["context"] = {
        key: data["context"][key] for key in ("repository", "branch", "base_sha")
    }
    for key in ("handoff_path", "write_paths", "test_summary"):
        del data[key]
    assert main.decode_prepare(data) == PrepareRequest(
        PrepareContext(REPOSITORY, "codex/test", "a" * 40), "a" * 40
    )


@pytest.mark.parametrize("existing", [False, True])
def test_production_publish_presentation_emits_exact_wire_receipt(
    monkeypatch, tmp_path, existing
):
    from contextlib import nullcontext

    from tests.unit.workers.test_trusted_git_publish_uncertainty import (
        _publish_harness,
        _selected_pr,
    )

    pr = _selected_pr()
    worker, app, data, _, _ = _publish_harness(
        tmp_path, monkeypatch, existing_pr=[pr] if existing else [], write_response=pr
    )
    data = envelope() | data
    monkeypatch.setattr(main, "ROOT", tmp_path)
    monkeypatch.setattr(main, "worker_scope", lambda _: nullcontext(app))
    monkeypatch.setattr(main.sys, "argv", ["trusted_git", "publish"])
    monkeypatch.setattr(main.sys, "stdin", StringIO(json.dumps(data)))
    main.main()
    assert json.loads((tmp_path / "result.json").read_text()) == {
        **{
            key: data["context"][key]
            for key in ("task_id", "repository", "branch", "base_sha")
        },
        "head_sha": "b" * 40,
        "input_sha": "a" * 40,
        "pr_url": pr["html_url"],
    }
    handoff = (tmp_path / "repo/docs/handoff.md").read_text()
    assert handoff == (
        f"Task: {data['context']['task_id']}\nBase: {'a' * 40}\n"
        f"Branch: {data['context']['branch']}\nTests: {data['test_summary']}\n"
        "Head: resolve containing commit; awaiting Tech Lead review, no approval/merge.\n"
    )


@pytest.mark.parametrize("failed_verify", [1, 2])
def test_publication_verification_failure_never_returns_receipt(
    monkeypatch, tmp_path, failed_verify
):
    from tests.unit.workers.test_trusted_git_publish_uncertainty import _publish_harness

    worker, app, data, calls, api = _publish_harness(
        tmp_path, monkeypatch, existing_pr=[]
    )
    verifies = []

    def verify(*args):
        verifies.append(args)
        if len(verifies) == failed_verify:
            raise RuntimeContractError("remote moved")

    monkeypatch.setattr(worker, "AppVerifier", lambda _: verify)
    with pytest.raises(RuntimeContractError, match="remote moved"):
        publish(worker, data, app)
    assert [args[-1] for args in verifies] == ["a" * 40, "b" * 40][:failed_verify]
    assert sum(call[0] == "push" for call in calls) == failed_verify - 1
    assert all(call[0] == "GET" for call in api)
    assert not (tmp_path / "result.json").exists()


@pytest.mark.parametrize("phase", [None, "unknown", "Prepare"])
def test_invalid_phase_rejected_before_wire_or_auth(monkeypatch, phase):
    scope = Mock()
    monkeypatch.setattr(main, "worker_scope", scope)
    monkeypatch.setattr(
        main.sys, "argv", ["trusted_git"] + ([] if phase is None else [phase])
    )
    monkeypatch.setattr(main.sys, "stdin", StringIO("not json"))
    with pytest.raises(RuntimeContractError, match="unknown worker phase"):
        main.main()
    scope.assert_not_called()


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize(
    "missing", ["current_head_sha", "status", "completed_review_rounds"]
)
def test_missing_first_publish_evidence_never_becomes_explicit_null(
    monkeypatch, tmp_path, existing, missing
):
    from tests.unit.workers.test_trusted_git_publish_uncertainty import (
        _publish_harness,
        _selected_pr,
    )

    pr = _selected_pr()
    worker, app, data, calls, _ = _publish_harness(
        tmp_path, monkeypatch, existing_pr=[pr] if existing else [], write_response=pr
    )
    del data["context"][missing]
    if existing:
        publish(worker, data, app)
        assert (tmp_path / "result.json").exists()
    else:
        with pytest.raises(RuntimeContractError, match="missing corrective PR"):
            publish(worker, data, app)
        assert not any("commit" in call or call[0] == "push" for call in calls)
        assert not (tmp_path / "result.json").exists()


def test_module_entrypoint_sanitizes_wire_errors():
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-m", "agent_workflow.workers.trusted_git.main", "publish"],
        input=b'{"context": "private synthetic payload"}',
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 1
    assert result.stdout == b""
    assert (
        result.stderr.strip()
        == b"worker failed (RuntimeContractError): worker object required"
    )
    assert b"private synthetic payload" not in result.stderr


@pytest.mark.parametrize(
    ("exc_factory", "expected_prefix"),
    [
        (
            lambda msg: RuntimeAdmissionError(msg),
            "worker failed (RuntimeAdmissionError): ",
        ),
        (
            lambda msg: RuntimeContractError(msg),
            "worker failed (RuntimeContractError): ",
        ),
        (
            lambda msg: RuntimeExecutionError(msg),
            "worker failed (RuntimeExecutionError): ",
        ),
        (lambda msg: DomainError(msg), "worker failed (DomainError): "),
        (lambda msg: BusinessRuleError(msg), "worker failed (BusinessRuleError): "),
    ],
)
def test_format_worker_error_sanitizes_and_bounds_safe_exceptions(
    exc_factory, expected_prefix
):

    exc = exc_factory(
        "auth failed Bearer secret_jwt_123 "
        "token=ghp_1234567890abcdef "
        "https://user:pass@github.com/org/repo.git "
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAK\n-----END RSA PRIVATE KEY-----\n"
        + ("x" * 400)
    )
    formatted = main._format_worker_error(exc)
    assert formatted.startswith(expected_prefix)
    assert len(formatted) <= len(expected_prefix) + main._MAX_DIAGNOSTIC_CHARS
    assert formatted.endswith("...")
    assert "secret_jwt_123" not in formatted
    assert "ghp_1234567890abcdef" not in formatted
    assert "user:pass" not in formatted
    assert "MIIEowIBAAK" not in formatted
    assert "\n" not in formatted
    assert "Bearer [REDACTED]" in formatted


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("unexpected internal secret=abc123"),
        ValueError("unexpected value"),
        KeyError("missing_key"),
    ],
)
def test_format_worker_error_uses_generic_fallback_for_unexpected_exceptions(exc):
    assert (
        main._format_worker_error(exc)
        == "worker failed; operator reconciliation required"
    )
