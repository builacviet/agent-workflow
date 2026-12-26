"""Executable architecture-policy gate: AST imports, exact legacy debt and runner cycles."""

import ast
import re
import tomllib
from collections import Counter
from importlib.util import resolve_name
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src"
POLICY = tomllib.loads(
    (ROOT / "architecture" / "policy.toml").read_text(encoding="utf-8")
)


def source_files():
    return sorted(SOURCE.rglob("*.py"))


def area_for(path: Path) -> str | None:
    parts = path.relative_to(SOURCE).parts
    if (
        len(parts) > 2
        and parts[0] == "agent_workflow"
        and parts[1] == "workers"
        and parts[2] == "trusted_git"
    ):
        return "trusted_git"
    if len(parts) > 2 and parts[0] == "agent_workflow":
        return parts[1] if parts[1] in POLICY["forbidden_imports"] else None
    return None


def imports(path: Path, known_modules: set[str] | None = None) -> set[str]:
    """AST catches imports even inside functions and conditional blocks."""
    source = path.read_text(encoding="utf-8")
    module_path = path.relative_to(SOURCE).with_suffix("").parts
    package = ".".join(module_path if path.name == "__init__.py" else module_path[:-1])
    return imports_from_source(source, package, known_modules)


def imports_from_source(
    source: str, package: str, known_modules: set[str] | None = None
) -> set[str]:
    tree = ast.parse(source)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                import importlib.util

                resolved = importlib.util.resolve_name(
                    "." * node.level + (node.module or ""), package
                )
            else:
                resolved = node.module or ""
            if resolved:
                found.add(resolved)
            for alias in node.names:
                if alias.name == "*":
                    continue
                imported = f"{resolved}.{alias.name}" if resolved else alias.name
                protected_alias = any(
                    prefix == imported or prefix.startswith(imported + ".")
                    for forbidden_imports in POLICY["forbidden_imports"].values()
                    for prefix in forbidden_imports
                )
                if protected_alias:
                    # `from package import child` can name a parent of a
                    # forbidden nested package. Record that protected alias
                    # too because AST cannot expose later attribute use.
                    found.update(
                        prefix
                        for forbidden_imports in POLICY["forbidden_imports"].values()
                        for prefix in forbidden_imports
                        if prefix == imported or prefix.startswith(imported + ".")
                    )
                if node.module == "agent_workflow.runners" or (
                    known_modules is not None and imported in known_modules
                ):
                    found.add(imported)
    return found


def forbidden(area: str, module: str) -> bool:
    return any(
        module == prefix or module.startswith(prefix + ".")
        for prefix in POLICY["forbidden_imports"][area]
    )


def test_no_new_cross_layer_imports_and_no_stale_exceptions():
    actual = {
        (path.relative_to(ROOT).as_posix(), module)
        for path in source_files()
        if (area := area_for(path)) is not None
        for module in imports(path)
        if forbidden(area, module)
    }
    declared = [(item["path"], item["module"]) for item in POLICY["legacy_imports"]]
    assert len(declared) == len(set(declared)), "duplicate architecture exemptions"
    assert all(item["reason"].strip() for item in POLICY["legacy_imports"])
    assert actual == set(declared), (
        "Architecture drift. Remove stale exemptions when fixing legacy imports; "
        "new forbidden imports require an architecture decision and MUST NOT be "
        "silently grandfathered. "
        f"Unexpected: {sorted(actual - set(declared))}; "
        f"stale: {sorted(set(declared) - actual)}"
    )


@pytest.mark.parametrize("area", ["domain", "application"])
def test_pure_core_must_not_import_io_or_sql(area):
    external = (
        "sqlite3",
        "psycopg",
        "psycopg2",
        "subprocess",
        "socket",
        "requests",
        "httpx",
        "urllib.request",
        "docker",
        "mcp",
    )
    for path in source_files():
        if area_for(path) != area:
            continue
        for module in imports(path):
            assert not any(
                module == name or module.startswith(name + ".") for name in external
            ), f"{path.relative_to(ROOT)} imports infrastructure dependency {module}"


def test_trusted_worker_never_imports_workflow_db_drivers():
    for path in source_files():
        if area_for(path) != "trusted_git":
            continue
        for module in imports(path):
            assert not any(
                module == name or module.startswith(name + ".")
                for name in ("sqlite3", "psycopg", "psycopg2", "sqlalchemy")
            ), f"Worker must not access workflow DB: {path.relative_to(ROOT)}: {module}"


def runtime_modules() -> dict[str, Path]:
    modules = {}
    for root in (
        SOURCE / "agent_workflow" / "runners",
        SOURCE / "agent_workflow" / "infrastructure" / "runtime",
    ):
        for path in root.rglob("*.py"):
            parts = path.relative_to(SOURCE).with_suffix("").parts
            name = ".".join(parts[:-1] if path.name == "__init__.py" else parts)
            modules[name] = path
    return modules


def runtime_dependency_cycles(edges: dict[str, set[str]]) -> set[tuple[str, ...]]:
    cycles = set()

    def visit(start, current, route):
        for target in edges[current]:
            if target == start and len(route) > 1:
                variants = [
                    tuple(route[index:] + route[:index]) for index in range(len(route))
                ]
                cycles.add(min(variants))
            elif target not in route and len(route) < len(edges):
                visit(start, target, route + [target])

    for start in sorted(edges):
        visit(start, start, [start])
    return cycles


def test_runtime_dependency_cycles_have_exact_legacy_inventory():
    modules = runtime_modules()
    known = set(modules)
    edges = {
        name: (imports(path, known) & known) - {name} for name, path in modules.items()
    }
    cycles = runtime_dependency_cycles(edges)
    expected = {tuple(cycle) for cycle in POLICY["cycles"]["legacy"]}
    assert cycles == expected, (
        f"Runtime import-cycle drift. New: {cycles - expected}; "
        f"obsolete allowed cycles: {expected - cycles}"
    )


def test_runtime_graph_resolves_absolute_and_relative_child_imports():
    known = {
        "agent_workflow.runners.coder_runtime",
        "agent_workflow.infrastructure.runtime.sandbox",
        "agent_workflow.infrastructure.runtime.workspace",
    }
    found = imports_from_source(
        "from agent_workflow.runners import coder_runtime as runner\n"
        "from . import sandbox\n"
        "from agent_workflow.infrastructure.runtime import workspace\n",
        "agent_workflow.infrastructure.runtime",
        known,
    )
    assert found & known == known


def test_runtime_graph_detects_cross_layer_and_infrastructure_cycles():
    runner = "agent_workflow.runners.coder_runtime"
    sandbox = "agent_workflow.infrastructure.runtime.sandbox"
    workspace = "agent_workflow.infrastructure.runtime.workspace"
    sources = {
        runner: "from agent_workflow.infrastructure.runtime import sandbox",
        sandbox: "from agent_workflow.runners import coder_runtime\n"
        "from . import workspace",
        workspace: "from . import sandbox",
    }
    known = set(sources)
    edges = {
        name: imports_from_source(source, name.rpartition(".")[0], known) & known
        for name, source in sources.items()
    }
    assert runtime_dependency_cycles(edges) == {
        (sandbox, runner),
        (sandbox, workspace),
    }


def test_runtime_infrastructure_does_not_import_legacy_runners():
    known = set(runtime_modules())
    for name, path in runtime_modules().items():
        if not name.startswith("agent_workflow.infrastructure.runtime"):
            continue
        assert not any(
            module == "agent_workflow.runners"
            or module.startswith("agent_workflow.runners.")
            for module in imports(path, known)
        ), f"{name} imports legacy runners"


def test_import_policy_rejects_future_violations():
    assert forbidden("domain", "agent_workflow.storage.postgres")
    assert forbidden("application", "agent_workflow.runners.coder_runtime")
    assert forbidden("application", "agent_workflow.infrastructure.runtime.sandbox")
    assert forbidden("domain", "agent_workflow.workers.trusted_git.main")
    assert forbidden(
        "application", "agent_workflow.workers.trusted_git.infrastructure.app_auth"
    )
    assert forbidden("trusted_git", "agent_workflow.storage.repository")
    assert forbidden("composition", "agent_workflow.interfaces.webhook.server")
    assert any(
        forbidden("composition", module)
        for module in imports_from_source(
            "from agent_workflow import interfaces as presentation",
            "agent_workflow.composition",
        )
    )
    assert not forbidden("interfaces", "agent_workflow.composition.task_deps")
    assert forbidden("interfaces", "agent_workflow.infrastructure.database")
    assert forbidden("interfaces", "agent_workflow.bootstrap.mcp_runtime")
    assert forbidden("application", "agent_workflow.composition.task_deps")
    assert forbidden("domain", "agent_workflow.composition.task_deps")
    assert not forbidden("application", "agent_workflow.domain.contracts")
    assert not forbidden("infrastructure", "agent_workflow.application.ports.execution")


def test_webhook_core_and_adapter_preserve_layer_boundaries():
    core_paths = [
        SOURCE / "agent_workflow" / "application" / "webhook" / "ports.py",
        SOURCE / "agent_workflow" / "application" / "webhook" / "receive_webhook.py",
        SOURCE / "agent_workflow" / "domain" / "webhook" / "inbox.py",
    ]
    for path in core_paths:
        area = "application" if "application" in path.parts else "domain"
        for module in imports(path):
            assert not forbidden(area, module), (
                f"{path.relative_to(ROOT)} imports {module}"
            )
            assert not module.startswith(("sqlalchemy", "psycopg"))

    receiver = imports(
        SOURCE / "agent_workflow" / "interfaces" / "webhook" / "github_receiver.py"
    )
    assert not any(
        module.startswith(
            (
                "agent_workflow.storage",
                "agent_workflow.integrations",
                "sqlalchemy",
                "psycopg",
            )
        )
        for module in receiver
    )

    # Webhook infrastructure adapter owns its transaction over a supplied
    # factory-scoped Session provider, never a Composition UoW.
    repo_path = (
        SOURCE
        / "agent_workflow"
        / "infrastructure"
        / "database"
        / "repositories"
        / "webhook_inbox_repository.py"
    )
    repo_tree = ast.parse(repo_path.read_text(encoding="utf-8"))
    assert not any(
        isinstance(node, ast.Name) and node.id == "PostgresFactory"
        for node in ast.walk(repo_tree)
    )
    repository = next(
        node
        for node in repo_tree.body
        if isinstance(node, ast.ClassDef)
        and node.name == "SqlAlchemyWebhookInboxRepository"
    )
    record = next(
        node
        for node in repository.body
        if isinstance(node, ast.FunctionDef) and node.name == "record"
    )
    # Only the transaction bound by Session.begin() may roll back a no-insert
    # outcome. Session.commit()/rollback() and every explicit commit stay banned.
    transaction_scope = next(
        node
        for node in ast.walk(record)
        if isinstance(node, ast.With)
        and any(
            ast.unparse(item.context_expr) == "session.begin()"
            and item.optional_vars is not None
            and ast.unparse(item.optional_vars) == "transaction"
            for item in node.items
        )
    )
    no_insert = next(
        node
        for node in transaction_scope.body
        if isinstance(node, ast.If)
        and ast.unparse(node.test) == "result is not InboxResult.INSERTED"
    )
    allowed_rollback = next(
        node.value
        for node in no_insert.body
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and ast.unparse(node.value) == "transaction.rollback()"
    )
    assert [
        node
        for node in ast.walk(repo_tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"commit", "rollback"}
    ] == [allowed_rollback]
    init = next(
        node
        for node in repository.body
        if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    assert len(init.args.args) == 2
    assert init.args.args[1].arg == "session_scope"
    assert isinstance(init.args.args[1].annotation, ast.Name)
    assert init.args.args[1].annotation.id == "SessionScope"
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "begin"
        for node in ast.walk(repository)
    )
    assert "sqlalchemy.orm" in imports(repo_path)


def test_ci_reader_repository_keep_session_and_transaction_boundaries():
    base = SOURCE / "agent_workflow" / "infrastructure" / "database" / "repositories"
    reader_path = base / "ci_state_reader.py"
    repository_path = base / "ci_state_repository.py"
    reader_tree = ast.parse(reader_path.read_text(encoding="utf-8"))
    repository_tree = ast.parse(repository_path.read_text(encoding="utf-8"))

    for path, tree in (
        (reader_path, reader_tree),
        (repository_path, repository_tree),
    ):
        assert "PostgresFactory" not in {
            node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
        }, f"{path.relative_to(ROOT)} must receive a Session provider"
        assert not any(
            isinstance(node, ast.Attribute) and node.attr == "repository_session"
            for node in ast.walk(tree)
        ), f"{path.relative_to(ROOT)} must open a fresh scoped Session"

    assert not any(
        isinstance(node, ast.Attribute) and node.attr == "commit"
        for node in ast.walk(reader_tree)
    ), f"{reader_path.relative_to(ROOT)} must not commit"
    assert not any(
        isinstance(node, ast.Attribute) and node.attr == "commit"
        for node in ast.walk(repository_tree)
    ), f"{repository_path.relative_to(ROOT)} must use Session.begin()"
    assert {
        node.name for node in ast.walk(reader_tree) if isinstance(node, ast.FunctionDef)
    } >= {"tracked", "previous_failure", "approved", "pending_events"}
    assert {
        node.name
        for node in ast.walk(repository_tree)
        if isinstance(node, ast.FunctionDef)
    } >= {"track", "record", "mark_processed"}


def test_webhook_dependency_assembly_is_separate_from_http_bootstrap():
    composition = SOURCE / "agent_workflow" / "composition"
    server_path = SOURCE / "agent_workflow" / "interfaces" / "webhook" / "server.py"
    assert not (composition / "webhook_entrypoint.py").exists()
    assert not any(forbidden("interfaces", module) for module in imports(server_path))
    entrypoint = ast.parse(server_path.read_text(encoding="utf-8"))
    entrypoint_names = {
        node.name for node in entrypoint.body if isinstance(node, ast.ClassDef)
    }
    assert "_ScopedWebhookInbox" not in entrypoint_names
    assert "compose_webhook" in {
        alias.name
        for node in entrypoint.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert not {
        node.module for node in entrypoint.body if isinstance(node, ast.ImportFrom)
    } & {
        "agent_workflow.infrastructure.database.repositories.webhook_inbox_repository",
        "agent_workflow.domain.ci_evidence",
        "agent_workflow.domain.webhook.inbox",
    }

    dependencies = ast.parse(
        (composition / "webhook_deps.py").read_text(encoding="utf-8")
    )
    assert "_ScopedWebhookInbox" not in ast.dump(dependencies)
    provider = next(
        node
        for node in dependencies.body
        if isinstance(node, ast.FunctionDef) and node.name == "compose_webhook"
    )
    scope = next(node for node in provider.body if isinstance(node, ast.With))
    assert ast.unparse(scope.items[0].context_expr) == "PostgresFactory.open(config)"
    assert any(
        isinstance(node, ast.Yield)
        and ast.unparse(node.value) == "create_webhook_use_case(factory)"
        for node in ast.walk(scope)
    )
    assert any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "SqlAlchemyWebhookInboxRepository"
        for node in ast.walk(dependencies)
    )
    factory_call = next(
        node
        for node in ast.walk(dependencies)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "SqlAlchemyWebhookInboxRepository"
    )
    assert any(
        keyword.arg == "session_scope"
        and isinstance(keyword.value, ast.Attribute)
        and keyword.value.attr == "get_scoped_session"
        for keyword in factory_call.keywords
    )
    assert any(
        isinstance(node, ast.FunctionDef) and node.name == "create_webhook_use_case"
        for node in dependencies.body
    )


@pytest.mark.parametrize(
    "source",
    [
        "from agent_workflow.workers import trusted_git",
        "from agent_workflow import workers",
    ],
)
def test_import_policy_rejects_nested_worker_parent_aliases(source):
    modules = imports_from_source(source, "agent_workflow.domain")
    assert any(forbidden("domain", module) for module in modules)


def test_controller_composition_has_no_worker_imports():
    path = SOURCE / "agent_workflow" / "composition" / "dispatch_deps.py"
    modules = imports(path)
    worker_imports = {
        module for module in modules if module.startswith("agent_workflow.workers")
    }
    assert not worker_imports
    assert area_for(path) == "composition"
    assert all(not forbidden("composition", module) for module in worker_imports)
    assert POLICY["ownership"]["src/agent_workflow/composition/**"] == "composition"
    assert "src/agent_workflow/bootstrap/**" not in POLICY["ownership"]
    assert "src/agent_workflow/mcp/**" not in POLICY["ownership"]


def test_nested_trusted_git_package_is_classified():
    path = SOURCE / "agent_workflow" / "workers" / "trusted_git" / "main.py"
    assert area_for(path) == "trusted_git"


# The inventory is audited against approved main@376aacf2. Lines are diagnostics,
# never exemptions. Repeated identical violations are counted per symbol.
# admin.py was clean at the approved base and still participates in the scan.
_LEGACY_R2_AST_INVENTORY = """\
src/agent_workflow/infrastructure/github/app_token.py|inline-import|ControllerAppToken.__call__|jwt|1
src/agent_workflow/interfaces/mcp/security.py|inline-import|authorize_context|mcp.server.auth.middleware.auth_context.get_access_token|1
src/agent_workflow/interfaces/mcp/security.py|inline-import|authorize_techlead|mcp.server.auth.middleware.auth_context.get_access_token|1
src/agent_workflow/interfaces/mcp/server.py|inline-import|create_mcp_server|agent_workflow.interfaces.mcp.auth0_oauth.Auth0TokenVerifier|1
src/agent_workflow/interfaces/mcp/server.py|inline-import|create_mcp_server|agent_workflow.interfaces.mcp.auth0_oauth.load_auth0_config|1
src/agent_workflow/interfaces/mcp/server.py|inline-import|create_mcp_server|mcp.server.auth.settings.AuthSettings|1
src/agent_workflow/interfaces/mcp/server.py|inline-import|create_mcp_server|pydantic.AnyHttpUrl|1
src/agent_workflow/sandbox_state_paths.py|inline-import|_windows_fixed_drive|ctypes|1
"""
LEGACY_R2_AST = tuple(
    (path, rule, symbol, detail, int(occurrence))
    for entry in _LEGACY_R2_AST_INVENTORY.splitlines()
    for path, rule, symbol, detail, occurrence in [entry.split("|")]
)


CORE_IMPORTS = {
    "pydantic",
    "sqlalchemy",
    "fastapi",
    "httpx",
    "aio_pika",
    "importlib",
    "agent_workflow.app_config",
}
UNSAFE_CALLS = {"print", "open", "eval", "exec", "__import__"}
USE_CASE_TYPES = {
    "Any",
    "AbstractContextManager",
    "ContextManager",
    "Session",
    "Engine",
    "PostgresFactory",
}
TASK_USE_CASE = "src/agent_workflow/application/task/use_cases/authorize_task.py"
TASK_COMPOSITION = "src/agent_workflow/composition/task_deps.py"
SESSION_UOW = "src/agent_workflow/infrastructure/database/unit_of_work.py"


def _qualified(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_qualified(node.value)}.{node.attr}"
    return ""


def _imports_in(node, package):
    if isinstance(node, ast.Import):
        return [
            (
                alias.name,
                alias.asname or alias.name.split(".")[0],
                alias.name if alias.asname else alias.name.split(".")[0],
            )
            for alias in node.names
        ]
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        if node.level:
            module = resolve_name("." * node.level + module, package)
        return [
            (
                f"{module}.{alias.name}",
                alias.asname or alias.name,
                f"{module}.{alias.name}",
            )
            for alias in node.names
        ]
    return []


def _qualified_alias(node, aliases):
    name = _qualified(node)
    first, dot, rest = name.partition(".")
    return aliases.get(first, first) + dot + rest


def _module_try(parent, parents):
    # Optional dependencies can be imported in a module-level import guard.
    return (
        isinstance(parent, ast.Try)
        and isinstance(parents.get(parent), ast.Module)
        and any(
            _qualified(handler.type) in {"ImportError", "ModuleNotFoundError"}
            for handler in parent.handlers
        )
    )


def _annotations(args):
    return [
        arg
        for arg in (
            *args.posonlyargs,
            *args.args,
            args.vararg,
            *args.kwonlyargs,
            args.kwarg,
        )
        if arg and arg.arg != "self"
    ]


def _usecases(tree):
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and node.name.endswith("UseCase")
    ]


def _method(cls, name):
    return next(
        (
            node
            for node in cls.body
            if isinstance(node, ast.FunctionDef) and node.name == name
        ),
        None,
    )


def r2_violations(path, source):
    tree = ast.parse(source, filename=path)
    parents = {
        child: parent
        for parent in ast.walk(tree)
        for child in ast.iter_child_nodes(parent)
    }
    parts = Path(path).parts
    area = parts[2] if len(parts) > 3 else ""
    core = area in {"domain", "application"}
    opaque_core = area in {"domain", "application", "interfaces"}
    package = ".".join(parts[1:-1])
    aliases = {
        bound: qualified
        for node in ast.walk(tree)
        for _, bound, qualified in _imports_in(node, package)
    }
    found = []
    occurrences = Counter()

    def record(node, rule, detail):
        enclosing = [node.name] if isinstance(node, ast.ClassDef) else []
        parent = parents.get(node)
        while parent is not None:
            if isinstance(
                parent, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                enclosing.append(parent.name)
            parent = parents.get(parent)
        symbol = ".".join(reversed(enclosing)) or "<module>"
        key = (path, rule, symbol, detail)
        occurrences[key] += 1
        found.append(((*key, occurrences[key]), node.lineno))

    for node in sorted(
        ast.walk(tree),
        key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0)),
    ):
        for target, _, _ in _imports_in(node, package):
            if path == "src/agent_workflow/interfaces/cli/admin.py" and (
                target
                in {
                    "sqlite3",
                    "sqlalchemy",
                    "agent_workflow.domain.service",
                    "agent_workflow.integrations.github",
                    "agent_workflow.storage",
                    "agent_workflow.infrastructure",
                }
                or target.startswith(
                    (
                        "sqlite3.",
                        "sqlalchemy.",
                        "agent_workflow.domain.service.",
                        "agent_workflow.integrations.github.",
                        "agent_workflow.storage.",
                        "agent_workflow.infrastructure.",
                    )
                )
            ):
                record(node, "admin-legacy-import", target)
            parent = parents[node]
            typing_only = (
                isinstance(parent, ast.If)
                and isinstance(parents.get(parent), ast.Module)
                and node in parent.body
                and _qualified_alias(parent.test, aliases) == "typing.TYPE_CHECKING"
            )
            if not (
                isinstance(parent, ast.Module)
                or typing_only
                or (_module_try(parent, parents) and node in parent.body)
            ):
                record(node, "inline-import", target)
            if core and (
                any(
                    target == name or target.startswith(name + ".")
                    for name in CORE_IMPORTS
                )
                or forbidden(area, target)
            ):
                record(node, "core-import", target)
            if opaque_core and (
                target.split(".")[0] in {"sqlalchemy", "psycopg", "psycopg2"}
                or target == "agent_workflow.infrastructure.database"
                or target.startswith("agent_workflow.infrastructure.database.")
                or (
                    area == "interfaces"
                    and (
                        target == "agent_workflow.infrastructure"
                        or target.startswith("agent_workflow.infrastructure.")
                    )
                )
            ):
                record(node, "db-adapter-import", target)
        if opaque_core:
            identifier = ""
            if isinstance(node, ast.Name):
                identifier = node.id
            elif isinstance(node, ast.Attribute):
                identifier = node.attr
            elif isinstance(node, ast.arg):
                identifier = node.arg
            elif isinstance(node, ast.alias):
                identifier = node.name
                if node.asname and any(
                    fragment in node.asname.casefold()
                    for fragment in ("postgres", "sqlalchemy")
                ):
                    identifier = node.asname
            elif isinstance(
                node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                identifier = node.name
            if identifier and any(
                fragment in identifier.casefold()
                for fragment in ("postgres", "sqlalchemy")
            ):
                record(node, "db-adapter-name", identifier)
        if core and isinstance(node, ast.Call):
            target = _qualified_alias(node.func, aliases)
            if target.removeprefix("builtins.") in UNSAFE_CALLS or target in {
                "importlib.import_module",
                "importlib.util.module_from_spec",
            }:
                record(node, "core-call", target)
        if area == "interfaces" and isinstance(node, ast.Call):
            target = _qualified_alias(node.func, aliases)
            if target in {
                "__import__",
                "builtins.__import__",
                "importlib.import_module",
            }:
                record(node, "interface-dynamic-import", target)
        if (
            path == "src/agent_workflow/interfaces/cli/admin.py"
            and isinstance(node, ast.Attribute)
            and node.attr == "postgres"
        ):
            record(node, "admin-backend-selector", node.attr)
        if isinstance(node, ast.ClassDef):
            bases = [_qualified_alias(base, aliases) for base in node.bases]
            if area == "domain":
                for base in bases:
                    if (
                        base.startswith(("pydantic.", "sqlalchemy."))
                        or base.split(".")[-1] in {"BaseModel", "DeclarativeBase"}
                        or (
                            base.startswith("agent_workflow.infrastructure.")
                            and base.endswith(".Base")
                        )
                    ):
                        record(node, "domain-base", base)
            if (
                area == "application"
                and parts[-1] == "ports.py"
                and "typing.Protocol" in bases
                and not re.match(r"^I[A-Z]", node.name)
            ):
                record(node, "protocol-name", node.name)

    def blocked_annotation(annotation):
        for part in ast.walk(annotation):
            if _qualified_alias(part, aliases).split(".")[-1] in USE_CASE_TYPES:
                return True
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                try:
                    forward = ast.parse(part.value, mode="eval").body
                except SyntaxError:
                    continue
                if not isinstance(forward, ast.Constant) and blocked_annotation(
                    forward
                ):
                    return True
        return False

    if area == "application":
        for cls in _usecases(tree):
            init = _method(cls, "__init__")
            if init is None:
                record(cls, "use-case-init", cls.name)
                continue
            for param in _annotations(init.args):
                annotation = param.annotation
                if (
                    param.arg == "open_scope"
                    or annotation is None
                    or blocked_annotation(annotation)
                ):
                    record(param, "use-case-dependency", param.arg)
    return dict(found)


def _ratchet(actual, expected):
    new = actual.keys() - expected
    stale = expected - actual.keys()
    if new or stale:
        details = [
            f"{path}:{actual[key]} {rule} in {symbol}: {detail} (occurrence {occurrence})"
            for key in sorted(new)
            for path, rule, symbol, detail, occurrence in [key]
        ]
        details += [f"Stale AST exemption; prune {item}" for item in sorted(stale)]
        raise AssertionError("\n".join(details))


def test_r2_ast_ratchet_has_no_new_violations_or_stale_exemptions():
    actual = {}
    for path in source_files():
        actual.update(
            r2_violations(
                path.relative_to(ROOT).as_posix(), path.read_text(encoding="utf-8")
            )
        )
    assert len(LEGACY_R2_AST) == len(set(LEGACY_R2_AST))
    _ratchet(actual, set(LEGACY_R2_AST))


def _source_tree(path):
    return ast.parse((ROOT / path).read_text(encoding="utf-8"), filename=path)


def test_every_r2_use_case_has_unit_tests():
    tests = ROOT / "tests" / "unit"
    for path in (SOURCE / "agent_workflow" / "application").rglob("*.py"):
        if not _usecases(_source_tree(path)):
            continue
        candidates = list(tests.rglob(f"test_{path.stem}.py"))
        assert any(_has_tests(_source_tree(test)) for test in candidates), (
            f"{path}: expected test_{path.stem}.py with a test under tests/unit"
        )


def _has_tests(tree):
    return any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
        for node in ast.walk(tree)
    )


def _task_di(tree, path):
    (cls,) = [node for node in _usecases(tree) if node.name == "AuthorizeTaskUseCase"]
    init = _method(cls, "__init__")
    assert init is not None, f"{path}:{cls.lineno}: explicit constructor required"
    params = {arg.arg: _qualified(arg.annotation) for arg in _annotations(init.args)}
    assert (
        params.get("uow") == "IUnitOfWork"
        and params.get("repository") == "ITaskAuthorizationRepository"
        and "open_scope" not in params
    ), (
        f"{path}:{init.lineno}: inject IUnitOfWork and ITaskAuthorizationRepository directly"
    )
    execute = _method(cls, "execute")
    assert execute and any(
        isinstance(node, ast.With)
        and any(
            _qualified(item.context_expr) == "self._uow"
            and not isinstance(item.optional_vars, (ast.Tuple, ast.List))
            for item in node.items
        )
        for node in ast.walk(execute)
    ), f"{path}:{cls.lineno}: execute must enter its injected UoW"


def test_task_authorization_wiring_is_explicit():
    _task_di(_source_tree(TASK_USE_CASE), TASK_USE_CASE)
    cls = next(
        node
        for node in _source_tree(SESSION_UOW).body
        if isinstance(node, ast.ClassDef) and node.name == "SqlAlchemyUnitOfWork"
    )
    ctor = _method(cls, "__init__")
    params = {arg.arg: _qualified(arg.annotation) for arg in _annotations(ctor.args)}
    assert (
        params.get("session") == "Session" and "PostgresFactory" not in params.values()
    ), f"{SESSION_UOW}:{ctor.lineno}: receive a Session"
    tree = _source_tree(TASK_COMPOSITION)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant):
            assert node.value not in ("PG_RUNTIME_DSN", "PGHOSTADDR", "PGSERVICE"), (
                f"{TASK_COMPOSITION}:{node.lineno}: setting validation belongs in Config"
            )
        if isinstance(node, (ast.Name, ast.Attribute)):
            assert _qualified(node).split(".")[-1] not in {
                "environ",
                "getenv",
                "urlsplit",
                "validate_pg_runtime_dsn",
            }, f"{TASK_COMPOSITION}:{node.lineno}: setting validation belongs in Config"
    scope = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "create_authorize_task_use_case"
    )
    for block in (node for node in ast.walk(scope) if isinstance(node, ast.With)):
        for item in block.items:
            if not isinstance(item.context_expr, ast.Call) or not _qualified(
                item.context_expr.func
            ).endswith(".get_scoped_session"):
                continue
            session = _qualified(item.optional_vars)
            assignments = {
                _qualified(node.value.func): (
                    _qualified(node.targets[0]),
                    [_qualified(arg) for arg in node.value.args],
                )
                for node in block.body
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
            }
            unit, unit_args = assignments.get("SqlAlchemyUnitOfWork", ("", []))
            repo, repo_args = assignments.get(
                "SqlAlchemyTaskAuthorizationRepository", ("", [])
            )
            yields = [
                node.value
                for node in block.body
                if isinstance(node, ast.Expr) and isinstance(node.value, ast.Yield)
            ]
            assert session and unit and repo and unit_args == repo_args == [session], (
                f"{TASK_COMPOSITION}:{block.lineno}: share the injected Session"
            )
            assert any(
                isinstance(node.value, ast.Call)
                and _qualified(node.value.func) == "AuthorizeTaskUseCase"
                and not node.value.args
                and {
                    keyword.arg: _qualified(keyword.value)
                    for keyword in node.value.keywords
                }
                == {"uow": unit, "repository": repo}
                for node in yields
            ), (
                f"{TASK_COMPOSITION}:{block.lineno}: inject the scoped UoW and repository"
            )
            return
    pytest.fail(f"{TASK_COMPOSITION}:{scope.lineno}: scoped Session assembly missing")


@pytest.mark.parametrize(
    ("area", "module", "source", "rule"),
    [
        (
            "domain",
            "entity",
            "import pydantic as p\nclass Record(p.BaseModel): pass",
            "domain-base",
        ),
        (
            "domain",
            "entity",
            "from sqlalchemy.orm import DeclarativeBase as Parent\nclass Record(Parent): pass",
            "domain-base",
        ),
        ("domain", "entity", "from builtins import eval as run\nrun('x')", "core-call"),
        (
            "domain",
            "entity",
            "from importlib import import_module as load\nload('x')",
            "core-call",
        ),
        (
            "application",
            "use_case",
            "from typing import Any as Unsafe\nclass BadUseCase:\n def __init__(self, dependency: list[Unsafe]): pass",
            "use-case-dependency",
        ),
        (
            "application",
            "use_case",
            "class BadUseCase:\n def __init__(self, dependency: 'ContextManager[Session]'): pass",
            "use-case-dependency",
        ),
        (
            "application",
            "use_case",
            "class BadUseCase:\n def __init__(self, open_scope): pass",
            "use-case-dependency",
        ),
        (
            "application",
            "ports",
            "from typing import Protocol as Contract\nclass Store(Contract): pass",
            "protocol-name",
        ),
        (
            "application",
            "use_case",
            "from agent_workflow import infrastructure",
            "core-import",
        ),
        ("application", "use_case", "class BadUseCase: pass", "use-case-init"),
        ("application", "use_case", "def load():\n import json", "inline-import"),
        (
            "interfaces",
            "cli",
            "from agent_workflow.infrastructure.database import session_factory",
            "db-adapter-import",
        ),
        (
            "interfaces",
            "cli",
            "import agent_workflow.infrastructure.database.unit_of_work as storage",
            "db-adapter-import",
        ),
        (
            "interfaces",
            "cli",
            "from agent_workflow import infrastructure",
            "db-adapter-import",
        ),
        (
            "interfaces",
            "cli",
            "from .ports import PostgresGateway as Gateway",
            "db-adapter-name",
        ),
        (
            "domain",
            "exceptions",
            "from sqlalchemy.exc import OperationalError as BackendError",
            "db-adapter-import",
        ),
        (
            "application",
            "exceptions",
            "from agent_workflow.infrastructure.database.unit_of_work import PostgresUnavailableError as BackendError",
            "db-adapter-import",
        ),
        (
            "interfaces",
            "cli",
            "from psycopg import OperationalError as BackendError",
            "db-adapter-import",
        ),
        (
            "interfaces",
            "cli",
            "from importlib import import_module as load\nload('psycopg')",
            "interface-dynamic-import",
        ),
        (
            "interfaces",
            "cli",
            "def use_session(factory):\n postgres_client = factory()",
            "db-adapter-name",
        ),
        (
            "application",
            "use_case",
            "class SqlAlchemyStore: pass",
            "db-adapter-name",
        ),
        (
            "domain",
            "entity",
            "def from_Postgres(row): pass",
            "db-adapter-name",
        ),
    ],
)
def test_r2_ast_rejects_bad_source(area, module, source, rule):
    path = f"src/agent_workflow/{area}/{module}.py"
    with pytest.raises(AssertionError, match=rf"{path}:\d+ {rule}"):
        _ratchet(r2_violations(path, source), set())


def test_r2_ast_legacy_ratchet_rejects_added_and_stale_imports():
    path = "src/agent_workflow/interfaces/cli/admin.py"
    source = "def old():\n import json"
    expected = {(path, "inline-import", "old", "json", 1)}
    _ratchet(r2_violations(path, source), expected)
    with pytest.raises(AssertionError, match="interface-dynamic-import in provision"):
        dynamic = (
            "\ndef provision():\n __import__('agent_workflow.composition.task_deps')"
        )
        _ratchet(r2_violations(path, source + dynamic), expected)
    with pytest.raises(AssertionError, match="inline-import in new"):
        _ratchet(r2_violations(path, source + "\ndef new():\n import json"), expected)
    with pytest.raises(AssertionError, match="Stale AST exemption"):
        _ratchet(r2_violations(path, "def old(): pass"), expected)


def test_r2_ast_allows_typing_dependencies_and_plain_dtos():
    path = "src/agent_workflow/application/example/ports.py"
    source = """from typing import TYPE_CHECKING as CHECK, Protocol, Callable
if CHECK:
    from .dtos import Example
class IReader(Protocol): pass
class PlainDTO: pass
class GetUseCase:
    def __init__(self, reader: IReader, clock: Callable[[], float]): pass
"""
    _ratchet(r2_violations(path, source), set())
    assert _has_tests(ast.parse("class Suite:\n def test_work(self): pass"))
    assert not _has_tests(ast.parse("def fixture(): pass"))


@pytest.mark.parametrize(
    "source",
    [
        "from agent_workflow.domain.service import default_service",
        "from agent_workflow.domain.service import WorkflowService as Engine",
        "import sqlite3 as database",
        "from agent_workflow.storage.repository import SQLiteWorkflowRepository",
        "from agent_workflow.infrastructure.database import session_factory",
        "from agent_workflow.integrations.github import WorkflowError",
        "from agent_workflow.integrations import github as legacy_adapter",
    ],
)
def test_admin_rejects_legacy_and_database_imports(source):
    path = "src/agent_workflow/interfaces/cli/admin.py"
    with pytest.raises(AssertionError, match="admin-legacy-import"):
        _ratchet(r2_violations(path, source), set())


def test_admin_rejects_backend_selection_from_deprecated_flag():
    path = "src/agent_workflow/interfaces/cli/admin.py"
    with pytest.raises(AssertionError, match="admin-backend-selector"):
        _ratchet(r2_violations(path, "if args.postgres: select_backend()"), set())


def test_r2_ast_allows_cli_flag_without_concrete_names():
    path = "src/agent_workflow/interfaces/cli/example.py"
    source = 'BACKEND_FLAG = "--postgres"\ndef execute(command):\n return command'
    _ratchet(r2_violations(path, source), set())


def test_r2_ast_rejects_callback_task_di():
    source = "class AuthorizeTaskUseCase:\n def __init__(self, open_scope): pass"
    with pytest.raises(
        AssertionError, match="inject IUnitOfWork and ITaskAuthorizationRepository"
    ):
        _task_di(ast.parse(source), TASK_USE_CASE)


def test_ci_composition_does_not_expose_postgres_state_bundle():
    """CI wiring injects focused operations, never a DB-specific state facade."""
    paths = (
        SOURCE / "agent_workflow" / "composition" / "ci_deps.py",
        SOURCE / "agent_workflow" / "composition" / "dispatch_deps.py",
        SOURCE / "agent_workflow" / "composition" / "worker_deps.py",
    )
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        identifiers = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        classes = {
            node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
        }
        assert "PostgresCiStateDependencies" not in identifiers | classes
        assert "CiStateAdapter" not in identifiers | classes
    for name in ("ci_deps.py", "controller_deps.py", "dispatch_deps.py"):
        path = paths[0].with_name(name)
        assert not any(
            module == "agent_workflow.interfaces"
            or module.startswith("agent_workflow.interfaces.")
            for module in imports(path)
        )
    worker = ast.parse(paths[2].read_text(encoding="utf-8"))
    assert not any(
        isinstance(node, ast.Attribute) and node.attr == "ci_state"
        for node in ast.walk(worker)
    )


def test_runtime_cutover_retires_legacy_imports_and_keeps_outbound_boundary():
    package = SOURCE / "agent_workflow"
    assert not (package / "runners").exists()
    assert not (package / "coder_runtime.py").exists()
    retired = ("agent_workflow.runners", "agent_workflow.coder_runtime")
    for path in source_files():
        dependencies = imports(path, set(retired))
        assert not any(
            module == prefix or module.startswith(prefix + ".")
            for module in dependencies
            for prefix in retired
        ), path.relative_to(ROOT)
        if path.parent == package / "infrastructure" / "runtime":
            assert not any(
                module == "agent_workflow.interfaces"
                or module.startswith("agent_workflow.interfaces.")
                for module in imports(path, {"agent_workflow.interfaces"})
            ), path.relative_to(ROOT)


def test_dispatch_composition_injects_the_concrete_agent_execution_service():
    path = SOURCE / "agent_workflow" / "composition" / "dispatch_deps.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    factory = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "create_dispatch_use_case"
    )
    assert not any(
        isinstance(node, (ast.FunctionDef, ast.Lambda)) and node is not factory
        for node in ast.walk(factory)
    )
    service = next(
        node
        for node in factory.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "AgentExecutionService"
    )
    returned = next(node.value for node in factory.body if isinstance(node, ast.Return))
    assert isinstance(returned, ast.Call)
    assert isinstance(returned.func, ast.Name)
    assert returned.func.id == "RunDispatchPassUseCase"
    injected = next(
        keyword.value
        for keyword in returned.keywords
        if keyword.arg == "agent_execution"
    )
    assert isinstance(injected, ast.Name)
    assert isinstance(service.targets[0], ast.Name)
    assert injected.id == service.targets[0].id
    assert not any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"execute", "release_engine"}
        for node in ast.walk(tree)
    )


def _trusted_boundary_violations(source, module):
    prefix = "agent_workflow.workers.trusted_git"
    allowed = (
        (
            prefix + ".application",
            "agent_workflow.application.exceptions",
            "agent_workflow.contracts.exceptions",
            "agent_workflow.contracts.workflow_identity",
            "agent_workflow.contracts.workflow_states",
            "agent_workflow.domain.workflow_identity",
        )
        if module.startswith(prefix + ".application")
        else (
            prefix + ".application",
            prefix + ".composition",
            "agent_workflow.application.exceptions",
            "agent_workflow.contracts.exceptions",
        )
    )
    found = imports_from_source(source, module.rpartition(".")[0])
    violations = {
        name
        for name in found
        if name.startswith("agent_workflow")
        and not any(name == item or name.startswith(item + ".") for item in allowed)
    }
    if module == prefix + ".composition":
        violations = set()
        for node in ast.walk(ast.parse(source)):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "execute"
            ):
                violations.add("composition invokes use case")
    return violations


def test_trusted_worker_typed_application_and_presentation_separation():
    root = SOURCE / "agent_workflow/workers/trusted_git"
    for path in [
        root / "main.py",
        root / "composition.py",
        *(root / "application").glob("*.py"),
    ]:
        module = ".".join(path.relative_to(SOURCE).with_suffix("").parts)
        assert not _trusted_boundary_violations(path.read_text(), module), path
    tree = ast.parse((root / "main.py").read_text())
    assert (
        sum(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "execute"
            for node in ast.walk(tree)
        )
        == 2
    )
    paths = list(root.rglob("*.py"))
    modules = {
        ".".join(path.relative_to(SOURCE).with_suffix("").parts): path for path in paths
    }
    edges = {
        name: imports(path, set(modules)) & modules.keys()
        for name, path in modules.items()
    }
    assert not runtime_dependency_cycles(edges)


@pytest.mark.parametrize(
    "source,module",
    [
        (
            "from agent_workflow.workers.trusted_git.infrastructure.repository import git",
            "application.prepare",
        ),
        (
            "from agent_workflow.workers.trusted_git.infrastructure.app_auth import GitHubApp",
            "application.publish",
        ),
        (
            "from agent_workflow.workers.trusted_git.main import main",
            "application.contracts",
        ),
        ("from agent_workflow.workers.trusted_git import repository", "main"),
        (
            "from agent_workflow.workers.trusted_git.composition import create_prepare",
            "application.prepare",
        ),
        ("def run(case):\n    case.execute(request)", "composition"),
    ],
)
def test_trusted_worker_separation_detects_forbidden_dependencies_and_orchestration(
    source, module
):
    assert _trusted_boundary_violations(
        source, "agent_workflow.workers.trusted_git." + module
    )


@pytest.mark.parametrize(
    "source",
    [
        "from agent_workflow.workers.trusted_git.infrastructure.app_auth import GitHubApp",
        "import agent_workflow.workers.trusted_git.infrastructure.app_auth as publication",
        "from agent_workflow.workers import trusted_git",
        "from agent_workflow import workers",
    ],
)
def test_controller_worker_dependency_regression_detects_old_imports(source):
    modules = imports_from_source(source, "agent_workflow.composition")
    assert any(module.startswith("agent_workflow.workers") for module in modules)


def test_controller_local_validation_and_shared_credentials_have_no_worker_dependency():
    path = SOURCE / "agent_workflow/infrastructure/runtime/worker_config.py"
    assert not any(
        module.startswith("agent_workflow.workers") for module in imports(path)
    )
    tree = ast.parse(path.read_text())
    validate = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "validate_dispatch_worker_config"
    )
    assert [arg.arg for arg in validate.args.args] == ["config", "registry"]
    assert not any(
        isinstance(node, ast.ClassDef) and node.name == "_WorkerAppIdentity"
        for node in tree.body
    )
    leaf = SOURCE / "agent_workflow/github_app_credentials.py"
    assert imports(leaf) <= {
        "re",
        "pathlib",
        "agent_workflow.application.exceptions",
        "agent_workflow.contracts.github_app_credentials",
    }
    assert not any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr
        in {"read_bytes", "read_text", "open", "token", "api", "request_json"}
        for node in ast.walk(ast.parse(leaf.read_text()))
    )


def test_contract_github_app_credentials_never_reads_credential_files():
    path = SOURCE / "agent_workflow/contracts/github_app_credentials.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    forbidden_calls = {
        "read_bytes",
        "read_text",
        "open",
        "token",
        "api",
        "request_json",
    }
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = (
            node.func.attr
            if isinstance(node.func, ast.Attribute)
            else (node.func.id if isinstance(node.func, ast.Name) else None)
        )
        assert name not in forbidden_calls


# G3A additive gate: independent of the existing policy/exemptions and helpers.
_AGENT_WORKER = "agent_workflow.workers.agent_runtime"
_AGENT_CONTRACT = "agent_workflow.contracts"


def agent_runtime_imports(source: str, package: str) -> set[str]:
    """Resolve parent aliases too, including aliases absent from the source tree."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            found.add(base)
            found.update(f"{base}.{alias.name}" for alias in node.names)
    return found


def agent_runtime_boundary_violations(
    module: str, source: str, package: str
) -> set[str]:
    import sys

    found = agent_runtime_imports(source, package)
    if module == _AGENT_CONTRACT or module.startswith(_AGENT_CONTRACT + "."):
        allowed = (
            ()
            if module == _AGENT_CONTRACT + ".agent_runtime"
            else (
                _AGENT_CONTRACT + ".exceptions",
                _AGENT_CONTRACT + ".workflow_states",
            )
            if module == _AGENT_CONTRACT
            else (_AGENT_CONTRACT + ".exceptions",)
        )
    elif module.startswith(_AGENT_WORKER):
        allowed = (_AGENT_CONTRACT, "agent_workflow.application.exceptions")
        if module.startswith(_AGENT_WORKER + ".application"):
            allowed += (_AGENT_WORKER + ".application",)
        elif module.startswith(_AGENT_WORKER + ".interfaces"):
            allowed += (
                _AGENT_WORKER + ".application",
                _AGENT_WORKER + ".interfaces",
                _AGENT_WORKER + ".composition.dependencies",
            )
        elif module.startswith(_AGENT_WORKER + ".composition"):
            allowed += (
                _AGENT_WORKER + ".application",
                _AGENT_WORKER + ".infrastructure",
            )
        else:
            allowed += (_AGENT_WORKER + ".application",)
    else:
        # Controller code may consume the contract, never worker implementation.
        return {
            name
            for name in found
            if name == "agent_workflow.workers" or name.startswith(_AGENT_WORKER)
        }
    forbidden_io = {
        "subprocess",
        "socket",
        "sqlite3",
        "urllib",
        "http",
        "os",
        "pathlib",
    }
    if (
        module.startswith(_AGENT_WORKER + ".infrastructure")
        or module == _AGENT_WORKER + ".interfaces.cli"
    ):
        # G3C's fixed image CLI owns bounded Test/Probe subprocess dispatch.
        # Other Presentation modules keep the existing no-process/IO boundary.
        forbidden_io -= {"subprocess", "os", "pathlib"}
    elif module == _AGENT_CONTRACT + ".github_app_credentials":
        # Validates local PEM path shape only; no file content reads or network I/O.
        forbidden_io -= {"pathlib"}
    return {
        name
        for name in found
        if name.split(".")[0] in forbidden_io
        or (
            name.split(".")[0] not in sys.stdlib_module_names
            and not any(
                name == prefix or name.startswith(prefix + ".") for prefix in allowed
            )
        )
    }


def agent_runtime_composition_calls(source: str) -> set[str]:
    """Composition can construct the Use Case and its fixed local executor only."""
    tree = ast.parse(source)
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases.update(
                {
                    alias.asname or alias.name: f"{node.module}.{alias.name}"
                    for alias in node.names
                }
            )
    violations = set()
    constructors = {
        _AGENT_WORKER + ".application.use_cases.execute_agent.ExecuteAgent",
        _AGENT_WORKER + ".infrastructure.agy_executor.AgyCliExecutor",
        _AGENT_WORKER + ".infrastructure.codex_executor.CodexCliExecutor",
        _AGENT_WORKER + ".infrastructure.gemini_executor.GeminiCliExecutor",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = ast.unparse(node.func)
            if aliases.get(name, name) not in constructors:
                violations.add(name)
    return violations


def test_agent_runtime_boundaries_and_composition_are_enforced():
    for path in source_files():
        parts = path.relative_to(SOURCE).with_suffix("").parts
        module = ".".join(parts[:-1] if path.name == "__init__.py" else parts)
        package = module if path.name == "__init__.py" else module.rpartition(".")[0]
        source = path.read_text(encoding="utf-8")
        assert not agent_runtime_boundary_violations(module, source, package), path
        if module.startswith(_AGENT_WORKER + ".composition"):
            assert not agent_runtime_composition_calls(source), path


@pytest.mark.parametrize(
    "module,source",
    [
        (_AGENT_CONTRACT + ".agent_runtime", "import pydantic"),
        (
            _AGENT_CONTRACT + ".agent_runtime",
            "from agent_workflow import application as a",
        ),
        (_AGENT_WORKER + ".application.ports", "from .. import composition as deps"),
        (
            _AGENT_WORKER + ".application.ports",
            "from ..interfaces import main as entry",
        ),
        (_AGENT_WORKER + ".application.ports", "from ..infrastructure import provider"),
        (
            _AGENT_WORKER + ".application.ports",
            "from agent_workflow import infrastructure as i",
        ),
        (
            _AGENT_WORKER + ".application.ports",
            "from .... import application as controller",
        ),
        (
            _AGENT_WORKER + ".application.ports",
            "import agent_workflow.application.runtime.dtos",
        ),
        (
            _AGENT_WORKER + ".interfaces.main",
            "from .. import infrastructure as adapters",
        ),
        (
            _AGENT_WORKER + ".interfaces.main",
            "from agent_workflow.infrastructure import runtime",
        ),
        (
            _AGENT_WORKER + ".interfaces.main",
            "from agent_workflow.workers import trusted_git",
        ),
        (_AGENT_WORKER + ".application.ports", "import sqlalchemy as db"),
        (_AGENT_WORKER + ".application.ports", "import docker as host"),
        (_AGENT_WORKER + ".interfaces.main", "import subprocess"),
        (_AGENT_WORKER + ".application.ports", "from pathlib import Path as FS"),
        (
            _AGENT_WORKER + ".interfaces.main",
            "from ..infrastructure.codex_executor import CodexCliExecutor as Run",
        ),
        (
            _AGENT_WORKER + ".infrastructure.codex_executor",
            "from ....infrastructure import runtime as controller",
        ),
        (
            _AGENT_WORKER + ".infrastructure.codex_executor",
            "from ...trusted_git import main as publish",
        ),
        (_AGENT_WORKER + ".infrastructure.codex_executor", "import docker as host"),
        (_AGENT_WORKER + ".infrastructure.codex_executor", "import sqlalchemy as db"),
        (
            _AGENT_WORKER + ".composition.dependencies",
            "from ..interfaces import main as entry",
        ),
        (
            "agent_workflow.infrastructure.runtime.worker_payload",
            "from agent_workflow.workers import agent_runtime as worker",
        ),
        (
            "agent_workflow.infrastructure.runtime.worker_payload",
            "from ...workers.agent_runtime.interfaces import main",
        ),
    ],
)
def test_agent_runtime_gate_detects_forbidden_imports(module, source):
    assert agent_runtime_boundary_violations(module, source, module.rpartition(".")[0])


@pytest.mark.parametrize(
    "source",
    [
        "use_case.execute(request)",
        "from worker import execute as run\nrun(request)",
        "invoke = app.execute\ninvoke(request)",
        "getattr(app, 'execute')(request)",
    ],
)
def test_agent_runtime_gate_detects_composition_execution(source):
    assert agent_runtime_composition_calls(source)


def test_agent_runtime_gate_accepts_di_and_shared_stdlib():
    assert not agent_runtime_boundary_violations(
        _AGENT_CONTRACT + ".agent_runtime",
        "from dataclasses import dataclass\nimport re",
        _AGENT_CONTRACT,
    )
    assert not agent_runtime_boundary_violations(
        _AGENT_WORKER + ".interfaces.main",
        "from ..application.use_cases.execute_agent import ExecuteAgent\n"
        "from ..composition.dependencies import create_execute_agent",
        _AGENT_WORKER + ".interfaces",
    )
    assert not agent_runtime_composition_calls(
        "from agent_workflow.workers.agent_runtime.application.use_cases.execute_agent "
        "import ExecuteAgent as Factory\napp = Factory(executor)"
    )


def test_agent_runtime_import_graph_has_no_cycles():
    modules = {}
    for path in source_files():
        parts = path.relative_to(SOURCE).with_suffix("").parts
        name = ".".join(parts[:-1] if path.name == "__init__.py" else parts)
        if name.startswith((_AGENT_WORKER, _AGENT_CONTRACT)):
            modules[name] = path
    edges = {
        name: (
            agent_runtime_imports(
                path.read_text(encoding="utf-8"),
                name if path.name == "__init__.py" else name.rpartition(".")[0],
            )
            & modules.keys()
        )
        - {name}
        for name, path in modules.items()
    }
    assert not runtime_dependency_cycles(edges)


@pytest.mark.parametrize("dependency", ["socket", "sqlite3", "urllib", "http"])
def test_fixed_runtime_cli_preserves_other_io_exclusions(dependency):
    module = _AGENT_WORKER + ".interfaces.cli"
    assert agent_runtime_boundary_violations(
        module, "import " + dependency, module.rpartition(".")[0]
    )


def test_process_allowance_is_limited_to_fixed_image_cli():
    module = _AGENT_WORKER + ".interfaces.main"
    assert agent_runtime_boundary_violations(
        module, "import subprocess", module.rpartition(".")[0]
    )
    cli = _AGENT_WORKER + ".interfaces.cli"
    assert not agent_runtime_boundary_violations(
        cli, "import subprocess", cli.rpartition(".")[0]
    )
