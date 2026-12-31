"""Explicit PostgreSQL runtime connections; importing does not connect."""

from __future__ import annotations

import logging
import random
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Lock

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from agent_workflow.app_config import AppConfig, validate_pg_runtime_dsn
from agent_workflow.infrastructure.database.unit_of_work import (
    PostgresUnavailableError as PostgresUnavailableError,
)
from agent_workflow.observability.correlation import (
    get_correlation_id,
    is_valid_correlation_id,
)

CONNECT_TIMEOUT_SECONDS = 5
DEFAULT_STARTUP_MAX_ATTEMPTS = 5
DEFAULT_STARTUP_BASE_DELAY_SECONDS = 0.5
DEFAULT_STARTUP_MAX_DELAY_SECONDS = 8.0
EXPECTED_REVISION = "pg02p_data_driven_routing_matrix"
_LOGGER = logging.getLogger(__name__)


class _SchemaRevisionError(PostgresUnavailableError):
    """Non-retryable schema revision mismatch."""


class _TransientPostgresError(PostgresUnavailableError):
    """Transient PostgreSQL connection error eligible for bounded startup retry."""


_CORRELATION_COMMENT = re.compile(
    r"\A(?:/\* correlation_id=[A-Za-z0-9_-]{1,128} \*/ )+"
)
_LISTENER_LOCK = Lock()


def _correlate_statement(
    _connection: Connection,
    _cursor: object,
    statement: str,
    parameters: object,
    _context: object,
    _executemany: bool,
) -> tuple[str, object]:
    # A cached or caller-supplied correlation prefix cannot outlive its context.
    statement = _CORRELATION_COMMENT.sub("", statement, count=1)
    correlation_id = get_correlation_id()
    if is_valid_correlation_id(correlation_id):
        statement = f"/* correlation_id={correlation_id} */ {statement}"
    return statement, parameters


def _register_correlation_listener(engine: Engine) -> None:
    with _LISTENER_LOCK:
        if not event.contains(engine, "before_cursor_execute", _correlate_statement):
            event.listen(
                engine, "before_cursor_execute", _correlate_statement, retval=True
            )


class PostgresFactory:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._closed = False
        try:
            _register_correlation_listener(engine)
            self.assert_schema_ready()
        except Exception:
            engine.dispose()
            raise

    @classmethod
    def open(
        cls,
        config: AppConfig,
        *,
        max_attempts: int = DEFAULT_STARTUP_MAX_ATTEMPTS,
        base_delay: float = DEFAULT_STARTUP_BASE_DELAY_SECONDS,
        max_delay: float = DEFAULT_STARTUP_MAX_DELAY_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[float], float] | None = None,
    ) -> PostgresFactory:
        if config.pg_runtime_dsn is None:
            raise ValueError("PG_RUNTIME_DSN is required")
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if base_delay < 0 or max_delay < 0:
            raise ValueError("retry delays must be non-negative")
        dsn = validate_pg_runtime_dsn(config.pg_runtime_dsn)
        jitter_fn = (
            (lambda delay: random.uniform(0.0, delay * 0.25))
            if jitter is None
            else jitter
        )
        for attempt in range(1, max_attempts + 1):
            try:
                engine = create_engine(
                    dsn,
                    poolclass=NullPool,
                    connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
                    hide_parameters=True,
                )
                return cls(engine)
            except (_TransientPostgresError, OperationalError, OSError):
                if attempt >= max_attempts:
                    raise PostgresUnavailableError(
                        "PostgreSQL connection or schema readiness check failed"
                    ) from None
                raw_delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
                delay = max(0.0, raw_delay + max(0.0, jitter_fn(raw_delay)))
                _LOGGER.warning(
                    "postgres_startup_retry attempt=%s max_attempts=%s delay_seconds=%.3f",
                    attempt,
                    max_attempts,
                    delay,
                )
                sleep(delay)
            except _SchemaRevisionError:
                raise PostgresUnavailableError(
                    "PostgreSQL connection or schema readiness check failed"
                ) from None
            except PostgresUnavailableError:
                raise
            except Exception:
                raise PostgresUnavailableError(
                    "PostgreSQL connection or schema readiness check failed"
                ) from None
        raise PostgresUnavailableError(
            "PostgreSQL connection or schema readiness check failed"
        )

    def assert_schema_ready(self) -> None:
        if self._closed:
            raise PostgresUnavailableError("PostgreSQL factory is closed")
        try:
            with self._engine.connect() as connection:
                revisions = (
                    connection.execute(text("SELECT version_num FROM alembic_version"))
                    .scalars()
                    .all()
                )
                if revisions != [EXPECTED_REVISION]:
                    raise _SchemaRevisionError(
                        "PostgreSQL connection or schema readiness check failed"
                    )
        except _SchemaRevisionError:
            raise
        except (OperationalError, OSError):
            raise _TransientPostgresError(
                "PostgreSQL connection or schema readiness check failed"
            ) from None
        except Exception:
            raise PostgresUnavailableError(
                "PostgreSQL connection or schema readiness check failed"
            ) from None

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        """Commit successful work, roll back exceptions, and always close."""
        with self.connect_session() as connection:
            with connection.begin():
                yield connection

    @contextmanager
    def get_sync_session(self, connection: Connection) -> Iterator[Session]:
        """Lend an ORM Session on the caller's connection and close it on exit."""
        with Session(bind=connection, join_transaction_mode="rollback_only") as session:
            yield session

    @contextmanager
    def get_scoped_session(self) -> Iterator[Session]:
        """Yield a fresh Session bound to an idle connection."""
        with (
            self.connect_session() as connection,
            self.get_sync_session(connection) as session,
        ):
            yield session

    def connect_session(self) -> Connection:
        """Check out a connection until the caller closes or invalidates it."""
        if self._closed:
            raise PostgresUnavailableError("PostgreSQL factory is closed")
        try:
            return self._engine.connect()
        except Exception:
            raise PostgresUnavailableError("PostgreSQL connection failed") from None

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._engine.dispose()

    def __enter__(self) -> PostgresFactory:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
