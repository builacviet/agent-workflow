"""Worker configuration and path validation regressions."""

import json

import pytest

from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.infrastructure.runtime.worker_config import (
    safe_path,
    validate_config,
)
from agent_workflow.workers.trusted_git.infrastructure.app_auth import REPOSITORY


@pytest.mark.parametrize(
    "path",
    [
        "../escape",
        "/abs",
        "a/../b",
        "a\\b",
        ".secret/key.pem",
        "src/key.key",
        ".git/config",
        ".env.production",
        "a//b",
        "AGENTS.md",
        ".codex/config.toml",
    ],
)
def test_reject_unsafe_paths(path):
    with pytest.raises(InvalidApplicationRequestError):
        safe_path(path)


def test_configuration_requires_explicit_scope():
    with pytest.raises(InvalidApplicationRequestError):
        validate_config({"repository": "other/repo", "tasks": {}})


@pytest.fixture
def config(tmp_path):
    import hashlib

    secret = tmp_path / ".secret"
    secret.mkdir()
    (secret / "app.pem").write_text("fixture only")
    (secret / "openai.txt").write_text("fixture only")
    worktree = tmp_path / "task"
    worktree.mkdir()
    (worktree / ".git").write_text("fixture worktree marker")
    profile = tmp_path / "coder-seccomp.json"
    profile.write_text("{}")
    return {
        "repository": REPOSITORY,
        "app_id": 1,
        "installation_id": 2,
        "app_slug": "fixture-app",
        "bot_id": 123,
        "database": str(tmp_path / "state.sqlite3"),
        "pem": str(secret / "app.pem"),
        "codex_auth_volume": "techlead-review-poc_codex_auth",
        "scratch": str(tmp_path / "jobs"),
        "seccomp_profile": str(profile),
        "seccomp_sha256": hashlib.sha256(profile.read_bytes()).hexdigest(),
        "trusted_git_image_id": "sha256:" + "1" * 64,
        "agent_runtime_image_id": "sha256:" + "2" * 64,
        "model": "fixture-only",
        "timeout_seconds": 60,
        "tasks": {
            "P31": {
                "worktree": str(worktree),
                "write_paths": ["src"],
                "handoff_path": "docs/handoff.md",
            }
        },
    }


def test_valid_config_and_profile_digest(config):
    validate_config(config)
    config["seccomp_sha256"] = "0" * 64
    with pytest.raises(InvalidApplicationRequestError, match="digest"):
        validate_config(config)


@pytest.mark.parametrize(
    "key,value",
    [
        ("repository", "other/agent-workflow"),
        ("repository", "builacviet/techlead-review-poc"),
        ("codex_auth_volume", "workflow-console-v2-codex-auth-20261029"),
        ("scratch", "relative"),
        ("agent_runtime_image_id", "bad image"),
        ("model", ""),
        ("timeout_seconds", 60.5),
        ("database", "v2-path"),
    ],
)
def test_invalid_config_boundaries(config, key, value, tmp_path):
    if value == "same-pem":
        value = config["pem"]
    if value == "v2-path":
        value = str(tmp_path / "agent_workflow_v2" / "data.sqlite3")
    config[key] = value
    with pytest.raises(InvalidApplicationRequestError):
        validate_config(config)


@pytest.mark.parametrize(
    "path",
    [
        ".GIT/config",
        ".SECRET/key.txt",
        ".Env.production",
        "src/NUL.py",
        "src/trailing.",
    ],
)
def test_cross_platform_path_aliases_are_rejected(path):
    with pytest.raises(InvalidApplicationRequestError):
        safe_path(path)


def test_documented_shared_database_configuration(config, tmp_path):
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    sample = json.loads((root / ".runtime/controller.json.example").read_text())
    assert sample["database"].endswith("data/controller/workflow.sqlite3")
    for key in (
        "pem",
        "codex_auth_volume",
        "scratch",
        "seccomp_profile",
        "seccomp_sha256",
    ):
        sample[key] = config[key]
    sample["database"] = str(tmp_path / "data/controller/workflow.sqlite3")
    sample["tasks"] = config["tasks"]
    validate_config(sample)
    sample["database"] = str(tmp_path / "agent_workflow_v2/data/workflow.sqlite3")
    with pytest.raises(InvalidApplicationRequestError, match="v2 paths"):
        validate_config(sample)


@pytest.mark.parametrize(
    "directory",
    ["agent_workflow_v2", "workflow_console_v2", "workflow-console-v2"],
)
def test_actual_v2_directory_roots_stay_forbidden(tmp_path, directory):
    from agent_workflow.infrastructure.runtime.worker_config import independent_path

    with pytest.raises(InvalidApplicationRequestError, match="v2 paths"):
        independent_path(tmp_path / directory / "data/workflow.sqlite3")


@pytest.mark.parametrize(
    "field,value,message",
    [
        ("app_id", True, "positive integer"),
        ("app_id", 0, "positive integer"),
        ("app_id", "1", "positive integer"),
        ("installation_id", False, "positive integer"),
        ("installation_id", -1, "positive integer"),
        ("bot_id", True, "positive integer"),
        ("bot_id", 0, "positive integer"),
        ("app_slug", None, "valid App slug"),
        ("app_slug", "", "valid App slug"),
        ("app_slug", " ", "valid App slug"),
        ("app_slug", "Bad-Slug", "valid App slug"),
        ("app_slug", "-bad", "valid App slug"),
        ("app_slug", "bad-", "valid App slug"),
        ("app_slug", "a" * 101, "valid App slug"),
    ],
)
def test_shared_worker_identity_rejects_original_invalid_fields_before_path(
    config, field, value, message
):
    from pathlib import Path

    from agent_workflow.application.exceptions import RuntimeAdmissionError
    from agent_workflow.github_app_credentials import validate_worker_app_credentials

    values = {
        key: config[key] for key in ("app_id", "installation_id", "app_slug", "bot_id")
    }
    values[field] = value
    # A nonexistent path proves identity validation retains precedence over path IO.
    with pytest.raises(RuntimeAdmissionError, match=message):
        validate_worker_app_credentials(pem=Path("nonexistent.pem"), **values)


@pytest.mark.parametrize("slug", ["a", "a" * 100, "fixture-app-123"])
def test_shared_worker_identity_returns_strict_resolved_path(config, slug):
    from pathlib import Path

    from agent_workflow.github_app_credentials import validate_worker_app_credentials

    pem = Path(config["pem"])
    assert validate_worker_app_credentials(1, 2, pem, slug, 123) == pem.resolve(
        strict=True
    )


@pytest.mark.parametrize(
    "case",
    [
        "wrong-parent",
        "wrong-suffix",
        "upper-suffix",
        "directory",
        "forbidden-root",
        "missing",
        "linked-forbidden-root",
    ],
)
def test_shared_worker_credentials_preserve_path_predicates_and_resolution_errors(
    tmp_path, case
):
    from pathlib import Path

    from agent_workflow.application.exceptions import RuntimeAdmissionError
    from agent_workflow.github_app_credentials import validate_worker_app_credentials

    folder = (
        tmp_path
        / ("Agent_Workflow-private" if case == "forbidden-root" else "keys")
        / ".secret"
    )
    if case == "wrong-parent":
        folder = folder.parent
    folder.mkdir(parents=True)
    path = folder / (
        "app.key"
        if case == "wrong-suffix"
        else "app.PEM"
        if case == "upper-suffix"
        else "app.pem"
    )
    if case == "directory":
        path.mkdir()
    elif case != "missing":
        path.write_text("synthetic unused key")
    if case == "linked-forbidden-root":
        target = tmp_path / "Agent_Workflow-private" / ".secret" / "target.pem"
        target.parent.mkdir(parents=True)
        target.write_text("synthetic unused key")
        path.unlink()
        path.symlink_to(target)
    error = FileNotFoundError if case == "missing" else RuntimeAdmissionError
    with pytest.raises(error) as result:
        validate_worker_app_credentials(1, 2, Path(path), "fixture-app", 123)
    if error is RuntimeAdmissionError:
        assert str(result.value) == "PEM must be a file in .secret"


def test_shared_worker_credentials_validate_resolved_target_of_relative_alias(
    config, tmp_path, monkeypatch
):
    from pathlib import Path

    from agent_workflow.github_app_credentials import validate_worker_app_credentials

    target = Path(config["pem"])
    alias = tmp_path / "alias.key"
    alias.symlink_to(target)
    monkeypatch.chdir(tmp_path)
    assert validate_worker_app_credentials(
        1, 2, Path("alias.key"), "fixture-app", 123
    ) == target.resolve(strict=True)


@pytest.mark.parametrize(
    "name",
    [
        "techlead-review-poc_codex_auth",
        "agent-workflow-codex-auth-owner",
        "agent-workflow-codex-auth-e2e-012abc",
    ],
)
def test_explicit_project_auth_volume_names(config, name):
    from agent_workflow.infrastructure.runtime.worker_config import (
        validate_codex_auth_volume,
    )

    assert validate_codex_auth_volume(name) == name
    config["codex_auth_volume"] = name
    validate_config(config)


@pytest.mark.parametrize(
    "name",
    [
        None,
        1,
        [],
        "",
        "other-project-auth",
        "workflow-console-v2-codex-auth",
        "/tmp/auth",
        "../auth",
        "auth:/mount",
        "agent-workflow-codex-auth-A",
        "agent-workflow-codex-auth-",
        "agent-workflow-codex-auth-a,readonly",
        "agent-workflow-codex-auth-a b",
        "agent-workflow-codex-auth-a\n",
        "agent-workflow-codex-auth-" + "a" * 65,
    ],
)
def test_auth_volume_name_rejects_untrusted_mount_syntax(config, name):
    from agent_workflow.infrastructure.runtime.worker_config import (
        validate_codex_auth_volume,
    )

    with pytest.raises(InvalidApplicationRequestError):
        validate_codex_auth_volume(name)
    config["codex_auth_volume"] = name
    with pytest.raises(InvalidApplicationRequestError):
        validate_config(config)
