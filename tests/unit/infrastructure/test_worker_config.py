"""Worker configuration and path validation regressions."""

import pytest

from agent_workflow.app_config import AppConfig, ResolvedControllerSettings
from agent_workflow.application.exceptions import InvalidApplicationRequestError
from agent_workflow.infrastructure.config.resolved_controller import (
    GitHubSettings,
    WorkerSettings,
    WorkerTaskSettings,
)
from agent_workflow.infrastructure.runtime.worker_config import (
    safe_path,
    validate_config,
)
from agent_workflow.workers.trusted_git.infrastructure.app_auth import REPOSITORY


def worker_settings(values):
    """Typed fixture adapter; preserve malformed values for admission regressions."""
    if isinstance(values, WorkerSettings):
        return values
    values = dict(values)
    unknown = values.keys() - WorkerSettings.model_fields.keys() - {"database"}
    if unknown:
        raise InvalidApplicationRequestError("unsupported fixture settings")
    values.pop("database", None)  # Obsolete fixture path is never a runtime input.
    if isinstance(values.get("tasks"), dict):
        values["tasks"] = {
            key: WorkerTaskSettings.model_construct(
                **(dict(task) | {"write_paths": tuple(task.get("write_paths", ()))})
            )
            if isinstance(task, dict)
            else task
            for key, task in values["tasks"].items()
        }
    if isinstance(values.get("controller_github_app"), dict):
        values["controller_github_app"] = GitHubSettings.model_construct(
            **values["controller_github_app"]
        )
    return WorkerSettings.model_construct(**values)


def controller_settings(values, app_config):
    worker = worker_settings(values)
    return ResolvedControllerSettings(
        app_config=app_config,
        controller=worker.controller_github_app
        or GitHubSettings(
            app_id=3,
            installation_id=4,
            app_slug="fixture-controller",
            bot_id=456,
            pem="/fixture/controller.pem",
        ),
        worker=worker,
    )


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
        validate_config(worker_settings({"repository": "other/repo", "tasks": {}}))


@pytest.fixture
def config(tmp_path):
    secret = tmp_path / ".secret"
    secret.mkdir()
    (secret / "app.pem").write_text("fixture only")
    (secret / "openai.txt").write_text("fixture only")
    worktree = tmp_path / "task"
    worktree.mkdir()
    (worktree / ".git").write_text("fixture worktree marker")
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
    validate_config(worker_settings(config))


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
        ("scratch", "v2-path"),
    ],
)
def test_invalid_config_boundaries(config, key, value, tmp_path):
    if value == "same-pem":
        value = config["pem"]
    if value == "v2-path":
        value = str(tmp_path / "agent_workflow_v2" / "data.sqlite3")
    config[key] = value
    with pytest.raises(InvalidApplicationRequestError):
        validate_config(worker_settings(config))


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


def test_root_env_example_is_allowed_but_other_env_files_rejected():
    assert safe_path(".env.example") == ".env.example"
    for rejected in (".env", ".env.local", ".env.production", "sub/.env.example"):
        with pytest.raises(InvalidApplicationRequestError):
            safe_path(rejected)


def test_documented_yaml_configuration(config, tmp_path):
    from pathlib import Path

    from agent_workflow.infrastructure.runtime.worker_config import independent_path

    text = Path(".runtime/agent-workflow.yaml.example").read_text()
    sample = AppConfig.from_yaml(text, mode="dispatch")
    assert sample.database.env == "PG_RUNTIME_DSN"
    assert sample.dispatch.tasks
    validate_config(worker_settings(config))
    with pytest.raises(InvalidApplicationRequestError, match="v2 paths"):
        independent_path(tmp_path / "agent_workflow_v2/data/workflow.sqlite3")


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
        assert str(result.value) == "PEM must be a .pem file outside agent_workflow"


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
    validate_config(worker_settings(config))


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
        validate_config(worker_settings(config))


def ci_settings(values, app_config):
    gate = values.get("controller_github_app", values)
    return ResolvedControllerSettings(
        app_config=app_config,
        controller=GitHubSettings.model_construct(**gate),
    )


def yaml_document(values):
    """Migrate old fixture selections to the canonical guide schema."""
    from pathlib import Path

    import yaml

    data = yaml.safe_load(Path(".runtime/agent-workflow.yaml.example").read_text())
    data["sandbox_state_dir"] = str(Path(values["scratch"]).with_name("fences"))
    data["system"]["scratch"] = values["scratch"]
    data["trusted_git"]["image"] = values["trusted_git_image_id"]
    for key in ("model", "runtime", "provider", "effort"):
        if key in values:
            data["agents"][0][key] = values[key]
    data["agents"][0]["effort"] = values.get("effort")
    data["agents"][0]["image"] = values["agent_runtime_image_id"]
    data["credentials"][2]["volume"] = "agent-workflow-codex-auth-fixture"
    data["dispatch"].update(
        timeout_seconds=values.get("timeout_seconds", 1800),
        tasks=[
            dict(task, id=key, handoff_path=task.get("handoff_path", "docs/handoff.md"))
            for key, task in values["tasks"].items()
        ],
    )
    for target, source in (
        (data["identities"][0], values["controller_github_app"]),
        (data["identities"][1], values),
    ):
        for key in ("app_id", "installation_id", "app_slug", "bot_id"):
            if key in source:
                target[key] = source[key]
    return yaml.safe_dump(data)


def test_validate_config_accepts_canonical_forward_slash_paths(config, tmp_path):
    from pathlib import Path

    wt_root = tmp_path / "worktrees"
    wt_root.mkdir()
    worktree = Path(config["tasks"]["P31"]["worktree"])

    config["pem"] = Path(config["pem"]).as_posix()
    config["scratch"] = Path(config["scratch"]).as_posix()
    config["worktrees_root"] = wt_root.as_posix()
    config["tasks"]["P31"]["worktree"] = worktree.as_posix()

    validate_config(worker_settings(config))

    noncanonical_wt = dict(config)
    noncanonical_wt["worktrees_root"] = f"{wt_root.as_posix()}/../{wt_root.name}"
    with pytest.raises(
        InvalidApplicationRequestError, match="noncanonical worktrees_root"
    ):
        validate_config(worker_settings(noncanonical_wt))

    noncanonical_task = dict(config)
    noncanonical_task["tasks"] = {
        "P31": dict(
            config["tasks"]["P31"],
            worktree=f"{worktree.as_posix()}/../{worktree.name}",
        )
    }
    with pytest.raises(
        InvalidApplicationRequestError, match="duplicate or noncanonical worktree"
    ):
        validate_config(worker_settings(noncanonical_task))


def test_resolve_dynamic_task_settings_allows_absent_dir_without_dot_git(
    config, tmp_path
):
    from agent_workflow.application.exceptions import RuntimeContractError
    from agent_workflow.infrastructure.runtime.worker_config import (
        resolve_dynamic_task_settings,
    )

    wt_root = tmp_path / "worktrees"
    wt_root.mkdir()
    settings = worker_settings(
        dict(config, tasks={}, worktrees_root=str(wt_root.resolve()))
    )
    resolved = resolve_dynamic_task_settings(
        settings,
        "AUTO-01",
        {"allowed_write_paths": ["src"], "handoff_path": "src/handoff.md"},
    )
    assert resolved.worktree == f"{wt_root.resolve()}/AUTO-01"
    assert resolved.write_paths == ("src",)
    assert resolved.handoff_path == "src/handoff.md"
    assert not (wt_root / "AUTO-01").exists()

    with pytest.raises(RuntimeContractError, match="unsafe dynamic task_id"):
        resolve_dynamic_task_settings(
            settings,
            "../escape",
            {"allowed_write_paths": ["src"]},
        )
