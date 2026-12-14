"""Smoke test for PILOT-001 verifying AgyCLIPlugin metadata."""

from __future__ import annotations

from agent_workflow.infrastructure.runtime.agy_plugin import AgyCLIPlugin


def test_agy_cli_plugin_metadata() -> None:
    """Verify AgyCLIPlugin exposes the expected runtime and default provider."""
    assert AgyCLIPlugin.manifest.runtime == "agy"
    assert AgyCLIPlugin.default_provider == "google"
