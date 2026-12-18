"""Canonical YAML contract: immutable settings, mode isolation and redaction."""

import copy
import os
import subprocess
import sys
import traceback
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from agent_workflow.app_config import AppConfig
from agent_workflow.infrastructure.config.yaml_loader import ConfigurationError


@pytest.fixture
def document():
    return yaml.safe_load(Path(".runtime/agent-workflow.yaml.example").read_text())


def load(data, mode="dispatch"):
    return AppConfig.from_yaml(yaml.safe_dump(data), mode=mode)


def test_complete_guide_example_is_immutable_and_nonsecret(document, monkeypatch):
    monkeypatch.setenv("PG_RUNTIME_DSN", "invalid-secret-value")
    monkeypatch.setenv("WFC_CI_GATE_REQUIRED", "invalid")
    config = load(document)
    assert config.version == 1
    assert config.pg_runtime_dsn is None
    assert config.ci_gate_required is True
    assert isinstance(config.agents, tuple)
    for target, attribute, value in (
        (config, "version", 2),
        (config.system, "scratch", "/other"),
        (config.identities[0], "app_id", 999),
        (config.credentials[0], "env", "OTHER_KEY_FILE"),
        (config.agents[0], "model", "other"),
    ):
        with pytest.raises(ValidationError):
            setattr(target, attribute, value)


def ci_only(document):
    data = copy.deepcopy(document)
    for key in ("sandbox_state_dir", "trusted_git", "agents", "roles", "dispatch"):
        del data[key]
    data["identities"] = data["identities"][:1]
    data["credentials"] = data["credentials"][:1]
    return data


def test_ci_needs_no_worker_or_secret_resolution(document, monkeypatch):
    monkeypatch.setattr(os, "getenv", lambda *_: pytest.fail("environment read"))
    data = ci_only(document)
    data["ci"]["gate_required"] = False
    assert load(data, "ci").ci_gate_required is False
    with pytest.raises(ConfigurationError):
        load(data)


def test_ci_does_not_resolve_dispatch_references(document):
    document["dispatch"]["worker_identity"] = "undefined"
    document["roles"][0]["agent"] = "undefined"
    assert load(document, "ci").dispatch is not None
    with pytest.raises(ConfigurationError):
        load(document)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "version: [",
        "version: 1\nversion: 1",
        "version: true",
        "!!python/object/apply:os.system ['exit 1']",
        "x: &x [*x]",
        "x: {a: 1, a: 2}",
        "x: {<<: {a: 1}}",
        "? [a, b]\n: value",
        "version: 1\n---\nversion: 1",
        "x: !unknown value",
    ],
)
def test_unsafe_yaml_rejected(text):
    with pytest.raises(ConfigurationError):
        AppConfig.from_yaml(text, mode="ci")


@pytest.mark.parametrize(
    "path,value",
    [
        (("version",), 3),
        (("version",), True),
        (("version",), "1"),
        (("database", "env"), "OTHER_DSN"),
        (("database", "dsn"), "secret"),
        (("system", "scratch"), "relative"),
        (("system", "scratch"), "/srv/../secrets"),
        (("system", "scratch"), "/srv//scratch"),
        (("system", "scratch"), "/srv/$SECRET"),
        (("system", "scratch"), "/srv/scratch:/mount"),
        (("ci", "gate_required"), "true"),
        (("ci", "controller_identity"), ""),
        (("ci", "controller_identity"), "missing"),
        (("identities", 0, "app_id"), True),
        (("identities", 0, "app_id"), 0),
        (("identities", 0, "app_slug"), "bad slug"),
        (("identities", 0, "access"), "worker"),
        (("identities", 1, "app_id"), 1001),
        (("identities", 1, "installation_id"), 2001),
        (("identities", 1, "bot_id"), 3001),
        (("identities", 1, "app_slug"), "example-controller"),
        (("identities", 1, "credential"), "controller-key"),
        (("credentials", 1, "env"), "WFC_CONTROLLER_KEY_FILE"),
        (("credentials", 0, "env"), "secret-value"),
        (("credentials", 0, "value"), "inline-secret"),
        (("credentials", 2, "volume"), "techlead-review-poc_codex_auth"),
        (("credentials", 2, "volume"), "agent-workflow-codex-auth-x:/mount"),
        (("credentials", 2, "purpose"), "INVALID_PURPOSE"),
        (("credentials", 2, "purpose"), None),
        (("trusted_git", "image"), "latest"),
        (("agents", 0, "image"), "sha256:" + "A" * 64),
        (("agents", 0, "credential"), "worker-key"),
        (("agents", 0, "model"), " "),
        (("roles", 0, "agent"), "missing"),
        (("dispatch", "role"), "tl"),
        (("dispatch", "phase"), "review"),
        (("dispatch", "timeout_seconds"), 59),
        (("dispatch", "timeout_seconds"), 3601),
        (("dispatch", "timeout_seconds"), True),
        (("dispatch", "worker_identity"), "controller"),
        (("unknown",), True),
        (("pg_runtime_dsn",), "inline-secret"),
    ],
)
def test_invalid_settings(document, path, value):
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ConfigurationError):
        load(document, "ci" if path[0] == "ci" else "dispatch")


@pytest.mark.parametrize(
    "key", ["system", "database", "version", "trusted_git", "dispatch"]
)
def test_missing_required_sections(document, key):
    del document[key]
    with pytest.raises(ConfigurationError):
        load(document)


@pytest.mark.parametrize("key", ["identities", "credentials", "agents", "roles"])
def test_duplicate_ids(document, key):
    document[key].append(copy.deepcopy(document[key][0]))
    with pytest.raises(ConfigurationError):
        load(document)


def test_distinct_images(document):
    document["agents"][0]["image"] = document["trusted_git"]["image"]
    with pytest.raises(ConfigurationError):
        load(document)


@pytest.mark.parametrize(
    "secret",
    [
        "ghp_abcdefgh123456789",
        "sk-proj-abcdefgh123456789",
        "password=hunter2",
        "Bearer abcdef123456789",
        "-----BEGIN PRIVATE KEY-----",
    ],
)
def test_inline_secrets_rejected_without_traceback_leakage(document, secret):
    document["agents"][0]["model"] = secret
    with pytest.raises(ConfigurationError) as caught:
        load(document)
    rendered = "".join(traceback.format_exception(caught.value))
    assert secret not in rendered
    assert caught.value.__context__ is None


def test_malformed_yaml_does_not_leak_secret():
    secret = "private-sentinel-123456"
    with pytest.raises(ConfigurationError) as caught:
        AppConfig.from_yaml(f"secret: [{secret}", mode="ci")
    assert secret not in "".join(traceback.format_exception(caught.value))


def test_parsing_does_not_import_runtime_adapters(document):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "\n".join(
                [
                    "import sys",
                    "from agent_workflow.app_config import AppConfig",
                    "AppConfig.from_yaml(sys.stdin.read(), mode='ci')",
                    "assert not any(name.startswith('agent_workflow.infrastructure.runtime') for name in sys.modules)",
                ]
            ),
        ],
        input=yaml.safe_dump(ci_only(document)),
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_dispatch_is_independent_of_ci_section(document):
    del document["ci"]
    document["dispatch"]["gate_required"] = False
    assert load(document).ci_gate_required is False
    document["ci"] = {"controller_identity": "undefined", "gate_required": True}
    assert load(document).ci_gate_required is False
    with pytest.raises(ConfigurationError):
        load(document, "ci")


def test_missing_ci_section_rejected_only_for_ci_mode(document):
    del document["ci"]
    with pytest.raises(ConfigurationError):
        load(document, "ci")


def test_unselected_roles_and_providers_are_inert_definitions(document):
    other = copy.deepcopy(document["agents"][0])
    other.update(id="future", runtime="future", provider="future")
    document["agents"].append(other)
    document["roles"].append(
        {
            "id": "tl",
            "phase": "review",
            "agent": "future",
            "role_instructions": "docs/review-policy.md",
            "phase_instructions": "docs/tasks/TASK-001.md",
        }
    )
    assert load(document).dispatch.phase == "code"


def test_aliases_rejected(document):
    document["roles"].append(document["roles"][0])
    with pytest.raises(ConfigurationError):
        load(document)


@pytest.mark.parametrize("mode", ["unknown", "", None, True])
def test_invalid_mode(document, mode):
    with pytest.raises(ConfigurationError):
        load(document, mode)


def test_schema_parsing_does_not_access_secret_files_or_services(document, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("configuration parsing attempted IO")

    monkeypatch.setattr(Path, "read_text", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)
    monkeypatch.setattr(Path, "resolve", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    config = load(document)
    assert config.pg_runtime_dsn is None


@pytest.mark.parametrize(
    "text", ["x: " + "a" * 1_000_001, "x: " + "[" * 60 + "0" + "]" * 60]
)
def test_oversized_or_deep_document_rejected(text):
    with pytest.raises(ConfigurationError):
        AppConfig.from_yaml(text, mode="ci")


def test_agents_bind_distinct_worker_identities(document):
    identity = copy.deepcopy(document["identities"][1])
    identity.update(
        id="worker-two",
        app_id=1004,
        installation_id=2004,
        app_slug="example-worker-two",
        bot_id=3004,
        credential="worker-two-key",
    )
    document["identities"].append(identity)
    document["credentials"].append(
        {
            "id": "worker-two-key",
            "kind": "github-app",
            "env": "EXAMPLE_WORKER_TWO_KEY_FILE",
        }
    )
    agent = copy.deepcopy(document["agents"][0])
    agent.update(id="coder-two", identity_ref="worker-two")
    document["agents"].append(agent)
    assert load(document).agents[0].identity_ref == "worker"
    document["roles"][0]["agent"] = "coder-two"
    with pytest.raises(ConfigurationError):
        load(
            document
        )  # An independent global Worker selection cannot override the agent.
    document["dispatch"]["worker_identity"] = "worker-two"
    config = load(document)
    assert config.agents[1].identity_ref == config.dispatch.worker_identity
    assert config.identities[-1].credential == "worker-two-key"


@pytest.mark.parametrize("reference", ["missing", "controller", "", None])
def test_selected_agent_identity_must_be_worker_reference(document, reference):
    document["agents"][0]["identity_ref"] = reference
    with pytest.raises(ConfigurationError):
        load(document)


def test_agent_identity_missing_and_wrong_credential_kind(document):
    del document["agents"][0]["identity_ref"]
    with pytest.raises(ConfigurationError):
        load(document)
    document["agents"][0]["identity_ref"] = "worker"
    document["identities"][1]["credential"] = "agent-auth"
    with pytest.raises(ConfigurationError):
        load(document)


def test_ci_does_not_resolve_agent_identity(document):
    document["agents"][0]["identity_ref"] = "undefined"
    assert load(document, "ci").ci is not None
    with pytest.raises(ConfigurationError):
        load(document)


def test_one_role_two_phases_preserves_distinct_instruction_references(document):
    phase = copy.deepcopy(document["roles"][0])
    phase.update(phase="test", phase_instructions="docs/review-policy.md")
    document["roles"].append(phase)
    config = load(document)
    first, second = config.roles
    assert first.id == second.id == "dev"
    assert first.phase == "code" and second.phase == "test"
    assert first.role_instructions == second.role_instructions
    assert first.phase_instructions != second.phase_instructions
    assert config.dispatch.phase == "code"  # Definitions do not enable another phase.
    document["roles"][1]["role_instructions"] = "docs/my-wfc.md"
    with pytest.raises(ConfigurationError):
        load(document)


@pytest.mark.parametrize("field", ["role_instructions", "phase_instructions"])
@pytest.mark.parametrize(
    "path",
    [
        "",
        "/docs/rules.md",
        "../rules.md",
        "docs/../rules.md",
        "docs//rules.md",
        "docs/./rules.md",
        "C:/rules.md",
        "docs\\rules.md",
        "https://example.org/rules.md",
        "docs/.git/rules.md",
        ".secret/rules.md",
        ".runtime/rules.md",
        ".env/rules.md",
        "docs/CON.md",
        "docs/rules.md.",
        "docs/rules.md ",
        "docs/rules.txt",
        "docs/rules.key",
        "docs/$RULES.md",
        "docs/rules\x00.md",
    ],
)
def test_instruction_references_are_safe_relative_markdown(document, field, path):
    document["roles"][0][field] = path
    with pytest.raises(ConfigurationError):
        load(document)


@pytest.mark.parametrize("field", ["role_instructions", "phase_instructions"])
def test_instruction_reference_is_required(document, field):
    del document["roles"][0][field]
    with pytest.raises(ConfigurationError):
        load(document)


@pytest.mark.parametrize("field", ["tasks"])
def test_dispatch_explicit_admission_settings_required(document, field):
    del document["dispatch"][field]
    with pytest.raises(ConfigurationError):
        load(document)


@pytest.mark.parametrize(
    "path,value",
    [
        (("dispatch", "tasks"), []),
        (("dispatch", "tasks"), {}),
        (("dispatch", "tasks", 0, "id"), ""),
        (("dispatch", "tasks", 0, "id"), True),
        (("dispatch", "tasks", 0, "worktree"), "relative"),
        (("dispatch", "tasks", 0, "worktree"), "/srv/../task"),
        (("dispatch", "tasks", 0, "write_paths"), []),
        (("dispatch", "tasks", 0, "write_paths"), "src"),
        (("dispatch", "tasks", 0, "write_paths"), ["src", "src"]),
        (("dispatch", "tasks", 0, "write_paths"), ["../src"]),
        (("dispatch", "tasks", 0, "write_paths"), [".git"]),
        (("dispatch", "tasks", 0, "write_paths"), [".runtime/config"]),
        (("dispatch", "tasks", 0, "write_paths"), ["AGENTS.md"]),
        (("dispatch", "tasks", 0, "write_paths"), [".env.local"]),
        (("dispatch", "tasks", 0, "write_paths"), ["src/secret.pem"]),
        (("dispatch", "tasks", 0, "write_paths"), [1]),
        (("dispatch", "tasks", 0, "handoff_path"), "/tmp/handoff.md"),
        (("dispatch", "tasks", 0, "handoff_path"), "../handoff.md"),
        (("dispatch", "tasks", 0, "handoff_path"), "docs\\handoff.md"),
        (("dispatch", "tasks", 0, "handoff_path"), "docs/secret.key"),
        (("sandbox_state_dir",), None),
        (("sandbox_state_dir",), "/"),
        (("sandbox_state_dir",), "relative/fences"),
        (("sandbox_state_dir",), "/var/../fences"),
        (("sandbox_state_dir",), "/var//fences"),
        (("sandbox_state_dir",), "/var/$STATE"),
    ],
)
def test_invalid_dispatch_admission_references(document, path, value):
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ConfigurationError):
        load(document)


@pytest.mark.parametrize("field", ["id", "worktree", "write_paths", "handoff_path"])
def test_task_fields_are_explicit(document, field):
    del document["dispatch"]["tasks"][0][field]
    with pytest.raises(ConfigurationError):
        load(document)


@pytest.mark.parametrize("duplicate", ["id", "worktree"])
def test_task_ids_and_worktrees_are_unique(document, duplicate):
    task = copy.deepcopy(document["dispatch"]["tasks"][0])
    task.update(id="EXAMPLE-002", worktree="/srv/worktrees/example-002")
    task[duplicate] = document["dispatch"]["tasks"][0][duplicate]
    document["dispatch"]["tasks"].append(task)
    with pytest.raises(ConfigurationError):
        load(document)


def test_task_sequences_are_immutable(document):
    config = load(document)
    task = config.dispatch.tasks[0]
    assert isinstance(config.dispatch.tasks, tuple)
    assert isinstance(task.write_paths, tuple)
    with pytest.raises(ValidationError):
        task.worktree = "/other"
    with pytest.raises(TypeError):
        task.write_paths[0] = "other"


def test_yaml_sandbox_path_uses_canonical_appconfig_field_without_io(
    document, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail(
            "schema parsing must not perform physical admission or instruction IO"
        )

    monkeypatch.setattr(
        "agent_workflow.app_config.validate_sandbox_state_dir", forbidden
    )
    monkeypatch.setattr(Path, "read_text", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)
    monkeypatch.setattr(Path, "resolve", forbidden)
    assert load(document).sandbox_state_dir == Path(document["sandbox_state_dir"])
    del document["sandbox_state_dir"]
    with pytest.raises(ConfigurationError):
        load(document)
    assert (
        load(document, "ci").sandbox_state_dir
        == Path.home() / ".agent-workflow/sandbox-fences"
    )


@pytest.mark.parametrize("ci_gate,dispatch_gate", [(False, True), (True, False)])
@pytest.mark.parametrize("mode", ["ci", "dispatch"])
def test_selected_mode_gate_precedence_preserves_shared_repair_policy(
    document, monkeypatch, ci_gate, dispatch_gate, mode
):
    from agent_workflow.domain.review.policy import require_ci

    document["ci"]["gate_required"] = ci_gate
    document["dispatch"]["gate_required"] = dispatch_gate
    monkeypatch.setenv("WFC_CI_GATE_REQUIRED", "invalid-ignored-input")
    config = load(document, mode)
    expected = ci_gate if mode == "ci" else dispatch_gate
    assert config.ci_gate_required is expected
    assert require_ci(config.ci_gate_required, "CI_REPAIR_HANDOFF", False) is False
    assert require_ci(config.ci_gate_required, "CI_REPAIR_HANDOFF", True) is True


@pytest.mark.parametrize("failure", ["read-only", "missing-app-credential"])
def test_selected_agent_identity_chain_is_validated(document, failure):
    if failure == "read-only":
        document["dispatch"]["worker_identity"] = "controller"
        document["agents"][0]["identity_ref"] = "controller"
    else:
        document["identities"][1]["credential"] = "missing-key"
    with pytest.raises(ConfigurationError):
        load(document)


@pytest.mark.parametrize(
    "value",
    [
        "!!timestamp invalid-date",
        '!!float ""',
        '!!int ""',
        "!!int +",
        "!!bool invalid-bool",
        "!!null invalid-null",
        "!!binary Zm9v",
        "!!set {item: null}",
        "!!omap [{item: 1}]",
        "!!str [item]",
        "2026-01-01",
    ],
)
@pytest.mark.parametrize("mode", ["ci", "dispatch"])
def test_malformed_or_unsupported_yaml_tags_are_redacted(document, value, mode):
    text = yaml.safe_dump(document)
    assert "version: 1" in text
    text = text.replace("version: 1", f"version: {value}", 1)
    with pytest.raises(ConfigurationError) as caught:
        AppConfig.from_yaml(text, mode=mode)
    assert str(caught.value) == "invalid Controller YAML configuration"
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None


@pytest.fixture
def selected_environment(document, tmp_path):
    secret = tmp_path / ".secret"
    secret.mkdir()
    controller = secret / "controller.pem"
    worker = secret / "worker.pem"
    controller.write_text("synthetic unused controller key")
    worker.write_text("synthetic unused worker key")
    return {
        "PG_RUNTIME_DSN": "postgresql+psycopg://user:synthetic@127.0.0.1/config_test",
        "WFC_CONTROLLER_KEY_FILE": controller.as_posix(),
        "WFC_CODER_KEY_FILE": worker.as_posix(),
    }


@pytest.mark.parametrize("mode", ["ci", "dispatch"])
def test_selected_resolution_is_typed_and_redacts_secrets(
    document, selected_environment, mode
):
    from agent_workflow.app_config import resolve_controller_settings
    from agent_workflow.infrastructure.config.resolved_controller import (
        ResolvedControllerSettings,
        WorkerSettings,
    )

    document["ci"]["gate_required"] = False
    settings = resolve_controller_settings(
        load(document, mode), mode=mode, environ=selected_environment
    )
    assert isinstance(settings, ResolvedControllerSettings)
    assert settings.controller.app_id == document["identities"][0]["app_id"]
    assert settings.app_config.ci_gate_required is (mode == "dispatch")
    if mode == "dispatch":
        assert isinstance(settings.worker, WorkerSettings)
        assert settings.worker.app_id == document["identities"][1]["app_id"]
        assert settings.worker.controller_github_app is settings.controller
        assert settings.worker.tasks["EXAMPLE-001"].write_paths == ("src", "docs")
        assert settings.worker.model == document["agents"][0]["model"]
        with pytest.raises(TypeError):
            settings.worker.tasks["OTHER"] = settings.worker.tasks["EXAMPLE-001"]
    else:
        assert settings.worker is None
    for secret in selected_environment.values():
        assert secret not in repr(settings)


@pytest.mark.parametrize("mode", ["ci", "dispatch"])
@pytest.mark.parametrize(
    "field",
    [
        "PG_RUNTIME_DSN",
        "WFC_CONTROLLER_KEY_FILE",
        "WFC_CI_GATE_REQUIRED",
        "WFC_SANDBOX_STATE_DIR",
    ],
)
def test_missing_or_conflicting_sources_fail_redacted(
    document, selected_environment, mode, field
):
    from agent_workflow.app_config import resolve_controller_settings

    if field.startswith("WFC_"):
        selected_environment[field] = "synthetic-conflicting-secret"
    else:
        del selected_environment[field]
    with pytest.raises(ConfigurationError) as caught:
        resolve_controller_settings(
            load(document, mode), mode=mode, environ=selected_environment
        )
    assert str(caught.value) == "invalid Controller selected-mode configuration"
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None


@pytest.mark.parametrize(
    "field",
    ["PG_RUNTIME_DSN", "WFC_CONTROLLER_KEY_FILE", "WFC_CODER_KEY_FILE"],
)
@pytest.mark.parametrize(
    "value",
    ["", "relative/secret.pem", "/missing/synthetic-secret.pem", "secret\x00value"],
)
def test_malformed_selected_sources_fail_without_values(
    document, selected_environment, field, value
):
    from agent_workflow.app_config import resolve_controller_settings

    selected_environment[field] = value
    with pytest.raises(ConfigurationError) as caught:
        resolve_controller_settings(
            load(document), mode="dispatch", environ=selected_environment
        )
    assert str(caught.value) == "invalid Controller selected-mode configuration"
    assert caught.value.__context__ is None


def test_ci_resolution_never_accesses_worker_inputs_or_physical_admission(
    document, selected_environment, monkeypatch
):
    from agent_workflow.app_config import resolve_controller_settings

    class SelectedOnly(dict):
        def __getitem__(self, key):
            assert key in {"PG_RUNTIME_DSN", "WFC_CONTROLLER_KEY_FILE"}
            return super().__getitem__(key)

    config = load(document, "ci")

    def forbidden(*args, **kwargs):
        pytest.fail("CI resolution performed physical sandbox or instruction IO")

    monkeypatch.setattr(Path, "read_text", forbidden)
    monkeypatch.setattr(Path, "read_bytes", forbidden)
    monkeypatch.setattr(
        "agent_workflow.app_config.validate_sandbox_state_dir", forbidden
    )
    selected_environment.pop("WFC_CODER_KEY_FILE")
    assert (
        resolve_controller_settings(
            config, mode="ci", environ=SelectedOnly(selected_environment)
        ).worker
        is None
    )
    with pytest.raises(ConfigurationError):
        resolve_controller_settings(
            load(document), mode="dispatch", environ=selected_environment
        )


@pytest.mark.parametrize("mode", ["--once", "--ci-once", "--ci-watch"])
@pytest.mark.parametrize(
    "failure",
    [
        "legacy-json",
        "malformed-yaml",
        "missing-file",
        "missing-key",
        "missing-worker-key",
        "conflict",
    ],
)
def test_real_cli_rejects_before_resource_effects(
    document, selected_environment, tmp_path, monkeypatch, capsys, mode, failure
):
    from contextlib import nullcontext
    from unittest.mock import Mock

    from agent_workflow.interfaces.cli.controller_cli import run_controller_cli

    for field in (
        "WFC_CI_GATE_REQUIRED",
        "WFC_SANDBOX_STATE_DIR",
        "WFC_CODER_KEY_FILE",
    ):
        monkeypatch.delenv(field, raising=False)
    for key, value in selected_environment.items():
        monkeypatch.setenv(key, value)
    path = tmp_path / (
        "controller.json" if failure == "legacy-json" else "controller.yaml"
    )
    path.write_text(yaml.safe_dump(document))
    if failure == "legacy-json":
        path.write_text('{"controller_github_app": {}, "pem": "synthetic-secret"}')
    elif failure == "malformed-yaml":
        path.write_text("version: [synthetic-secret")
    elif failure == "missing-file":
        path.unlink()
    elif failure == "missing-key":
        monkeypatch.delenv("WFC_CONTROLLER_KEY_FILE")
    elif failure == "missing-worker-key":
        monkeypatch.delenv("WFC_CODER_KEY_FILE")
        # CI does not require Worker secrets; force only the Dispatch case here.
        if mode != "--once":
            monkeypatch.delenv("WFC_CONTROLLER_KEY_FILE")
    elif failure == "conflict":
        monkeypatch.setenv("WFC_CI_GATE_REQUIRED", "1")
    monkeypatch.setattr(sys, "argv", ["controller", str(path), mode])
    compose = Mock(side_effect=AssertionError("invalid input reached composition"))
    with pytest.raises(SystemExit) as caught:
        run_controller_cli(
            compose_ci=compose, compose_dispatch=compose, log_scope=nullcontext
        )
    assert caught.value.code == (1 if mode == "--once" else 2)
    compose.assert_not_called()
    captured = capsys.readouterr()
    assert not captured.out
    assert "synthetic-secret" not in captured.err
    assert "Traceback" not in captured.err


def test_fixture_image_is_not_a_production_yaml_setting(document):
    document["agents"][0]["runtime_image"] = "fixture:tag"
    with pytest.raises(ConfigurationError):
        load(document)


def _posix_selected_env(monkeypatch):
    monkeypatch.setattr(Path, "is_file", lambda self: str(self).endswith(".pem"))
    return {
        "PG_RUNTIME_DSN": "postgresql+psycopg://user:synthetic@127.0.0.1/config_test",
        "WFC_CONTROLLER_KEY_FILE": "/run/secrets/controller.pem",
        "WFC_CODER_KEY_FILE": "/run/secrets/worker.pem",
    }


def test_ac01_plug_n_play_agent_settings_and_allowlists(document, monkeypatch):
    from agent_workflow.app_config import resolve_controller_settings

    selected_environment = _posix_selected_env(monkeypatch)
    agent = document["agents"][0]
    del agent["model"]
    agent.pop("effort", None)
    agent["enabled"] = True
    agent["default_model"] = "gpt-5.4"
    agent["default_effort"] = "high"
    agent["allowed_models"] = ["gpt-5.4", "gpt-5.3-codex"]
    agent["allowed_providers"] = ["openai"]

    # Disabled unselected catalog agent is allowed.
    disabled = copy.deepcopy(agent)
    disabled.update(id="claude-code", runtime="claude", enabled=False)
    document["agents"].append(disabled)

    cfg = load(document)
    assert cfg.agents[0].resolved_model == "gpt-5.4"
    assert cfg.agents[0].resolved_effort == "high"
    assert cfg.agents[0].allowed_models == ("gpt-5.4", "gpt-5.3-codex")
    assert cfg.agents[0].allowed_providers == ("openai",)
    assert cfg.agents[1].enabled is False

    resolved = resolve_controller_settings(
        cfg, mode="dispatch", environ=selected_environment
    )
    assert resolved.worker is not None
    assert resolved.worker.model == "gpt-5.4"
    assert resolved.worker.effort == "high"

    # Selected agent disabled -> fail closed.
    bad_disabled = copy.deepcopy(document)
    bad_disabled["agents"][0]["enabled"] = False
    with pytest.raises(ConfigurationError):
        load(bad_disabled)

    # Missing both model and default_model -> fail closed.
    missing_model = copy.deepcopy(document)
    del missing_model["agents"][0]["default_model"]
    with pytest.raises(ConfigurationError):
        load(missing_model)

    # Conflicting model and default_model -> fail closed.
    conflict_model = copy.deepcopy(document)
    conflict_model["agents"][0]["model"] = "other-model"
    with pytest.raises(ConfigurationError):
        load(conflict_model)

    # Model outside allowed_models -> fail closed.
    bad_allow_model = copy.deepcopy(document)
    bad_allow_model["agents"][0]["allowed_models"] = ["gpt-5.3-codex"]
    with pytest.raises(ConfigurationError):
        load(bad_allow_model)

    # Provider outside allowed_providers -> fail closed.
    bad_allow_provider = copy.deepcopy(document)
    bad_allow_provider["agents"][0]["allowed_providers"] = ["anthropic"]
    with pytest.raises(ConfigurationError):
        load(bad_allow_provider)


def test_ac02_generalized_agent_auth_credentials(document, monkeypatch):
    from agent_workflow.app_config import resolve_controller_settings

    selected_environment = _posix_selected_env(monkeypatch)
    # Generalized volume + purpose slug.
    doc_vol = copy.deepcopy(document)
    doc_vol["credentials"][2]["volume"] = "agent-workflow-claude-auth-main"
    doc_vol["credentials"][2]["purpose"] = "claude-auth"
    assert load(doc_vol).credentials[2].purpose == "claude-auth"

    # Env-var based agent-auth (API_KEY / TOKEN / AUTH_FILE).
    for env_name, purpose in (
        ("ANTHROPIC_API_KEY", "claude-auth"),
        ("ANTIGRAVITY_TOKEN", "antigravity-auth"),
        ("OPENCODE_AUTH_FILE", "opencode-auth"),
    ):
        doc_env = copy.deepcopy(document)
        doc_env["credentials"][2] = {
            "id": doc_env["credentials"][2]["id"],
            "kind": "agent-auth",
            "env": env_name,
            "purpose": purpose,
        }
        cfg = load(doc_env)
        assert cfg.credentials[2].env == env_name
        assert cfg.credentials[2].volume is None
        resolved = resolve_controller_settings(
            cfg, mode="dispatch", environ=selected_environment
        )
        assert resolved.worker is not None
        assert resolved.worker.agent_auth_env == env_name
        assert resolved.worker.codex_auth_volume == ""

    # Both volume and env set -> fail closed.
    both = copy.deepcopy(document)
    both["credentials"][2]["env"] = "OPENAI_API_KEY"
    with pytest.raises(ConfigurationError):
        load(both)

    # Neither volume nor env set -> fail closed.
    neither = copy.deepcopy(document)
    del neither["credentials"][2]["volume"]
    with pytest.raises(ConfigurationError):
        load(neither)

    # Invalid env suffix -> fail closed.
    bad_env = copy.deepcopy(document)
    bad_env["credentials"][2] = {
        "id": bad_env["credentials"][2]["id"],
        "kind": "agent-auth",
        "env": "OPENAI_SECRET",
        "purpose": "codex-auth",
    }
    with pytest.raises(ConfigurationError):
        load(bad_env)


def test_ac03_role_default_agent_and_worktrees_root(document, monkeypatch):
    from agent_workflow.app_config import resolve_controller_settings

    selected_environment = _posix_selected_env(monkeypatch)
    # default_agent alias on RoleSettings + worktrees_root allowing empty/omitted tasks.
    doc = copy.deepcopy(document)
    agent_id = doc["roles"][0].pop("agent")
    doc["roles"][0]["default_agent"] = agent_id
    doc["dispatch"]["worktrees_root"] = "/srv/worktrees"
    del doc["dispatch"]["tasks"]
    cfg = load(doc)
    assert cfg.roles[0].resolved_agent == agent_id
    assert cfg.dispatch.worktrees_root == "/srv/worktrees"
    assert cfg.dispatch.tasks == ()

    resolved = resolve_controller_settings(
        cfg, mode="dispatch", environ=selected_environment
    )
    assert resolved.worker is not None
    assert resolved.worker.worktrees_root == "/srv/worktrees"
    assert dict(resolved.worker.tasks) == {}

    # Empty list tasks also allowed with worktrees_root.
    doc["dispatch"]["tasks"] = []
    assert load(doc).dispatch.tasks == ()

    # Relative worktrees_root rejected.
    bad_root = copy.deepcopy(doc)
    bad_root["dispatch"]["worktrees_root"] = "relative/worktrees"
    with pytest.raises(ConfigurationError):
        load(bad_root)

    # Neither agent nor default_agent -> rejected.
    no_agent = copy.deepcopy(doc)
    del no_agent["roles"][0]["default_agent"]
    with pytest.raises(ConfigurationError):
        load(no_agent)

    # Conflicting agent and default_agent -> rejected.
    conflict_agent = copy.deepcopy(doc)
    conflict_agent["roles"][0]["agent"] = "other-agent"
    with pytest.raises(ConfigurationError):
        load(conflict_agent)

    # Unselected role referencing unknown agent -> rejected in dispatch mode.
    missing_ref = copy.deepcopy(doc)
    missing_ref["roles"].append(
        {
            "id": "tl",
            "phase": "review",
            "default_agent": "nonexistent-agent",
            "role_instructions": "docs/review-policy.md",
            "phase_instructions": "docs/tasks/TASK-001.md",
        }
    )
    with pytest.raises(ConfigurationError):
        load(missing_ref)


@pytest.mark.parametrize(
    "path",
    [
        "D:/WORK/runtime/agent-workflow/scratch",
        "C:/secrets/app.pem",
        "d:/work/fences",
        "/srv/scratch",
    ],
)
def test_absolute_path_accepts_canonical_windows_and_posix_paths(path):
    from agent_workflow.infrastructure.config.controller_settings import absolute_path

    assert absolute_path(path) == path


@pytest.mark.parametrize(
    "path",
    [
        "D:/",
        "D:relative/path",
        r"D:\WORK\foo",
        "D:/WORK\\foo",
        "D:/WORK/../escape",
        "D:/WORK/./same",
        "D:/WORK//double",
        "D:/WORK/a:b",
        "D:/WORK/$SECRET",
        "D:/WORK/~user",
        "D:/WORK/\x00null",
        "//server/share",
    ],
)
def test_absolute_path_rejects_invalid_windows_and_unc_paths(path):
    from agent_workflow.infrastructure.config.controller_settings import absolute_path

    with pytest.raises(ValueError, match="invalid absolute path"):
        absolute_path(path)


def test_yaml_accepts_canonical_windows_forward_slash_paths(document):
    doc = copy.deepcopy(document)
    doc["system"]["scratch"] = "D:/WORK/runtime/agent-workflow/scratch"
    doc["sandbox_state_dir"] = "D:/WORK/runtime/agent-workflow/fences"
    doc["dispatch"]["worktrees_root"] = "D:/WORK/Project/agent-workflow/.worktrees"
    del doc["dispatch"]["tasks"]
    cfg = load(doc)
    assert cfg.system.scratch == "D:/WORK/runtime/agent-workflow/scratch"
    assert cfg.dispatch.worktrees_root == "D:/WORK/Project/agent-workflow/.worktrees"


def test_image_tag_schema_and_auto_resolve(document, tmp_path, monkeypatch):
    from agent_workflow.interfaces.cli.controller_config import read_controller_config

    selected_environment = _posix_selected_env(monkeypatch)
    for key, value in selected_environment.items():
        monkeypatch.setenv(key, value)

    trusted_digest = "sha256:" + "a" * 64
    codex_digest = "sha256:" + "b" * 64
    doc = copy.deepcopy(document)
    doc["trusted_git"]["image"] = "agent-workflow-trusted-git:latest"
    doc["agents"][0]["image"] = "ghcr.io/builacviet/agent-workflow-codex:v1.0.0"

    yaml_path = tmp_path / "controller.yaml"
    yaml_path.write_text(yaml.safe_dump(doc))

    calls: list[str] = []

    def fake_resolver(image: str) -> str:
        calls.append(image)
        return {
            "agent-workflow-trusted-git:latest": trusted_digest,
            "ghcr.io/builacviet/agent-workflow-codex:v1.0.0": codex_digest,
        }[image]

    resolved = read_controller_config(
        yaml_path, mode="dispatch", image_resolver=fake_resolver
    )
    assert resolved.worker is not None
    assert resolved.worker.trusted_git_image_id == trusted_digest
    assert resolved.worker.agent_runtime_image_id == codex_digest
    assert calls == [
        "agent-workflow-trusted-git:latest",
        "ghcr.io/builacviet/agent-workflow-codex:v1.0.0",
    ]

    # sha256 passthrough does not invoke resolver.
    passthrough_calls: list[str] = []
    yaml_path.write_text(yaml.safe_dump(document))
    resolved_sha = read_controller_config(
        yaml_path,
        mode="dispatch",
        image_resolver=lambda img: passthrough_calls.append(img) or "",
    )
    assert resolved_sha.worker is not None
    assert resolved_sha.worker.trusted_git_image_id == document["trusted_git"]["image"]
    assert resolved_sha.worker.agent_runtime_image_id == document["agents"][0]["image"]
    assert passthrough_calls == []

    # ci mode does not invoke resolver.
    yaml_path.write_text(yaml.safe_dump(doc))
    resolved_ci = read_controller_config(
        yaml_path,
        mode="ci",
        image_resolver=lambda img: pytest.fail(f"unexpected inspect for {img}"),
    )
    assert resolved_ci.worker is None


def test_image_tag_resolve_fail_closed_and_docker_inspect(
    document, tmp_path, monkeypatch
):
    from agent_workflow.interfaces.cli.controller_config import read_controller_config

    selected_environment = _posix_selected_env(monkeypatch)
    for key, value in selected_environment.items():
        monkeypatch.setenv(key, value)

    doc = copy.deepcopy(document)
    doc["trusted_git"]["image"] = "agent-workflow-trusted-git:latest"
    doc["agents"][0]["image"] = "agent-workflow-codex:latest"
    yaml_path = tmp_path / "controller.yaml"
    yaml_path.write_text(yaml.safe_dump(doc))

    # Missing/failed resolver -> ConfigurationError.
    def missing_resolver(_image: str) -> str:
        raise ValueError("not found")

    with pytest.raises(ConfigurationError):
        read_controller_config(
            yaml_path, mode="dispatch", image_resolver=missing_resolver
        )

    # Malformed resolver output -> ConfigurationError.
    with pytest.raises(ConfigurationError):
        read_controller_config(
            yaml_path, mode="dispatch", image_resolver=lambda _img: "not-a-digest"
        )

    # Two distinct tags resolving to the same digest -> ConfigurationError.
    same_digest = "sha256:" + "c" * 64
    with pytest.raises(ConfigurationError):
        read_controller_config(
            yaml_path, mode="dispatch", image_resolver=lambda _img: same_digest
        )

    # Default docker image inspect subprocess path.
    trusted_digest = "sha256:" + "d" * 64
    codex_digest = "sha256:" + "e" * 64

    def fake_run(cmd, **_kwargs):
        image = cmd[-1]
        digest = (
            trusted_digest
            if image == "agent-workflow-trusted-git:latest"
            else codex_digest
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{digest}\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    resolved = read_controller_config(yaml_path, mode="dispatch")
    assert resolved.worker is not None
    assert resolved.worker.trusted_git_image_id == trusted_digest
    assert resolved.worker.agent_runtime_image_id == codex_digest

    # Non-zero docker image inspect -> fail closed.
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 1, stdout="", stderr="No such image"
        ),
    )
    with pytest.raises(ConfigurationError):
        read_controller_config(yaml_path, mode="dispatch")


@pytest.mark.parametrize(
    "bad_image",
    [
        "latest",
        "sha256:bad",
        "sha256:" + "A" * 64,
        ":latest",
        "agent-workflow-codex:",
        "bad image:latest",
    ],
)
def test_invalid_image_references_rejected(document, bad_image):
    doc = copy.deepcopy(document)
    doc["agents"][0]["image"] = bad_image
    with pytest.raises(ConfigurationError):
        load(doc)


def test_simplified_yaml_v2_dispatch_and_ci_defaults(tmp_path, monkeypatch):
    from agent_workflow.interfaces.cli.controller_config import read_controller_config

    selected_environment = _posix_selected_env(monkeypatch)
    for key, value in selected_environment.items():
        monkeypatch.setenv(key, value)

    v2_yaml = """\
version: 2
sandbox_state_dir: /var/lib/agent-workflow/sandbox-fences
system:
  scratch: /srv/agent-workflow/scratch
trusted_git:
  image: agent-workflow-trusted-git:latest
identities:
  controller:
    app_id: 1001
    installation_id: 2001
    app_slug: example-controller
    bot_id: 3001
    key_env: WFC_CONTROLLER_KEY_FILE
  worker:
    app_id: 1002
    installation_id: 2002
    app_slug: example-worker
    bot_id: 3002
    key_env: WFC_CODER_KEY_FILE
agent:
  model: gpt-5.4
  image: agent-workflow-codex:latest
  auth_volume: agent-workflow-codex-auth-example
dispatch:
  worktrees_root: /srv/agent-workflow/worktrees
"""
    assert len(v2_yaml.strip().splitlines()) <= 30

    cfg = AppConfig.from_yaml(v2_yaml, mode="dispatch")
    assert cfg.version == 1
    assert cfg.ci_gate_required is True
    assert cfg.system is not None
    assert cfg.system.repository == "builacviet/agent-workflow"
    assert cfg.database is not None
    assert cfg.database.env == "PG_RUNTIME_DSN"
    assert cfg.dispatch is not None
    assert cfg.dispatch.timeout_seconds == 1800
    assert cfg.dispatch.gate_required is True
    assert cfg.roles[0].role_instructions == "docs/roles/worker-dev.md"
    assert (
        cfg.roles[0].phase_instructions == "docs/conventions/engineering-standards.md"
    )

    yaml_path = tmp_path / "v2.yaml"
    yaml_path.write_text(v2_yaml)
    resolved = read_controller_config(
        yaml_path,
        mode="dispatch",
        image_resolver=lambda img: (
            "sha256:" + "1" * 64 if "trusted-git" in img else "sha256:" + "2" * 64
        ),
    )
    assert resolved.worker is not None
    assert resolved.worker.model == "gpt-5.4"
    assert resolved.worker.timeout_seconds == 1800
    assert resolved.worker.codex_auth_volume == "agent-workflow-codex-auth-example"
    assert resolved.worker.trusted_git_image_id == "sha256:" + "1" * 64
    assert resolved.worker.agent_runtime_image_id == "sha256:" + "2" * 64

    # Minimal v2 CI config.
    v2_ci = """\
version: 2
system:
  scratch: /srv/agent-workflow/scratch
identities:
  controller:
    app_id: 1001
    installation_id: 2001
    app_slug: example-controller
    bot_id: 3001
    key_env: EXAMPLE_CONTROLLER_KEY_FILE
"""
    ci_cfg = AppConfig.from_yaml(v2_ci, mode="ci")
    assert ci_cfg.ci_gate_required is True
    with pytest.raises(ConfigurationError):
        AppConfig.from_yaml(v2_ci, mode="dispatch")


def test_simplified_yaml_v2_overrides_and_fail_closed():
    # Explicit overrides preserved, including auth_env.
    v2_override = {
        "version": 2,
        "sandbox_state_dir": "/var/lib/agent-workflow/sandbox-fences",
        "system": {"scratch": "/srv/agent-workflow/scratch"},
        "trusted_git": {"image": "agent-workflow-trusted-git:latest"},
        "identities": {
            "controller": {
                "app_id": 1001,
                "installation_id": 2001,
                "app_slug": "example-controller",
                "bot_id": 3001,
                "key_env": "EXAMPLE_CONTROLLER_KEY_FILE",
            },
            "worker": {
                "app_id": 1002,
                "installation_id": 2002,
                "app_slug": "example-worker",
                "bot_id": 3002,
                "key_env": "EXAMPLE_WORKER_KEY_FILE",
            },
        },
        "agent": {
            "runtime": "claude",
            "provider": "anthropic",
            "model": "claude-sonnet",
            "image": "agent-workflow-claude:latest",
            "auth_env": "ANTHROPIC_API_KEY",
        },
        "roles": [
            {
                "role_instructions": "docs/custom-role.md",
                "phase_instructions": "docs/custom-phase.md",
            }
        ],
        "dispatch": {
            "gate_required": False,
            "timeout_seconds": 600,
            "worktrees_root": "/srv/worktrees",
        },
    }
    cfg = load(v2_override)
    assert cfg.ci_gate_required is False
    assert cfg.dispatch is not None
    assert cfg.dispatch.timeout_seconds == 600
    assert cfg.roles[0].role_instructions == "docs/custom-role.md"
    assert cfg.roles[0].phase_instructions == "docs/custom-phase.md"
    assert cfg.credentials[2].env == "ANTHROPIC_API_KEY"
    assert cfg.credentials[2].purpose == "claude-auth"

    # Both agent and agents -> fail closed.
    bad_both_agents = copy.deepcopy(v2_override)
    bad_both_agents["agents"] = [copy.deepcopy(v2_override["agent"])]
    with pytest.raises(ConfigurationError):
        load(bad_both_agents)

    # Both auth_volume and auth_env -> fail closed.
    bad_auth = copy.deepcopy(v2_override)
    bad_auth["agent"]["auth_volume"] = "agent-workflow-claude-auth-main"
    with pytest.raises(ConfigurationError):
        load(bad_auth)

    # Inline secret in v2 -> fail closed.
    bad_secret = copy.deepcopy(v2_override)
    bad_secret["agent"]["model"] = "sk-proj-abcdefgh123456789"
    with pytest.raises(ConfigurationError):
        load(bad_secret)


def test_identities_techlead_yaml_v1_and_v2_resolution(document, tmp_path):
    # v1 example includes identities.techlead with access: review.
    cfg_v1 = load(document)
    techlead_identity = next(i for i in cfg_v1.identities if i.id == "techlead")
    assert techlead_identity.access == "review"
    assert techlead_identity.app_id == 1003
    assert techlead_identity.installation_id == 2003
    assert techlead_identity.app_slug == "example-techlead"
    assert techlead_identity.bot_id == 3003

    # Unset or blank WFC_TECHLEAD_KEY_FILE disables opt-in techlead_github resolution.
    assert cfg_v1.resolve_techlead_github({}) is None
    assert cfg_v1.resolve_techlead_github({"WFC_TECHLEAD_KEY_FILE": ""}) is None

    pem_file = tmp_path / "techlead.pem"
    pem_file.write_text("dummy", encoding="utf-8")
    resolved_v1 = cfg_v1.resolve_techlead_github(
        {"WFC_TECHLEAD_KEY_FILE": str(pem_file)}
    )
    assert resolved_v1 is not None
    assert resolved_v1.app_id == 1003
    assert resolved_v1.installation_id == 2003
    assert resolved_v1.app_slug == "example-techlead"
    assert resolved_v1.bot_id == 3003
    assert resolved_v1.key_file == pem_file

    # Invalid key path fails closed.
    with pytest.raises(
        ValueError, match="Tech Lead GitHub connection disabled or invalid"
    ):
        cfg_v1.resolve_techlead_github({"WFC_TECHLEAD_KEY_FILE": "relative.pem"})

    # v2 YAML with identities.techlead and key_env defaults access to review.
    v2_yaml = """\
version: 2
sandbox_state_dir: /var/lib/agent-workflow/sandbox-fences
system:
  scratch: /srv/agent-workflow/scratch
trusted_git:
  image: agent-workflow-trusted-git:latest
identities:
  controller:
    app_id: 1001
    installation_id: 2001
    app_slug: example-controller
    bot_id: 3001
    key_env: WFC_CONTROLLER_KEY_FILE
  worker:
    app_id: 1002
    installation_id: 2002
    app_slug: example-worker
    bot_id: 3002
    key_env: WFC_CODER_KEY_FILE
  techlead:
    app_id: 1003
    installation_id: 2003
    app_slug: example-techlead
    bot_id: 3003
    key_env: WFC_TECHLEAD_KEY_FILE
agent:
  model: gpt-5.4
  image: agent-workflow-codex:latest
  auth_volume: agent-workflow-codex-auth-example
dispatch:
  worktrees_root: /srv/agent-workflow/worktrees
"""
    cfg_v2 = AppConfig.from_yaml(v2_yaml, mode="dispatch")
    resolved_v2 = cfg_v2.resolve_techlead_github(
        {"WFC_TECHLEAD_KEY_FILE": str(pem_file)}
    )
    assert resolved_v2 == resolved_v1

    # Backward compatibility: omitting identities.techlead still succeeds.
    without_tl = copy.deepcopy(document)
    without_tl["identities"] = [
        item for item in without_tl["identities"] if item["id"] != "techlead"
    ]
    without_tl["credentials"] = [
        item for item in without_tl["credentials"] if item["id"] != "techlead-key"
    ]
    cfg_no_tl = load(without_tl)
    assert (
        cfg_no_tl.resolve_techlead_github({"WFC_TECHLEAD_KEY_FILE": str(pem_file)})
        is None
    )

    # Invalid access on techlead identity fails closed.
    bad_access = copy.deepcopy(document)
    for item in bad_access["identities"]:
        if item["id"] == "techlead":
            item["access"] = "worker"
    with pytest.raises(ConfigurationError):
        load(bad_access)
