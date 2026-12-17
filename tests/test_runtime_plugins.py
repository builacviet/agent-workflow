"""Offline V1 plugin contract checks using synthetic runtime output."""

from dataclasses import replace

import pytest

from agent_workflow.application.exceptions import (
    ApplicationError,
    InvalidApplicationRequestError,
    RuntimeAdmissionError,
    RuntimeContractError,
)
from agent_workflow.application.runtime.dtos import (
    RuntimeManifest,
    RuntimePlan,
    RuntimeRequest,
    RuntimeSpec,
    WorkerResult,
)
from agent_workflow.domain.exceptions import BusinessRuleError, DomainError
from agent_workflow.infrastructure.runtime.codex_plugin import CodexCLIPlugin
from agent_workflow.infrastructure.runtime.registry import RuntimeRegistry

FAKE_IMAGE_ID = "sha256:" + "b" * 64


def test_runtime_error_ownership_is_application_only():
    for error_type in (RuntimeAdmissionError, RuntimeContractError):
        assert issubclass(error_type, ApplicationError)
        assert not issubclass(error_type, DomainError)
        assert not issubclass(error_type, InvalidApplicationRequestError)


class FakePlugin:
    manifest = RuntimeManifest(
        runtime="fake",
        declared_runtime_version="fixture-1",
        supported_combinations=frozenset(
            {
                ("fixture", "fixture-model", "medium"),
                ("fixture", "fixture-fast", "low"),
                ("other", "other-model", "low"),
            }
        ),
        capabilities=frozenset({"workspace-read", "workspace-write"}),
        approved_image_id=FAKE_IMAGE_ID,
    )

    def plan(self, request: RuntimeRequest) -> RuntimePlan:
        command = ("fake-exec", request.spec.model)
        if request.spec.effort is not None:
            command += (request.spec.effort,)
        return RuntimePlan(command)

    def result(self, request: RuntimeRequest, output: bytes) -> WorkerResult:
        assert output == b"fixture"
        return WorkerResult(request, self.manifest.declared_runtime_version)


@pytest.fixture
def registry():
    return RuntimeRegistry((CodexCLIPlugin("sha256:" + "2" * 64), FakePlugin()))


@pytest.fixture
def request_spec():
    return RuntimeRequest(
        spec=RuntimeSpec("codex", "openai", "gpt-6-luna"),
        role="dev",
        phase="code",
        dispatch_id="a" * 32,
        input_sha="b" * 40,
        required_capabilities=frozenset({"workspace-write"}),
    )


def test_r01_codex_plugin_registration(registry, request_spec, monkeypatch):
    plugin = registry._plugins[request_spec.spec.runtime][1]

    def forbidden(*args):
        pytest.fail("preflight must not invoke the plugin")

    with monkeypatch.context() as patch:
        patch.setattr(plugin, "plan", forbidden)
        patch.setattr(plugin, "result", forbidden)
        registry.validate_selection(
            request_spec.spec,
            role=request_spec.role,
            phase=request_spec.phase,
            required_capabilities=request_spec.required_capabilities,
        )
    plan = registry.plan(request_spec)
    assert plan.command == ("code",)
    assert plan.env == (
        ("WFC_PLUGIN_RUNTIME", "codex"),
        ("WFC_PLUGIN_MODEL", "gpt-6-luna"),
    )
    from agent_workflow.contracts.agent_runtime import (
        AgentSpec,
        ExecuteAgentResponse,
        encode_response,
    )

    receipt = encode_response(
        ExecuteAgentResponse(
            1,
            request_spec.dispatch_id,
            request_spec.input_sha,
            AgentSpec("codex", "openai", request_spec.spec.model, None),
            "0.161.0",
            0,
        )
    ).encode()
    result = registry.result(
        request_spec, receipt, observed_image_id="sha256:" + "2" * 64
    )
    assert result.request == request_spec
    assert result.declared_runtime_version == "0.161.0"
    assert result.exit_code == 0
    assert registry.approved_image_id(request_spec) == "sha256:" + "2" * 64
    assert result.observed_image_id == "sha256:" + "2" * 64


@pytest.fixture
def fake_request(request_spec):
    return replace(
        request_spec,
        spec=RuntimeSpec("fake", "fixture", "fixture-model", "medium"),
        required_capabilities=frozenset({"workspace-read", "workspace-write"}),
    )


def test_r02_fake_plugin_substitution(registry, fake_request):
    assert registry.plan(fake_request).command == (
        "fake-exec",
        "fixture-model",
        "medium",
    )
    assert registry.approved_image_id(fake_request) == FAKE_IMAGE_ID
    result = registry.result(fake_request, b"fixture", observed_image_id=FAKE_IMAGE_ID)
    assert result == WorkerResult(
        fake_request, "fixture-1", observed_image_id=FAKE_IMAGE_ID
    )
    registry.validate_result(fake_request, result, observed_image_id=FAKE_IMAGE_ID)
    with pytest.raises(RuntimeContractError, match="differs from approved pin"):
        registry.validate_result(fake_request, result)


def test_r03_unsupported_runtime(registry, request_spec):
    request = replace(request_spec, spec=replace(request_spec.spec, runtime="other"))
    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime$"):
        registry.plan(request)
    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime$"):
        registry.validate_selection(
            request.spec,
            role=request.role,
            phase=request.phase,
            required_capabilities=request.required_capabilities,
        )


def test_r04_unsupported_capability(registry, request_spec):
    request = replace(request_spec, required_capabilities=frozenset({"host-shell"}))
    with pytest.raises(RuntimeAdmissionError, match="unsupported runtime capability"):
        registry.plan(request)


@pytest.mark.parametrize(
    ("role", "phase"),
    [
        ("dev", "prepare"),
        ("dev", "test"),
        ("dev", "publish"),
        ("qc", "code"),
        ("tl-reviewer", "code"),
    ],
)
def test_r05_role_and_phase_preserved(registry, request_spec, role, phase):
    request = replace(request_spec, role=role, phase=phase)
    with pytest.raises(RuntimeAdmissionError, match="Dev code phase"):
        registry.plan(request)


@pytest.mark.parametrize(
    ("field", "value"),
    [("provider", "other"), ("model", "unknown-model"), ("effort", "unapproved")],
)
def test_r06_no_silent_fallback(registry, request_spec, field, value):
    request = replace(request_spec, spec=replace(request_spec.spec, **{field: value}))
    with pytest.raises(
        RuntimeAdmissionError, match="unsupported runtime provider, model or effort"
    ):
        registry.plan(request)


@pytest.mark.parametrize(
    ("field", "value"),
    [("provider", "other"), ("model", "fixture-fast"), ("effort", "low")],
)
def test_r06_individually_known_values_do_not_approve_a_tuple(
    registry, fake_request, field, value
):
    request = replace(fake_request, spec=replace(fake_request.spec, **{field: value}))
    with pytest.raises(
        RuntimeAdmissionError, match="unsupported runtime provider, model or effort"
    ):
        registry.plan(request)


def test_r06_adapter_failure_does_not_select_another_plugin(fake_request):
    class FailingPlugin(FakePlugin):
        def plan(self, request: RuntimeRequest) -> RuntimePlan:
            raise BusinessRuleError("fixture launch rejected")

    registry = RuntimeRegistry((CodexCLIPlugin("sha256:" + "2" * 64), FailingPlugin()))
    with pytest.raises(BusinessRuleError, match="fixture launch rejected"):
        registry.plan(fake_request)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("dispatch_id", "c" * 32),
        ("input_sha", "c" * 40),
        ("spec", RuntimeSpec("codex", "openai", "other-model")),
        ("required_capabilities", frozenset()),
    ],
)
def test_r07_wrong_provenance_rejected(registry, request_spec, field, value):
    wrong_request = replace(request_spec, **{field: value})
    result = WorkerResult(
        wrong_request, "0.161.0", observed_image_id="sha256:" + "2" * 64
    )
    with pytest.raises(
        RuntimeContractError, match="invalid runtime result or provenance"
    ):
        registry.validate_result(
            request_spec, result, observed_image_id="sha256:" + "2" * 64
        )


@pytest.mark.parametrize("value", [False, 1, "0"])
def test_r07_invalid_exit_rejected(registry, request_spec, value):
    result = WorkerResult(
        request_spec, "0.161.0", exit_code=value, observed_image_id="sha256:" + "2" * 64
    )
    with pytest.raises(
        RuntimeContractError, match="invalid runtime result or provenance"
    ):
        registry.validate_result(
            request_spec, result, observed_image_id="sha256:" + "2" * 64
        )


def test_r07_wrong_adapter_version_rejected(registry, request_spec):
    result = WorkerResult(
        request_spec, "fixture-1", observed_image_id="sha256:" + "2" * 64
    )
    with pytest.raises(
        RuntimeContractError, match="invalid runtime result or provenance"
    ):
        registry.validate_result(
            request_spec, result, observed_image_id="sha256:" + "2" * 64
        )


def test_r08_output_cannot_attest_model_or_effort(registry, request_spec):
    output = b'{"model":"fixture-model","effort":"medium","telemetry":"VERIFIED"}'
    with pytest.raises(RuntimeContractError):
        registry.result(request_spec, output)


@pytest.mark.parametrize(
    "telemetry",
    [
        {"telemetry": "VERIFIED"},
        {"observed_model": "fixture-model"},
        {"observed_effort": "medium"},
    ],
)
def test_r08_adapter_cannot_attest_model_or_effort(fake_request, telemetry):
    class UntrustedTelemetryPlugin(FakePlugin):
        def result(self, request: RuntimeRequest, output: bytes) -> WorkerResult:
            return WorkerResult(
                request, self.manifest.declared_runtime_version, **telemetry
            )

    registry = RuntimeRegistry((UntrustedTelemetryPlugin(),))
    with pytest.raises(
        RuntimeContractError, match="unverified model or effort telemetry"
    ):
        registry.result(fake_request, b"fixture", observed_image_id=FAKE_IMAGE_ID)


@pytest.mark.parametrize("pin", ["fixture:latest", "sha256:" + "B" * 64])
def test_reject_mutable_or_invalid_approved_image_identity(pin):
    with pytest.raises(
        RuntimeAdmissionError, match="invalid approved runtime image ID"
    ):
        replace(FakePlugin.manifest, approved_image_id=pin)


def test_reject_new_plugin_without_pin():
    class UnpinnedPlugin(FakePlugin):
        manifest = replace(FakePlugin.manifest, approved_image_id=None)

    with pytest.raises(
        RuntimeAdmissionError, match="approved runtime image ID required"
    ):
        RuntimeRegistry((UnpinnedPlugin(),))


def test_builtin_identity_is_reserved():
    class ImpersonatingPlugin(CodexCLIPlugin):
        manifest = replace(CodexCLIPlugin.manifest, approved_image_id=FAKE_IMAGE_ID)

    with pytest.raises(RuntimeAdmissionError, match="reserved built-in Codex runtime"):
        RuntimeRegistry((ImpersonatingPlugin(),))


@pytest.mark.parametrize("observed", [None, "sha256:" + "c" * 64])
def test_reject_missing_or_mismatched_launch_evidence(registry, fake_request, observed):
    with pytest.raises(RuntimeContractError, match="differs from approved pin"):
        registry.result(fake_request, b"fixture", observed_image_id=observed)


def test_reject_adapter_claim_of_launch_evidence(fake_request):
    class SpoofingPlugin(FakePlugin):
        def result(self, request: RuntimeRequest, output: bytes) -> WorkerResult:
            return replace(
                super().result(request, output), observed_image_id=FAKE_IMAGE_ID
            )

    registry = RuntimeRegistry((SpoofingPlugin(),))
    with pytest.raises(
        RuntimeContractError, match="adapter cannot attest the launch image"
    ):
        registry.result(fake_request, b"fixture", observed_image_id=FAKE_IMAGE_ID)


def test_reject_duplicate_and_unknown_interface_version():
    with pytest.raises(RuntimeAdmissionError, match="duplicate runtime registration"):
        RuntimeRegistry(
            (CodexCLIPlugin("sha256:" + "2" * 64), CodexCLIPlugin("sha256:" + "2" * 64))
        )

    class UnknownInterfacePlugin(CodexCLIPlugin):
        manifest = replace(CodexCLIPlugin.manifest, api_version=2)

    with pytest.raises(
        RuntimeAdmissionError, match="unsupported runtime plugin interface"
    ):
        RuntimeRegistry((UnknownInterfacePlugin(),))


@pytest.mark.parametrize(
    ("command", "env"),
    [
        (("prepare",), ()),
        (("publish",), ()),
        (("code",), (("HOME", "/workspace"),)),
        (("code",), (("OPENAI_API_KEY", "synthetic"),)),
        (("code",), (("WFC_PLUGIN_MODEL", "model\0extra"),)),
        (("code",), (("WFC_PLUGIN_MODEL", "first"), ("WFC_PLUGIN_MODEL", "second"))),
        (("code",), (("WFC_PLUGIN_TOKEN", "synthetic"),)),
    ],
)
def test_invalid_runtime_plan_rejected(command, env):
    with pytest.raises(RuntimeContractError, match="invalid runtime"):
        RuntimePlan(command, env)


def test_runtime_plan_env_requires_manifest_approval(registry, fake_request):
    class EnvPlugin(FakePlugin):
        def plan(self, request):
            return RuntimePlan(("fake-exec",), (("WFC_PLUGIN_OPTION", "synthetic"),))

    other = RuntimeRegistry((EnvPlugin(),))
    with pytest.raises(
        RuntimeContractError, match="environment is not explicitly approved"
    ):
        other.plan(fake_request)


@pytest.mark.parametrize(
    "value",
    [
        "Bearer synthetic-canary",
        "https://fixture:synthetic-canary@proxy.invalid",
        "access_token=synthetic-canary",
        "ghp_synthetic123456789",
    ],
)
def test_approved_env_key_cannot_carry_credential_canary(value):
    with pytest.raises(RuntimeContractError, match="invalid runtime environment"):
        RuntimePlan(("fake-exec",), (("WFC_PLUGIN_OPTION", value),))


def test_runtime_env_requires_an_exact_nonsecret_literal(fake_request):
    class EnvPlugin(FakePlugin):
        manifest = replace(
            FakePlugin.manifest,
            approved_plan_env=frozenset({"WFC_PLUGIN_OPTION"}),
            approved_plan_values=frozenset({("WFC_PLUGIN_OPTION", "safe-fixture")}),
        )

        def plan(self, request):
            return RuntimePlan(("fake-exec",), (("WFC_PLUGIN_OPTION", self.value),))

    plugin = EnvPlugin()
    registry = RuntimeRegistry((plugin,))
    plugin.value = "opaque-canary"
    with pytest.raises(RuntimeContractError, match="value is not explicitly approved"):
        registry.plan(fake_request)
    plugin.value = "safe-fixture"
    assert registry.plan(fake_request).env == (("WFC_PLUGIN_OPTION", "safe-fixture"),)


def test_codex_plugin_dynamic_allowed_models(request_spec):
    plugin = CodexCLIPlugin("sha256:" + "2" * 64, allowed_models=("gpt-7-preview",))
    registry = RuntimeRegistry((plugin,))

    custom_request = replace(
        request_spec,
        spec=RuntimeSpec("codex", "openai", "gpt-7-preview", None),
    )
    registry.validate_selection(
        custom_request.spec,
        role=custom_request.role,
        phase=custom_request.phase,
        required_capabilities=custom_request.required_capabilities,
    )
    assert registry.plan(custom_request) == RuntimePlan(
        ("code",),
        (("WFC_PLUGIN_RUNTIME", "codex"), ("WFC_PLUGIN_MODEL", "gpt-7-preview")),
    )

    with pytest.raises(
        RuntimeAdmissionError, match="unsupported runtime provider, model or effort"
    ):
        registry.validate_selection(
            RuntimeSpec("codex", "openai", "gpt-6-luna", None),
            role="dev",
            phase="code",
            required_capabilities=frozenset({"workspace-write"}),
        )

    for bad_models in (
        (),
        ("   ",),
        ("gpt-7-preview", ""),
        ("gpt-7-preview", 123),
        "gpt-7-preview",
    ):
        with pytest.raises(RuntimeAdmissionError, match="allowed_models"):
            CodexCLIPlugin("sha256:" + "2" * 64, allowed_models=bad_models)
