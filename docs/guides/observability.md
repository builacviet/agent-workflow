# Local Observability Stack (`observability` profile)

Opt-in local observability stack using **Grafana + Loki + Grafana Alloy + Prometheus** (`compose.observability.yaml`) to centralize redacted JSONL logs from the Host Controller (`<scratch>/logs/controller.jsonl`) and Docker Compose containers (`mcp`, `webhook`, `postgres`, `router`).

This stack is **opt-in** and never runs on plain `docker compose up`.

## Components & Localhost Bindings

All ports bind strictly to `127.0.0.1` (no external exposure):

| Service | Default URL | Purpose | Resource Limit |
| --- | --- | --- | --- |
| `grafana` | `http://127.0.0.1:3000` | Dashboards & LogQL/PromQL exploration | `256m` RAM, `0.5` CPU |
| `loki` | `http://127.0.0.1:3100` | Log aggregation (7d / `168h` retention) | `512m` RAM, `0.5` CPU |
| `prometheus` | `http://127.0.0.1:9090` | Metrics store (`7d` / `1GB` retention) | `512m` RAM, `0.5` CPU |
| `alloy` | `http://127.0.0.1:12345` | Log collector (file tail, no `docker.sock`) | `256m` RAM, `0.5` CPU |

## Prerequisites

Export non-hardcoded local settings before starting:

```bash
export WFC_SCRATCH_DIR=/path/to/scratch
export GF_SECURITY_ADMIN_PASSWORD='<your-local-admin-password>'
```

Optional overrides:
- `WFC_DOCKER_CONTAINERS_DIR` (defaults to `/var/lib/docker/containers`)
- `GRAFANA_PORT` (`3000`), `LOKI_PORT` (`3100`), `PROMETHEUS_PORT` (`9090`), `ALLOY_PORT` (`12345`)

## Start & Stop

Start alongside the main stack:

```bash
docker compose -f compose.yaml -f compose.observability.yaml --profile observability up -d
```

Or start standalone (for example, to inspect existing `controller.jsonl` logs):

```bash
docker compose -f compose.observability.yaml --profile observability up -d
```

Stop the observability stack (preserving volumes):

```bash
docker compose -f compose.observability.yaml --profile observability down
```

## Dashboard & Queries

Grafana automatically provisions:
- Datasources: **Loki** (`uid: loki`, default) and **Prometheus** (`uid: prometheus`).
- Dashboard: **Agent Workflow Observability** (`ops/observability/grafana/dashboards/agent-workflow-overview.json`), with filters for `service`, `level`, `phase`, and `task_id`, plus a dedicated `ERROR / CRITICAL & BLOCKED Events` panel and target health/memory metrics.

Example LogQL queries in Grafana Explore:
- Filter by task: `{job=~"agent-workflow.*"} | json | task_id="SH-06-3"`
- Filter by phase & level: `{job=~"agent-workflow.*", phase="dev.code", level="ERROR"}`
- Find blocked events: `{job=~"agent-workflow.*"} | json |~ "BLOCKED"`

The provisioned dashboard (`ops/observability/grafana/dashboards/agent-workflow-overview.json`) includes target health (`up`), collector/store resident memory (`process_resident_memory_bytes`), log volume grouped by `level`, and log panels for errors/critical or blocked events and filtered Agent Workflow logs. The error panel parses JSON and filters `task_id` and `phase`; the general logs panel also filters `service` and `level`. Its template variables are `service`, `level`, `phase`, and `task_id`. Matching Explore examples:

```logql
{job=~"agent-workflow.*", service=~"$service", level=~"ERROR|CRITICAL"} | json | task_id=~"$task_id" | phase=~"$phase"
{job=~"agent-workflow.*", service=~"$service"} | json | task_id=~"$task_id" | phase=~"$phase" |~ "BLOCKED"
{job=~"agent-workflow.*", service=~"$service", level=~"$level", phase=~"$phase"} | json | task_id=~"$task_id"
sum by (level) (count_over_time({job=~"agent-workflow.*"} [$__interval]))
```

## Security & Retention Notes

- **No `docker.sock` mount:** Alloy reads `<scratch>/logs/controller.jsonl` and Docker container JSON log files via read-only bind mounts only.
- **No hardcoded secrets:** `GF_SECURITY_ADMIN_PASSWORD` is required (non-empty) via environment variable; Compose fails closed if unset or empty.
- **Least privilege:** All containers drop all Linux capabilities (`cap_drop: ALL`) and set `no-new-privileges:true`.
- **Bounded local storage:** Loki retains logs for `168h` (7 days); Prometheus retains metrics for `7d` or `1GB`.
