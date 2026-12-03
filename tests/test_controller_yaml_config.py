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
    guide = Path("docs/guides/controller-configuration.md").read_text()
    return yaml.safe_load(guide.split("```yaml\n", 1)[1].split("```", 1)[0])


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
        (("version",), 2),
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
        (("credentials", 1, "env"), "EXAMPLE_CONTROLLER_KEY_FILE"),
        (("credentials", 0, "env"), "secret-value"),
        (("credentials", 0, "value"), "inline-secret"),
        (("credentials", 2, "volume"), "techlead-review-poc_codex_auth"),
        (("credentials", 2, "volume"), "agent-workflow-codex-auth-x:/mount"),
        (("credentials", 2, "purpose"), "other"),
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
        app_id=1003,
        installation_id=2003,
        app_slug="example-worker-two",
        bot_id=3003,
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
    assert config.identities[2].credential == "worker-two-key"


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


@pytest.mark.parametrize("field", ["tasks", "seccomp_profile", "seccomp_sha256"])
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
        (("dispatch", "seccomp_profile"), "relative/profile.json"),
        (("dispatch", "seccomp_profile"), "/etc/../profile.json"),
        (("dispatch", "seccomp_sha256"), "a" * 63),
        (("dispatch", "seccomp_sha256"), "A" * 64),
        (("dispatch", "seccomp_sha256"), "sha256:" + "a" * 64),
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
