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


_DEFAULT_ROLE_INSTRUCTIONS = "docs/conventions/engineering-standards.md"
_DEFAULT_PHASE_INSTRUCTIONS = "docs/tasks/TASK-001.md"

_V1_FIELDS = {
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
_V2_FIELDS = _V1_FIELDS | {"scratch", "trusted_git_image", "agent"}


def _normalize_v2(data: dict[str, object]) -> dict[str, object]:
    """Expand simplified version 2 YAML into canonical version 1 structure."""
    if set(data) - _V2_FIELDS:
        raise ValueError
    if "scratch" in data and "system" in data:
        raise ValueError
    if "scratch" in data:
        system: object = {
            "repository": "builacviet/agent-workflow",
            "scratch": data["scratch"],
        }
    elif "system" in data:
        if not isinstance(data["system"], dict):
            raise ValueError
        system = {
            "repository": "builacviet/agent-workflow",
            **data["system"],
        }
    else:
        raise ValueError

    database: object = data.get("database", {"env": "PG_RUNTIME_DSN"})
    if not isinstance(database, dict):
        raise ValueError

    ci_raw = data.get("ci", {})
    if not isinstance(ci_raw, dict):
        raise ValueError
    ci = {"controller_identity": "controller", "gate_required": True, **ci_raw}

    normalized: dict[str, object] = {
        "version": 1,
        "system": system,
        "database": database,
        "ci": ci,
    }
    if "sandbox_state_dir" in data:
        normalized["sandbox_state_dir"] = data["sandbox_state_dir"]

    if "trusted_git_image" in data and "trusted_git" in data:
        raise ValueError
    if "trusted_git_image" in data:
        normalized["trusted_git"] = {"image": data["trusted_git_image"]}
    elif "trusted_git" in data:
        normalized["trusted_git"] = data["trusted_git"]

    credentials: list[object] = []
    if "credentials" in data:
        if not isinstance(data["credentials"], list):
            raise ValueError
        credentials.extend(data["credentials"])

    if "identities" in data:
        raw_identities = data["identities"]
        if isinstance(raw_identities, dict):
            identities: list[object] = []
            for identity_id, entry in raw_identities.items():
                if not isinstance(entry, dict):
                    raise ValueError
                item = dict(entry)
                item.setdefault("id", identity_id)
                item.setdefault(
                    "access", "read-only" if identity_id == "controller" else "worker"
                )
                if "key_env" in item:
                    if "credential" in item:
                        raise ValueError
                    cred_id = f"{identity_id}-key"
                    credentials.append(
                        {
                            "id": cred_id,
                            "kind": "github-app",
                            "env": item.pop("key_env"),
                        }
                    )
                    item["credential"] = cred_id
                identities.append(item)
            normalized["identities"] = identities
        elif isinstance(raw_identities, list):
            normalized["identities"] = list(raw_identities)
        else:
            raise ValueError

    if "agent" in data and "agents" in data:
        raise ValueError
    agents_list: list[object] | None = None
    if "agent" in data:
        if not isinstance(data["agent"], dict):
            raise ValueError
        agent_item = dict(data["agent"])
        agent_item.setdefault("id", "coder")
        agent_item.setdefault("identity_ref", "worker")
        agent_item.setdefault("runtime", "codex")
        agent_item.setdefault("provider", "openai")
        has_vol = "auth_volume" in agent_item
        has_env = "auth_env" in agent_item
        if has_vol and has_env:
            raise ValueError
        if has_vol or has_env:
            if "credential" in agent_item:
                raise ValueError
            cred: dict[str, object] = {
                "id": "agent-auth",
                "kind": "agent-auth",
                "purpose": f"{agent_item['runtime']}-auth",
            }
            if has_vol:
                cred["volume"] = agent_item.pop("auth_volume")
            else:
                cred["env"] = agent_item.pop("auth_env")
            credentials.append(cred)
            agent_item["credential"] = "agent-auth"
        agents_list = [agent_item]
        normalized["agents"] = agents_list
    elif "agents" in data:
        if not isinstance(data["agents"], list):
            raise ValueError
        agents_list = list(data["agents"])
        normalized["agents"] = agents_list

    if credentials:
        normalized["credentials"] = credentials

    if "roles" in data:
        if not isinstance(data["roles"], list):
            raise ValueError
        roles_list: list[object] = []
        for entry in data["roles"]:
            if not isinstance(entry, dict):
                raise ValueError
            role_item = dict(entry)
            role_item.setdefault("id", "dev")
            role_item.setdefault("phase", "code")
            if "agent" not in role_item and "default_agent" not in role_item:
                role_item["agent"] = "coder"
            role_item.setdefault("role_instructions", _DEFAULT_ROLE_INSTRUCTIONS)
            role_item.setdefault("phase_instructions", _DEFAULT_PHASE_INSTRUCTIONS)
            roles_list.append(role_item)
        normalized["roles"] = roles_list
    elif agents_list is not None or "dispatch" in data:
        default_agent_id = (
            agents_list[0].get("id", "coder")
            if agents_list and isinstance(agents_list[0], dict)
            else "coder"
        )
        normalized["roles"] = [
            {
                "id": "dev",
                "phase": "code",
                "agent": default_agent_id,
                "role_instructions": _DEFAULT_ROLE_INSTRUCTIONS,
                "phase_instructions": _DEFAULT_PHASE_INSTRUCTIONS,
            }
        ]

    if "dispatch" in data:
        if not isinstance(data["dispatch"], dict):
            raise ValueError
        normalized["dispatch"] = {
            "controller_identity": "controller",
            "gate_required": True,
            "worker_identity": "worker",
            "role": "dev",
            "phase": "code",
            "timeout_seconds": 1800,
            **data["dispatch"],
        }

    return normalized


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
        if not isinstance(data, dict) or "version" not in data:
            raise ValueError
        version = data["version"]
        if type(version) is not int or version not in {1, 2}:
            raise ValueError
        if version == 2:
            data = _normalize_v2(data)
        else:
            if set(data) - _V1_FIELDS:
                raise ValueError
            if not {"version", "system", "database"} <= data.keys():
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
