"""Layer: Infrastructure
Responsibility: Parse one safe nonsecret YAML document for canonical AppConfig settings.
Dependencies: PyYAML and canonical nonsecret value validation; no service access.
"""

from pathlib import Path

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from agent_workflow.application.runtime.dtos import nonsecret_env_value
from agent_workflow.infrastructure.config.controller_settings import absolute_path


class ConfigurationError(ValueError):
    """Redacted configuration failure, safe for operator-facing output."""


def _check_node(node: Node, seen: set[int], depth: int = 0) -> None:
    if id(node) in seen or depth > 50 or len(seen) >= 10_000:
        raise ValueError("aliased or oversized YAML structure")
    seen.add(id(node))
    if isinstance(node, ScalarNode):
        if node.tag not in {
            "tag:yaml.org,2002:str",
            "tag:yaml.org,2002:int",
            "tag:yaml.org,2002:bool",
            "tag:yaml.org,2002:null",
        }:
            raise ValueError("unsupported YAML scalar tag")
        if node.tag == "tag:yaml.org,2002:null" and node.value not in {
            "",
            "~",
            "null",
            "Null",
            "NULL",
        }:
            raise ValueError("invalid YAML null")
        if not nonsecret_env_value(node.value):
            raise ValueError("inline credentials are forbidden")
    elif isinstance(node, MappingNode):
        if node.tag != "tag:yaml.org,2002:map":
            raise ValueError("unsupported YAML mapping tag")
        keys: set[str] = set()
        for key, value in node.value:
            if (
                not isinstance(key, ScalarNode)
                or key.tag != "tag:yaml.org,2002:str"
                or key.value in keys
            ):
                raise ValueError("duplicate or invalid YAML key")
            keys.add(key.value)
            _check_node(key, seen, depth + 1)
            _check_node(value, seen, depth + 1)
    elif isinstance(node, SequenceNode):
        if node.tag != "tag:yaml.org,2002:seq":
            raise ValueError("unsupported YAML sequence tag")
        for child in node.value:
            _check_node(child, seen, depth + 1)


def load_yaml(text: str) -> dict[str, object]:
    """Validate a nonsecret document; never load .env or resolve secret values."""
    try:
        if not isinstance(text, str) or len(text) > 1_000_000:
            raise ValueError
        loader = yaml.SafeLoader(text)
        try:
            node = loader.get_single_node()
            if node is None:
                raise ValueError
            _check_node(node, set())
            try:
                data = loader.construct_document(node)
            except (IndexError, KeyError, OverflowError):
                # Malformed built-in scalar syntax can raise these exceptions.
                raise ValueError("invalid YAML scalar") from None
        finally:
            loader.dispose()
        fields = {
            "sandbox_state_dir",
            "version",
            "system",
            "database",
            "trusted_git",
            "ci",
            "identities",
            "credentials",
            "agents",
            "roles",
            "dispatch",
        }
        if not isinstance(data, dict) or set(data) - fields:
            raise ValueError
        if not {"version", "system", "database"} <= data.keys():
            raise ValueError
        if type(data["version"]) is not int or data["version"] != 1:
            raise ValueError
        if data["system"] is None or data["database"] is None:
            raise ValueError
        for key in ("identities", "credentials", "agents", "roles"):
            if key in data:
                if not isinstance(data[key], list):
                    raise ValueError
                data[key] = tuple(data[key])
        if "sandbox_state_dir" in data:
            raw = data["sandbox_state_dir"]
            if not isinstance(raw, str):
                raise ValueError
            data["sandbox_state_dir"] = Path(absolute_path(raw))
        return data
    except (ValueError, TypeError, RecursionError, yaml.YAMLError):
        # Raise outside the handler so neither parser snippets nor invalid inputs
        # survive in an exception context/traceback available to CLI logging.
        pass
    raise ConfigurationError("invalid Controller YAML configuration")
