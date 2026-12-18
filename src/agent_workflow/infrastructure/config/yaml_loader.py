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


_V1_FIELDS = frozenset(
    {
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
)
_V2_FIELDS = _V1_FIELDS | {"agent"}
_DEFAULT_ROLE_INSTRUCTIONS = "docs/roles/worker-dev.md"
_DEFAULT_PHASE_INSTRUCTIONS = "docs/conventions/engineering-standards.md"
_DEFAULT_INSTRUCTIONS_BY_ROLE: dict[str, tuple[str, str]] = {
    "dev": ("docs/roles/worker-dev.md", "docs/conventions/engineering-standards.md"),
    "tl-reviewer": ("docs/roles/worker-reviewer.md", "docs/review-policy.md"),
}


def _named_items(raw: object) -> list[dict[str, object]]:
    """Normalize a list of dicts or an id-keyed mapping into a list of dicts."""
    if isinstance(raw, list):
        if not all(isinstance(item, dict) for item in raw):
            raise ValueError
        return [dict(item) for item in raw]
    if isinstance(raw, dict):
        items: list[dict[str, object]] = []
        for key, value in raw.items():
            if not isinstance(key, str) or not isinstance(value, dict):
                raise ValueError
            if "id" in value and value["id"] != key:
                raise ValueError
            items.append({**value, "id": key})
        return items
    raise ValueError


def _normalize_v2(data: dict[str, object]) -> dict[str, object]:
    """Expand concise version: 2 YAML into canonical version: 1 structure."""
    if set(data) - _V2_FIELDS:
        raise ValueError
    if "agent" in data and "agents" in data:
        raise ValueError
    out = dict(data)
    out["version"] = 1

    if "system" in out:
        if not isinstance(out["system"], dict):
            raise ValueError
        system = dict(out["system"])
        system.setdefault("repository", "builacviet/agent-workflow")
        out["system"] = system
    if "database" not in out:
        out["database"] = {"env": "PG_RUNTIME_DSN"}
    elif out["database"] is None:
        raise ValueError

    raw_creds = out.get("credentials", [])
    if not isinstance(raw_creds, list) or not all(
        isinstance(item, dict) for item in raw_creds
    ):
        raise ValueError
    credentials = [dict(item) for item in raw_creds]

    identities = _named_items(out["identities"]) if "identities" in out else []
    for identity in identities:
        ident_id = identity.get("id")
        if ident_id == "controller":
            identity.setdefault("access", "read-only")
        elif ident_id == "worker":
            identity.setdefault("access", "worker")
        elif ident_id == "techlead":
            identity.setdefault("access", "review")
        if "key_env" in identity:
            if "credential" in identity or not isinstance(ident_id, str):
                raise ValueError
            cred_id = f"{ident_id}-key"
            identity["credential"] = cred_id
            credentials.append(
                {
                    "id": cred_id,
                    "kind": "github-app",
                    "env": identity.pop("key_env"),
                }
            )
    if identities:
        out["identities"] = identities

    if "agent" in out:
        raw_agent = out.pop("agent")
        if not isinstance(raw_agent, dict):
            raise ValueError
        agents = [dict(raw_agent)]
    elif "agents" in out:
        agents = _named_items(out["agents"])
    else:
        agents = []

    for agent in agents:
        agent.setdefault("id", "coder")
        agent.setdefault("identity_ref", "worker")
        agent.setdefault("runtime", "codex")
        agent.setdefault("provider", "openai")
        has_vol = "auth_volume" in agent
        has_env = "auth_env" in agent
        if has_vol and has_env:
            raise ValueError
        if has_vol or has_env:
            if "credential" in agent:
                raise ValueError
            agent_id = agent["id"]
            runtime = agent["runtime"]
            if not isinstance(agent_id, str) or not isinstance(runtime, str):
                raise ValueError
            cred_id = f"{agent_id}-auth" if len(agents) > 1 else "agent-auth"
            agent["credential"] = cred_id
            cred: dict[str, object] = {
                "id": cred_id,
                "kind": "agent-auth",
                "purpose": f"{runtime}-auth",
            }
            if has_vol:
                cred["volume"] = agent.pop("auth_volume")
            else:
                cred["env"] = agent.pop("auth_env")
            credentials.append(cred)
    if agents:
        out["agents"] = agents
    if credentials:
        out["credentials"] = credentials

    first_agent = (
        agents[0]["id"] if agents and isinstance(agents[0].get("id"), str) else "coder"
    )
    if "roles" in out:
        if not isinstance(out["roles"], list) or not all(
            isinstance(item, dict) for item in out["roles"]
        ):
            raise ValueError
        roles = [dict(item) for item in out["roles"]]
        for role in roles:
            role.setdefault("id", "dev")
            role.setdefault("phase", "code")
            if "agent" not in role and "default_agent" not in role:
                role["agent"] = first_agent
            role_id = role.get("id")
            default_role_instr, default_phase_instr = _DEFAULT_INSTRUCTIONS_BY_ROLE.get(
                role_id if isinstance(role_id, str) else "dev",
                (_DEFAULT_ROLE_INSTRUCTIONS, _DEFAULT_PHASE_INSTRUCTIONS),
            )
            role.setdefault("role_instructions", default_role_instr)
            role.setdefault("phase_instructions", default_phase_instr)
        out["roles"] = roles
    elif "dispatch" in out or agents:
        out["roles"] = [
            {
                "id": "dev",
                "phase": "code",
                "agent": first_agent,
                "role_instructions": _DEFAULT_ROLE_INSTRUCTIONS,
                "phase_instructions": _DEFAULT_PHASE_INSTRUCTIONS,
            }
        ]

    if "ci" not in out and any(item.get("id") == "controller" for item in identities):
        out["ci"] = {"controller_identity": "controller", "gate_required": True}
    elif "ci" in out:
        if not isinstance(out["ci"], dict):
            raise ValueError
        ci = dict(out["ci"])
        ci.setdefault("controller_identity", "controller")
        ci.setdefault("gate_required", True)
        out["ci"] = ci

    if "dispatch" in out:
        if not isinstance(out["dispatch"], dict):
            raise ValueError
        dispatch = dict(out["dispatch"])
        dispatch.setdefault("controller_identity", "controller")
        dispatch.setdefault("worker_identity", "worker")
        dispatch.setdefault("gate_required", True)
        dispatch.setdefault("role", "dev")
        dispatch.setdefault("phase", "code")
        dispatch.setdefault("timeout_seconds", 1800)
        out["dispatch"] = dispatch

    return out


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
        if not isinstance(data, dict):
            raise ValueError
        version = data.get("version")
        if type(version) is not int or version not in {1, 2}:
            raise ValueError
        if version == 2:
            data = _normalize_v2(data)
        elif set(data) - _V1_FIELDS:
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
