from agent_workflow.application.runtime.dtos import RuntimeSpec


def test_runtime_spec_preserves_codex_dev_agent_id():
    spec = RuntimeSpec("codex", "openai", "gpt-6.1-sol", agent_id="codex-dev")

    assert spec.agent_id == "codex-dev"
