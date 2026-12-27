"""Construction-only checks for the PostgreSQL Controller composition root."""

import socket
import sqlite3
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from agent_workflow.app_config import AppConfig
from agent_workflow.application.ci.use_cases.acknowledge_ci_event import (
    AcknowledgeCiEventUseCase,
)
from agent_workflow.application.ci.use_cases.record_ci_evidence import (
    RecordCiEvidenceUseCase,
)
from agent_workflow.application.ci.use_cases.track_ci_task import TrackCiTaskUseCase
from agent_workflow.composition import dispatch_deps as composition
from agent_workflow.composition.ci_deps import PostgresCiWriteScope
from agent_workflow.composition.task_handoff_deps import PostgresHandoffProvider
from agent_workflow.domain.dispatch.identity import DispatchIdentity
from agent_workflow.infrastructure.ci.leadership_scope import PostgresCiLeadershipScope
from agent_workflow.infrastructure.database.repositories.ci_state_reader import (
    SqlAlchemyCiStateReader,
)
from agent_workflow.infrastructure.database.repositories.dispatch_ledger import (
    PostgresDispatchLedger,
)
from agent_workflow.infrastructure.database.session_factory import (
    PostgresFactory,
    PostgresUnavailableError,
)
from agent_workflow.infrastructure.postgres_leadership import (
    LeadershipDomain,
    PostgresLeadershipLock,
)
from agent_workflow.infrastructure.runtime.registry import RuntimeRegistry
from tests.unit.infrastructure.test_worker_config import worker_settings


def _compose(factory, *, identity):
    config = {
        "app_id": identity.app_id,
        "installation_id": identity.installation_id,
        "app_slug": identity.app_slug,
        "bot_id": identity.bot_id,
    }
    use_case = composition.create_dispatch_use_case(
        worker_settings(config),
        factory,
        registry=RuntimeRegistry(()),
        app_config=AppConfig(),
    )
    execution = use_case._agent_execution
    return SimpleNamespace(
        handoff_provider=execution._handoff_provider,
        dispatch=use_case._dispatch,
        ci_tracking=execution._ci,
        ci_write_scope=execution._ci._scope,
        ci_factory=factory,
        leadership=use_case._leadership,
    )


def _opened_factory() -> PostgresFactory:
    # The real constructor checks schema and would require a database.
    factory = object.__new__(PostgresFactory)
    factory._closed = False
    factory._engine = Mock()
    return factory


def test_composition_borrows_factory_and_builds_only_dispatch_dependencies(monkeypatch):
    factory = _opened_factory()
    forbidden = Mock(side_effect=AssertionError("construction performed work"))
    for method in (
        "open",
        "assert_schema_ready",
        "connect_session",
        "get_scoped_session",
        "transaction",
        "get_sync_session",
        "close",
    ):
        monkeypatch.setattr(PostgresFactory, method, forbidden)
    monkeypatch.setattr(PostgresLeadershipLock, "try_acquire", forbidden)
    monkeypatch.setattr(PostgresDispatchLedger, "claim", forbidden)
    monkeypatch.setattr(TrackCiTaskUseCase, "execute", forbidden)
    for watcher_component in (
        SqlAlchemyCiStateReader,
        RecordCiEvidenceUseCase,
        AcknowledgeCiEventUseCase,
        PostgresCiLeadershipScope,
    ):
        monkeypatch.setattr(watcher_component, "__init__", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)

    constructed_locks = Mock()
    init_lock = PostgresLeadershipLock.__init__

    def track_lock(lock, lock_factory, domain):
        constructed_locks(lock_factory, domain)
        init_lock(lock, lock_factory, domain)

    monkeypatch.setattr(PostgresLeadershipLock, "__init__", track_lock)
    dependencies = _compose(
        factory, identity=DispatchIdentity(1, 2, "fixture-app", 123)
    )

    assert isinstance(dependencies.handoff_provider, PostgresHandoffProvider)
    assert dependencies.handoff_provider.factory is factory
    assert isinstance(dependencies.dispatch, PostgresDispatchLedger)
    assert (
        dependencies.dispatch.factory,
        dependencies.dispatch.role,
        dependencies.dispatch.phase,
    ) == (
        factory,
        "dev",
        "code",
    )
    assert isinstance(dependencies.ci_tracking, TrackCiTaskUseCase)
    assert isinstance(dependencies.ci_write_scope, PostgresCiWriteScope)
    assert dependencies.ci_tracking._scope is dependencies.ci_write_scope
    assert dependencies.ci_write_scope.factory is factory
    assert dependencies.ci_factory is factory
    assert isinstance(dependencies.leadership, PostgresLeadershipLock)
    constructed_locks.assert_called_once_with(factory, LeadershipDomain.CONTROLLER)
    assert dependencies.leadership._key["domain"] == LeadershipDomain.CONTROLLER
    assert dependencies.leadership._connection is None
    assert factory._closed is False
    factory._engine.assert_not_called()
    forbidden.assert_not_called()
    for method in ("run", "start", "activate", "close"):
        assert not hasattr(dependencies, method)

    scoped_session = MagicMock()
    monkeypatch.setattr(factory, "get_scoped_session", scoped_session)
    with dependencies.ci_write_scope() as (uow, repository):
        session = scoped_session.return_value.__enter__.return_value
        assert uow._session is repository._session is session
    scoped_session.assert_called_once_with()
    scoped_session.return_value.__exit__.assert_called_once()


def test_controller_composition_does_not_expose_obsolete_watcher_path():
    assert not hasattr(composition, "PostgresCiWatcherDependencies")


def test_dispatch_binds_actual_operations_to_runtime_factory():
    factory = _opened_factory()
    config = {
        "app_id": 1,
        "installation_id": 2,
        "app_slug": "fixture-app",
        "bot_id": 123,
    }
    use_case = composition.create_dispatch_use_case(
        worker_settings(config),
        factory,
        registry=RuntimeRegistry(()),
        app_config=AppConfig(),
    )
    execution = use_case._agent_execution
    args = execution._adapter_factory.args
    assert args[1] is factory
    assert args[2] is args[3] is execution._handoff_provider
    assert args[4] is execution._ci._scope
    assert args[5] is execution._ci
    assert args[6] is execution._dispatch is use_case._dispatch
    assert args[7] is use_case._leadership


def test_invalid_or_closed_factory_fails_without_fallback():
    with pytest.raises(TypeError, match="opened PostgresFactory"):
        _compose(object(), identity=DispatchIdentity(1, 2, "fixture-app", 123))

    factory = _opened_factory()
    factory.close()
    with pytest.raises(PostgresUnavailableError, match="factory is closed"):
        _compose(factory, identity=DispatchIdentity(1, 2, "fixture-app", 123))


def test_borrowed_factory_closure_fails_on_later_use():
    factory = _opened_factory()
    dependencies = _compose(
        factory, identity=DispatchIdentity(1, 2, "fixture-app", 123)
    )
    factory.close()

    with pytest.raises(PostgresUnavailableError, match="factory is closed"):
        with dependencies.handoff_provider():
            pass
    assert dependencies.leadership._connection is None


def test_constructor_failure_does_not_close_borrowed_factory(monkeypatch):
    factory = _opened_factory()
    close = Mock(side_effect=AssertionError("ownership transferred"))
    monkeypatch.setattr(factory, "close", close)

    def reject(*args, **kwargs):
        raise RuntimeError("adapter construction failed")

    monkeypatch.setattr(composition, "PostgresDispatchLedger", reject)
    with pytest.raises(RuntimeError, match="adapter construction failed"):
        _compose(factory, identity=DispatchIdentity(1, 2, "fixture-app", 123))
    close.assert_not_called()
    assert factory._closed is False
