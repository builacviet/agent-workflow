from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
OBS_DIR = ROOT / "ops" / "observability"
COMPOSE_OBS = ROOT / "compose.observability.yaml"
GUIDE = ROOT / "docs" / "guides" / "observability.md"

EXPECTED_SERVICES = ("loki", "prometheus", "alloy", "grafana")


def _load_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"Expected YAML mapping in {path}"
    return data


def test_compose_observability_opt_in_and_security_boundaries() -> None:
    raw = COMPOSE_OBS.read_text(encoding="utf-8")
    assert "docker.sock" not in raw
    assert "privileged:" not in raw
    assert "network_mode:" not in raw

    data = _load_yaml(COMPOSE_OBS)
    assert data.get("name") == "agent-workflow"
    services = data.get("services")
    assert isinstance(services, dict)
    assert set(services) == set(EXPECTED_SERVICES)

    for name in EXPECTED_SERVICES:
        svc = services[name]
        assert svc.get("profiles") == ["observability"]
        assert svc.get("cap_drop") == ["ALL"]
        assert svc.get("security_opt") == ["no-new-privileges:true"]
        assert svc.get("mem_limit")
        assert svc.get("cpus")
        ports = svc.get("ports", [])
        assert ports, f"Service {name} should publish a localhost port"
        for port in ports:
            assert isinstance(port, str) and port.startswith("127.0.0.1:"), (
                f"Service {name} port must bind 127.0.0.1 only: {port!r}"
            )


def test_compose_observability_no_hardcoded_secrets_and_ro_mounts() -> None:
    data = _load_yaml(COMPOSE_OBS)
    services = data["services"]

    grafana_env = services["grafana"]["environment"]
    assert grafana_env["GF_SECURITY_ADMIN_USER"] == "${GF_SECURITY_ADMIN_USER:-admin}"
    assert (
        grafana_env["GF_SECURITY_ADMIN_PASSWORD"]
        == "${GF_SECURITY_ADMIN_PASSWORD:?Set GF_SECURITY_ADMIN_PASSWORD}"
    )
    assert grafana_env["GF_USERS_ALLOW_SIGN_UP"] == "false"

    alloy_volumes = services["alloy"]["volumes"]
    assert any("/var/log/agent-workflow:ro" in vol for vol in alloy_volumes), (
        "Alloy must mount scratch log directory read-only"
    )
    assert any("/var/lib/docker/containers:ro" in vol for vol in alloy_volumes), (
        "Alloy must mount Docker container logs read-only"
    )

    prom_cmd = services["prometheus"]["command"]
    assert any("--storage.tsdb.retention.time=7d" in arg for arg in prom_cmd)
    assert any("--storage.tsdb.retention.size=1GB" in arg for arg in prom_cmd)


def test_loki_and_prometheus_configs_parse_with_retention() -> None:
    loki = _load_yaml(OBS_DIR / "loki-config.yaml")
    assert loki["auth_enabled"] is False
    assert loki["limits_config"]["retention_period"] == "168h"
    assert loki["compactor"]["retention_enabled"] is True
    assert loki["compactor"]["delete_request_store"] == "filesystem"

    prom = _load_yaml(OBS_DIR / "prometheus.yml")
    jobs = {cfg["job_name"]: cfg for cfg in prom["scrape_configs"]}
    assert {"prometheus", "loki", "alloy", "webhook", "mcp", "admin-api"} <= set(jobs)
    assert jobs["webhook"]["metrics_path"] == "/healthz"
    assert jobs["webhook"]["static_configs"] == [{"targets": ["webhook:8081"]}]
    assert jobs["mcp"]["metrics_path"] == "/healthz"
    assert jobs["mcp"]["static_configs"] == [{"targets": ["mcp:8000"]}]
    assert jobs["admin-api"]["metrics_path"] == "/healthz"
    assert jobs["admin-api"]["static_configs"] == [{"targets": ["admin-api:8082"]}]


def test_alloy_config_collects_controller_jsonl_and_docker_logs() -> None:
    alloy_cfg = (OBS_DIR / "alloy" / "config.alloy").read_text(encoding="utf-8")
    assert "/var/log/agent-workflow/logs/controller.jsonl" in alloy_cfg
    assert "/var/lib/docker/containers/*/*-json.log" in alloy_cfg
    assert "stage.docker" in alloy_cfg
    assert "stage.json" in alloy_cfg
    for field in ("level", "service", "task_id", "phase"):
        assert field in alloy_cfg
    assert "http://loki:3100/loki/api/v1/push" in alloy_cfg
    assert "docker.sock" not in alloy_cfg


def test_grafana_provisioning_and_dashboard_valid() -> None:
    ds_cfg = _load_yaml(
        OBS_DIR / "grafana" / "provisioning" / "datasources" / "datasources.yaml"
    )
    datasources = {item["uid"]: item for item in ds_cfg["datasources"]}
    assert set(datasources) == {"loki", "prometheus"}
    assert datasources["loki"]["type"] == "loki"
    assert datasources["loki"]["url"] == "http://loki:3100"
    assert datasources["prometheus"]["type"] == "prometheus"
    assert datasources["prometheus"]["url"] == "http://prometheus:9090"

    dash_prov = _load_yaml(
        OBS_DIR / "grafana" / "provisioning" / "dashboards" / "dashboards.yaml"
    )
    providers = dash_prov["providers"]
    assert len(providers) == 1
    assert providers[0]["options"]["path"] == "/var/lib/grafana/dashboards"

    dashboard = json.loads(
        (OBS_DIR / "grafana" / "dashboards" / "agent-workflow-overview.json").read_text(
            encoding="utf-8"
        )
    )
    assert dashboard["uid"] == "agent-workflow-overview"
    var_names = {var["name"] for var in dashboard["templating"]["list"]}
    assert {"service", "level", "phase", "task_id"} <= var_names

    panels = dashboard["panels"]
    panel_titles = [panel["title"] for panel in panels]
    assert any("ERROR" in title and "BLOCKED" in title for title in panel_titles)
    assert any(panel["datasource"]["uid"] == "prometheus" for panel in panels), (
        "Dashboard must include Prometheus metrics panels"
    )
    assert any(panel["datasource"]["uid"] == "loki" for panel in panels), (
        "Dashboard must include Loki log panels"
    )
    health_panel = next(
        panel for panel in panels if panel["title"] == "Observability Targets Health"
    )
    health_expr = health_panel["targets"][0]["expr"]
    for svc in ("prometheus", "loki", "alloy", "webhook", "mcp", "admin-api"):
        assert svc in health_expr


def test_observability_guide_present_and_accurate() -> None:
    text = GUIDE.read_text(encoding="utf-8")
    assert "--profile observability" in text
    assert "127.0.0.1:3000" in text
    assert "controller.jsonl" in text
    assert "docker.sock" in text


def _run_compose_config(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(COMPOSE_OBS),
            "--profile",
            "observability",
            "config",
            "--quiet",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_compose_observability_docker_cli_config() -> None:
    if shutil.which("docker") is None:
        pytest.skip("Docker CLI unavailable")

    base_env = os.environ.copy()
    base_env.pop("GF_SECURITY_ADMIN_PASSWORD", None)

    unset_result = _run_compose_config(base_env)
    assert unset_result.returncode != 0

    empty_env = {**base_env, "GF_SECURITY_ADMIN_PASSWORD": ""}
    empty_result = _run_compose_config(empty_env)
    assert empty_result.returncode != 0

    valid_env = {**base_env, "GF_SECURITY_ADMIN_PASSWORD": "local-test-password"}
    valid_result = _run_compose_config(valid_env)
    assert valid_result.returncode == 0, valid_result.stderr
