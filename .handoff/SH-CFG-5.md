# SH-CFG-5 Handoff

## Changes

- Added `pg02r_drop_role_routing` after `pg02q_runtime_models_catalog`; upgrade drops `role_routing`, downgrade recreates its columns, checks, and agent foreign key.
- Removed the role-routing ORM model, Domain value/validator, Application DTOs/use case/ports, persistence adapters, Composition wiring, and Web API GET/PUT routes and schemas. Dynamic snapshots now expose agents, routing matrix, and runtime models.
- Phase assignment selection now ranks quota separation, routing priority, task-key rotation, and alphabetical agent ID. YAML roles remain available through the existing YAML configuration path.
- Removed the Role Routing editor and API client/types from Agents & Routing. Kept Agent Registry, Runtime Models, and Routing Matrix.
- Updated affected unit/integration expectations and set `EXPECTED_REVISION` to `pg02r_drop_role_routing`.
- Left `controller_settings.py` and `yaml_loader.py` unchanged.

## Verification

- `python3 -m compileall -q src/agent_workflow tests/unit tests/integration/postgres alembic/versions/pg02r_drop_role_routing.py` — PASS.
- `ruff check ...` and `ruff format --check ...` on changed Python files — NOT VERIFIED; `ruff` is not installed in this container.
- All authorized unit test entries and the directly affected PostgreSQL integration files — NOT VERIFIED; pytest invocations fail immediately because `pytest` is not installed (`python3 -m pip` is also unavailable).
- `npm run build` — NOT VERIFIED; `tsc` is not installed and `frontend/node_modules` is absent.
- No PostgreSQL migration execution was possible in this container.

## Post-merge

Run `alembic upgrade head`, then `deploy-local.ps1 -Pull`.
