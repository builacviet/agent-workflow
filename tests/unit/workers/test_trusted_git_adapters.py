"""Worker-local adapters and typed orchestration without live credentials/effects."""

import ast
import subprocess
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.workers.trusted_git import main
from agent_workflow.workers.trusted_git.application.contracts import (
    Change,
    PublicationReceipt,
    PublicationSelection,
)
from agent_workflow.workers.trusted_git.application.prepare import PrepareUseCase
from agent_workflow.workers.trusted_git.application.publish import PublishUseCase
from agent_workflow.workers.trusted_git.infrastructure import app_auth, repository
from tests.policy.test_trusted_git_boundary import envelope

ROOT = Path(main.__file__).parent


def test_application_has_no_concrete_io_and_infrastructure_has_no_inbound_dependencies():
    for path in (ROOT / "application").glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(
                    name.name.split(".")[0]
                    not in {"subprocess", "os", "pathlib", "urllib", "json"}
                    for name in node.names
                ), path
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith(
                    (
                        "subprocess",
                        "os",
                        "pathlib",
                        "urllib",
                        "json",
                        "agent_workflow.workers.trusted_git.infrastructure",
                    )
                ), path
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in {
                    "mkdir",
                    "chmod",
                    "unlink",
                    "write_bytes",
                    "write_text",
                    "read_bytes",
                    "read_text",
                    "api",
                    "token",
                    "git",
                    "git_auth",
                }, path
    for path in (ROOT / "infrastructure").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith(
                    (
                        "agent_workflow.workers.trusted_git.main",
                        "agent_workflow.workers.trusted_git.composition",
                    )
                ), path
    for name in ("app_auth", "github", "repository", "http_transport"):
        assert not (ROOT / (name + ".py")).exists()


def test_http_child_is_adjacent_package_script_runnable_without_project_imports(
    tmp_path,
):
    command = app_auth._http_worker_command()
    assert command == [
        sys.executable,
        str(Path(app_auth.__file__).with_name("http_transport.py")),
    ]
    # Isolated interpreter, unrelated cwd; invalid input cannot contact a provider.
    result = subprocess.run(
        [command[0], "-I", command[1]],
        cwd=tmp_path,
        input=b"invalid synthetic request",
        capture_output=True,
        timeout=5,
    )
    assert result.returncode == 1
    assert result.stdout == b""
    assert b"http_transport_failed" in result.stderr
    assert b"error_type=" in result.stderr


def test_prepare_owns_identity_and_verification_before_source_operation():
    request = main.decode_prepare(envelope())
    events = []
    PrepareUseCase(
        identity=lambda: events.append("identity") or ("bot", "email"),
        verify=lambda *args: events.append(("verify", args)),
        prepare_source=lambda *args: events.append(("prepare", args)),
    ).execute(request)
    assert events == [
        "identity",
        (
            "verify",
            (
                request.context.repository,
                request.context.branch,
                request.context.base_sha,
                request.input_sha,
            ),
        ),
        ("prepare", (request.context, request.input_sha)),
    ]


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("fail", [None, "pre", "push", "post", "reselect", "publish"])
def test_typed_publication_order_and_uncertain_effects(existing, fail):
    request = main.decode_publish(envelope())
    events = []
    entry = Change("src/a.py", b"tested", "100644")
    selection = PublicationSelection(7) if existing else None

    def record(event, value=None):
        events.append(event)
        if fail == event:
            raise RuntimeContractError("uncertain synthetic effect")
        return value

    def select(branch):
        assert branch == request.context.branch
        if "push" in events:
            record("reselect")
        else:
            record("select")
        return selection

    def stage(entries):
        assert entries[0] == entry
        assert all(isinstance(item, Change) for item in entries)
        assert entries[1].path == request.handoff_path
        assert entries[1].content.startswith(b"Task: TASK\n")
        record("stage")

    def publish(selected, branch, title, body):
        assert selected == selection
        assert (branch, title) == (request.context.branch, request.context.task_id)
        assert "b" * 40 in body
        return record(
            "publish",
            PublicationReceipt(
                7, "https://github.com/builacviet/agent-workflow/pull/7"
            ),
        )

    def verify(repository_name, branch, base, sha):
        assert (repository_name, branch, base) == (
            request.context.repository,
            request.context.branch,
            request.context.base_sha,
        )
        assert sha == ("b" * 40 if "push" in events else request.input_sha)
        record("post" if "push" in events else "pre")

    case = PublishUseCase(
        workspace=SimpleNamespace(
            collect=lambda sha, paths: record("collect", (entry,)),
            stage=stage,
            commit=lambda task: record("commit", "b" * 40),
            push=lambda branch: record("push"),
        ),
        client=SimpleNamespace(select=select, publish=publish),
        writable=lambda *args: True,
        verify=verify,
    )
    expected = [
        "collect",
        "stage",
        "select",
        "commit",
        "pre",
        "push",
        "post",
        "reselect",
        "publish",
    ]
    if fail is not None:
        with pytest.raises(RuntimeContractError, match="uncertain"):
            case.execute(request)
        assert events == expected[: expected.index(fail) + 1]
    else:
        result = case.execute(request)
        assert result.head_sha == "b" * 40
        assert result.pr_url.endswith("/pull/7")
        assert events == expected


def test_workspace_reconstructs_baseline_and_returns_immutable_change_evidence(
    monkeypatch, tmp_path
):
    (tmp_path / "source").mkdir()
    (tmp_path / "source/file.py").write_bytes(b"tested")
    snapshots = []

    def snapshot(repo, sha, destination):
        snapshots.append((repo, sha, destination))
        return {"file.py": ("100755", b"original")}

    monkeypatch.setattr(repository, "snapshot", snapshot)
    workspace = repository.GitWorkspace(SimpleNamespace(), tmp_path)
    entries = workspace.collect("a" * 40, ("file.py",))
    assert snapshots == [(tmp_path / "repo", "a" * 40, tmp_path / "baseline")]
    assert entries == (Change("file.py", b"tested", "100755"),)
    with pytest.raises(FrozenInstanceError):
        entries[0].content = b"altered"
