"""Independent PostgreSQL/Alembic foundation tests.

The live tests run only against an explicitly provided, disposable PostgreSQL
instance. They never connect to any operator's production deployment.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

sa = pytest.importorskip("sqlalchemy")


def _test_engine():
    dsn = os.environ.get("PG_TEST_DSN")
    if not dsn:
        pytest.skip("disposable PG_TEST_DSN not supplied")
    url = sa.engine.make_url(dsn)
    if url.drivername != "postgresql+psycopg" or not url.database:
        pytest.fail("PG_TEST_DSN must be a PostgreSQL+psycopg test DSN")
    return sa.create_engine(dsn, pool_pre_ping=True)


def test_alembic_has_no_checked_in_database_credentials():
    root = Path(__file__).resolve().parents[3]
    ini = (root / "alembic.ini").read_text(encoding="utf-8")
    env = (root / "alembic" / "env.py").read_text(encoding="utf-8")
    migration = (root / "alembic" / "versions" / "pg01_baseline.py").read_text(
        encoding="utf-8"
    )
    assert "sqlalchemy.url =" not in ini
    assert "PG_MIGRATOR_DSN" in env
    assert "CREATE SCHEMA wfc" not in migration
    assert "public schema must be empty for baseline" in migration
    assert "Destructive PostgreSQL baseline downgrade is forbidden" in migration
    assert "from flask " not in env.lower()
    assert "import flask" not in env.lower()


def test_postgres_baseline_tables_and_version():
    engine = _test_engine()
    try:
        inspector = sa.inspect(engine)
        expected = {
            "tasks",
            "task_dependencies",
            "review_attempts",
            "reviews",
            "review_findings",
            "task_events",
            "agent_dispatches",
            "agent_execution_evidence",
            "webhook_inbox",
            "controller_ci_tasks",
            "controller_ci_observations",
            "controller_ci_processed",
            "publication_intents",
            "agents",
            "role_routing",
            "routing_matrix",
            "runtime_models",
        }
        assert set(inspector.get_table_names(schema="public")) == expected | {
            "alembic_version"
        }
        assert "wfc" not in inspector.get_schema_names()
        assert "schema_migrations" not in inspector.get_table_names(schema="public")
        assert any(
            idx["name"] == "one_active_claim" and idx["unique"]
            for idx in inspector.get_indexes("review_attempts", schema="public")
        )
        assert any(
            idx["name"] == "webhook_inbox_body_digest"
            and idx["unique"]
            and idx["column_names"] == ["body_digest"]
            for idx in inspector.get_indexes("webhook_inbox", schema="public")
        )
        dispatch_indexes = {
            idx["name"]: idx
            for idx in inspector.get_indexes("agent_dispatches", schema="public")
        }
        assert dispatch_indexes["dispatch_replay_guard"]["unique"]
        assert dispatch_indexes["dispatch_replay_guard"]["column_names"] == [
            "task_id",
            "round_number",
            "input_sha",
        ]
        assert dispatch_indexes["agent_dispatch_identity"]["unique"]
        assert dispatch_indexes["agent_dispatch_identity"]["column_names"] == [
            "role",
            "phase",
            "subject_type",
            "subject_id",
            "subject_version",
        ]
        with engine.connect() as conn:
            assert (
                conn.execute(
                    sa.text("SELECT version_num FROM alembic_version")
                ).scalar_one()
                == "pg02q_runtime_models_catalog"
            )
    finally:
        engine.dispose()


def test_webhook_digest_upgrade_rejects_duplicates_and_preserves_history():
    import uuid

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[3]
    config = Config()
    config.set_main_option("script_location", str(root / "alembic"))
    revision = ScriptDirectory.from_config(config).get_revision("pg02d_webhook_digest")
    assert revision.down_revision == "pg02c_agent_dispatch"

    schema = "pg02d_" + uuid.uuid4().hex
    engine = _test_engine()
    assert engine.url.database in {"workflow_test", "workflow_ci"}
    try:
        with engine.connect() as conn, conn.begin() as transaction:
            conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(
                sa.text(
                    "CREATE TABLE webhook_inbox (delivery_id TEXT PRIMARY KEY, "
                    "body_digest TEXT NOT NULL)"
                )
            )
            conn.execute(
                sa.text(
                    "CREATE INDEX webhook_inbox_body_digest ON webhook_inbox (body_digest)"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO webhook_inbox VALUES ('first', 'body'), ('second', 'body')"
                )
            )
            with pytest.raises(RuntimeError, match="duplicate body digests"):
                with (
                    conn.begin_nested(),
                    Operations.context(MigrationContext.configure(conn)),
                ):
                    revision.module.upgrade()
            assert conn.execute(
                sa.text(
                    "SELECT delivery_id, body_digest FROM webhook_inbox ORDER BY delivery_id"
                )
            ).all() == [("first", "body"), ("second", "body")]
            assert not sa.inspect(conn).get_indexes("webhook_inbox", schema=schema)[0][
                "unique"
            ]

            conn.execute(
                sa.text(
                    "UPDATE webhook_inbox SET body_digest='different' WHERE delivery_id='second'"
                )
            )
            with Operations.context(MigrationContext.configure(conn)):
                revision.module.upgrade()
            assert conn.execute(
                sa.text(
                    "SELECT delivery_id, body_digest FROM webhook_inbox ORDER BY delivery_id"
                )
            ).all() == [("first", "body"), ("second", "different")]
            with pytest.raises(sa.exc.IntegrityError):
                with conn.begin_nested():
                    conn.execute(
                        sa.text("INSERT INTO webhook_inbox VALUES ('third', 'body')")
                    )
            transaction.rollback()
    finally:
        engine.dispose()


def test_postgres_dispatch_global_slot_unique_across_controllers():
    """A BLOCKED or ACTIVE dispatch reserves the slot despite another claimant."""
    from sqlalchemy.exc import IntegrityError

    engine = _test_engine()
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                conn.execute(
                    sa.text(
                        "INSERT INTO tasks(task_id,metadata,repository,branch,base_sha,"
                        "requested_effort,require_verified_effort,status,created_at,updated_at) "
                        "VALUES ('PG01_SLOT_TEST','{}','owner/repo','codex/example',:sha,"
                        "'high',1,'READY',0.0,0.0)"
                    ),
                    {"sha": "a" * 40},
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO agent_dispatches "
                        "(dispatch_id,task_id,round_number,input_sha,status,slot,deadline,role,phase,subject_type,subject_id,subject_version) "
                        "VALUES ('PG01_DISPATCH_A','PG01_SLOT_TEST',1,:sha,'ACTIVE',1,100.0,'dev','code','task','PG01_SLOT_TEST','1:' || :sha)"
                    ),
                    {"sha": "b" * 40},
                )
                with pytest.raises(IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            sa.text(
                                "INSERT INTO agent_dispatches "
                                "(dispatch_id,task_id,round_number,input_sha,status,slot,deadline,role,phase,subject_type,subject_id,subject_version) "
                                "VALUES ('PG01_DISPATCH_B','PG01_SLOT_TEST',2,:sha,'BLOCKED',1,100.0,'dev','code','task','PG01_SLOT_TEST','2:' || :sha)"
                            ),
                            {"sha": "c" * 40},
                        )
                assert (
                    conn.execute(
                        sa.text(
                            "SELECT COUNT(*) FROM agent_dispatches "
                            "WHERE dispatch_id = 'PG01_DISPATCH_A'"
                        )
                    ).scalar_one()
                    == 1
                )
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def test_postgres_rejects_publication_receipt_without_verified_state():
    from sqlalchemy.exc import IntegrityError

    engine = _test_engine()
    try:
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                conn.execute(
                    sa.text(
                        "INSERT INTO tasks(task_id,metadata,repository,branch,base_sha,"
                        "requested_effort,require_verified_effort,status,created_at,updated_at) "
                        "VALUES ('PG01_PUBLISH_TEST','{}','owner/repo','codex/example',:sha,"
                        "'high',1,'READY',0.0,0.0)"
                    ),
                    {"sha": "a" * 40},
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO agent_dispatches "
                        "(dispatch_id,task_id,round_number,input_sha,status,slot,deadline,role,phase,subject_type,subject_id,subject_version) "
                        "VALUES ('PG01_PUBLISH_DISPATCH','PG01_PUBLISH_TEST',1,:sha,"
                        "'BLOCKED',1,100.0,'dev','code','task','PG01_PUBLISH_TEST','1:' || :sha)"
                    ),
                    {"sha": "b" * 40},
                )
                with pytest.raises(IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            sa.text(
                                "INSERT INTO publication_intents "
                                "(dispatch_id,task_id,repository,branch,base_sha,input_sha,"
                                "expected_head_sha,tested_digest,state,pr_number,pr_url,"
                                "created_at,verified_at) VALUES "
                                "('PG01_PUBLISH_DISPATCH','PG01_PUBLISH_TEST','owner/repo',"
                                "'codex/example',:base,:input,:head,'digest','PREPARED',"
                                "5,'https://example.invalid/pull/5',0.0,NULL)"
                            ),
                            {"base": "a" * 40, "input": "b" * 40, "head": "c" * 40},
                        )
            finally:
                tx.rollback()
    finally:
        engine.dispose()


@pytest.mark.parametrize("mismatch", [False, True])
def test_nonempty_dispatch_upgrade_preserves_evidence_and_publication_fk(
    mismatch, monkeypatch
):
    """Exercise the actual revision in a transaction-local isolated schema."""
    import importlib.util
    import uuid

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = _test_engine()
    revision_path = (
        Path(__file__).resolve().parents[3] / "alembic/versions/pg02c_agent_dispatch.py"
    )
    revision_spec = importlib.util.spec_from_file_location(
        "pg02c_test_revision", revision_path
    )
    revision = importlib.util.module_from_spec(revision_spec)
    revision_spec.loader.exec_module(revision)
    baseline_path = (
        Path(__file__).resolve().parents[3] / "alembic/versions/pg01_baseline.py"
    )
    baseline_spec = importlib.util.spec_from_file_location(
        "pg01_test_revision", baseline_path
    )
    baseline = importlib.util.module_from_spec(baseline_spec)
    baseline_spec.loader.exec_module(baseline)
    schema = "pg02c_" + uuid.uuid4().hex
    assert sa.engine.make_url(os.environ["PG_TEST_DSN"]).database in {
        "workflow_test",
        "workflow_ci",
    }
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                # The identifier is a locally generated UUID, never user input.
                conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
                conn.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))

                # pg01 checks public explicitly. The scratch schema is new and empty;
                # override only that precheck while running the actual baseline DDL.
                class EmptySchemaCheck:
                    def execute(self, statement):
                        assert "information_schema.tables" in str(statement)
                        return self

                    def scalar_one_or_none(self):
                        return None

                with Operations.context(MigrationContext.configure(conn)):
                    with monkeypatch.context() as patch:
                        patch.setattr(
                            baseline.op, "get_bind", lambda: EmptySchemaCheck()
                        )
                        baseline.upgrade()
                conn.execute(
                    sa.text(
                        "INSERT INTO tasks(task_id,metadata,repository,branch,base_sha,requested_effort,require_verified_effort,status,created_at,updated_at) VALUES ('TASK','{}','owner/repo','branch',:sha,'high',0,'AWAITING_HANDOFF',0,0)"
                    ),
                    {"sha": "a" * 40},
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO coder_dispatches VALUES ('dispatch','TASK',1,:input,'DONE',NULL,123,:head,'')"
                    ),
                    {"input": "a" * 40, "head": "b" * 40},
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO coder_runtime_evidence VALUES ('dispatch','TASK',:input,'codex','v1',NULL,'UNVERIFIED',:digest,:head,42)"
                    ),
                    {"input": "a" * 40, "digest": "c" * 64, "head": "b" * 40},
                )
                conn.execute(
                    sa.text(
                        "INSERT INTO publication_intents(dispatch_id,task_id,repository,branch,base_sha,input_sha,expected_head_sha,tested_digest,state,created_at) VALUES ('dispatch','TASK','owner/repo','branch',:base,:input,:head,'digest','PREPARED',0)"
                    ),
                    {"base": "a" * 40, "input": "a" * 40, "head": "b" * 40},
                )
                if mismatch:
                    conn.execute(
                        sa.text("UPDATE coder_runtime_evidence SET input_sha='wrong'")
                    )
                    with pytest.raises(RuntimeError, match="incompatible historical"):
                        with Operations.context(MigrationContext.configure(conn)):
                            revision.upgrade()
                    return
                with Operations.context(MigrationContext.configure(conn)):
                    revision.upgrade()
                row = conn.execute(
                    sa.text(
                        "SELECT role,phase,subject_type,subject_id,subject_version,result_sha FROM agent_dispatches WHERE dispatch_id='dispatch'"
                    )
                ).one()
                assert tuple(row) == (
                    "dev",
                    "code",
                    "task",
                    "TASK",
                    "1:" + "a" * 40,
                    "b" * 40,
                )
                evidence = conn.execute(
                    sa.text(
                        "SELECT evidence_kind,trusted_writer,task_id,input_sha,published_head_sha FROM agent_execution_evidence WHERE dispatch_id='dispatch'"
                    )
                ).one()
                assert tuple(evidence) == (
                    "dev_runtime",
                    "host",
                    "TASK",
                    "a" * 40,
                    "b" * 40,
                )
                assert (
                    conn.execute(
                        sa.text(
                            "SELECT count(*) FROM publication_intents p JOIN agent_dispatches d USING(dispatch_id)"
                        )
                    ).scalar_one()
                    == 1
                )
                with pytest.raises(sa.exc.IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            sa.text(
                                "INSERT INTO publication_intents(dispatch_id,task_id,repository,branch,base_sha,input_sha,expected_head_sha,tested_digest,state,created_at) VALUES ('missing','TASK','owner/repo','branch','base','input','head','digest','PREPARED',0)"
                            )
                        )
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def test_dispatch_identity_upgrade_preserves_legacy_and_enforces_shape():
    import uuid

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "alembic")
    )
    revision = ScriptDirectory.from_config(config).get_revision(
        "pg02e_dispatch_identity"
    )
    assert revision.down_revision == "pg02d_webhook_digest"
    engine = _test_engine()
    assert engine.url.database in {"workflow_test", "workflow_ci"}
    schema = "pg02e_" + uuid.uuid4().hex
    try:
        with engine.connect() as conn, conn.begin() as transaction:
            conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(
                sa.text(
                    "CREATE TABLE agent_dispatches (id TEXT PRIMARY KEY, slot INTEGER UNIQUE, CHECK (slot = 1))"
                )
            )
            conn.execute(sa.text("INSERT INTO agent_dispatches VALUES ('legacy', 1)"))
            with Operations.context(MigrationContext.configure(conn)):
                revision.module.upgrade()
            assert conn.execute(
                sa.text(
                    "SELECT id, slot, github_app_id, github_installation_id, github_app_slug, github_bot_id FROM agent_dispatches"
                )
            ).one() == ("legacy", 1, None, None, None, None)
            for assignment in (
                "github_app_id=1",
                "github_app_id=0, github_installation_id=2, github_app_slug='ok', github_bot_id=3",
                "github_app_id=1, github_installation_id=2, github_app_slug='bad slug', github_bot_id=3",
            ):
                with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                    conn.execute(sa.text("UPDATE agent_dispatches SET " + assignment))
            conn.execute(
                sa.text(
                    "UPDATE agent_dispatches SET github_app_id=1, github_installation_id=2, github_app_slug='fixture-app', github_bot_id=3"
                )
            )
            with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(
                    sa.text(
                        "INSERT INTO agent_dispatches (id, slot) VALUES ('other', 1)"
                    )
                )
            transaction.rollback()
    finally:
        engine.dispose()


def test_task_backlog_upgrade_preserves_legacy_and_enforces_constraints():
    import uuid

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "alembic")
    )
    revision = ScriptDirectory.from_config(config).get_revision("pg02f_task_backlog")
    assert revision.down_revision == "pg02e_dispatch_identity"
    with pytest.raises(RuntimeError, match="downgrade is forbidden"):
        revision.module.downgrade()

    engine = _test_engine()
    assert engine.url.database in {"workflow_test", "workflow_ci"}
    schema = "pg02f_" + uuid.uuid4().hex
    try:
        with engine.connect() as conn, conn.begin() as transaction:
            conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(
                sa.text(
                    "CREATE TABLE tasks ("
                    "task_id TEXT PRIMARY KEY, "
                    "metadata TEXT NOT NULL, "
                    "repository TEXT NOT NULL, "
                    "branch TEXT NOT NULL, "
                    "base_sha TEXT NOT NULL, "
                    "requested_effort TEXT NOT NULL, "
                    "require_verified_effort INTEGER NOT NULL, "
                    "status TEXT NOT NULL, "
                    "created_at DOUBLE PRECISION NOT NULL, "
                    "updated_at DOUBLE PRECISION NOT NULL, "
                    "CONSTRAINT task_status_set CHECK ("
                    "status IN ('AWAITING_HANDOFF','READY_IN_REVIEW','IN_REVIEW',"
                    "'CHANGES_REQUESTED','APPROVED','ESCALATED'))"
                    ")"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO tasks VALUES ("
                    "'legacy-1', '{}', 'builacviet/agent-workflow', 'codex/legacy', "
                    "'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'medium', 1, "
                    "'AWAITING_HANDOFF', 1.0, 1.0)"
                )
            )
            with Operations.context(MigrationContext.configure(conn)):
                revision.module.upgrade()

            assert conn.execute(
                sa.text(
                    "SELECT task_id, priority, parent_task_id FROM tasks WHERE task_id = 'legacy-1'"
                )
            ).one() == ("legacy-1", 100, None)

            # DRAFT allows NULL branch and base_sha.
            conn.execute(
                sa.text(
                    "INSERT INTO tasks (task_id, metadata, repository, branch, base_sha, "
                    "requested_effort, require_verified_effort, status, created_at, updated_at) "
                    "VALUES ('draft-1', '{}', 'builacviet/agent-workflow', NULL, NULL, "
                    "'medium', 1, 'DRAFT', 2.0, 2.0)"
                )
            )

            # Non-DRAFT rejects NULL branch or base_sha.
            with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(
                    sa.text(
                        "INSERT INTO tasks (task_id, metadata, repository, branch, base_sha, "
                        "requested_effort, require_verified_effort, status, created_at, updated_at) "
                        "VALUES ('bad-auth', '{}', 'builacviet/agent-workflow', NULL, NULL, "
                        "'medium', 1, 'AWAITING_HANDOFF', 3.0, 3.0)"
                    )
                )

            # Self-parent rejected.
            with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(
                    sa.text(
                        "UPDATE tasks SET parent_task_id = 'draft-1' WHERE task_id = 'draft-1'"
                    )
                )

            # Self-dependency rejected.
            with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(
                    sa.text(
                        "INSERT INTO task_dependencies (task_id, depends_on_task_id) "
                        "VALUES ('draft-1', 'draft-1')"
                    )
                )

            # Valid dependency succeeds.
            conn.execute(
                sa.text(
                    "INSERT INTO task_dependencies (task_id, depends_on_task_id) "
                    "VALUES ('draft-1', 'legacy-1')"
                )
            )
            transaction.rollback()
    finally:
        engine.dispose()


def test_partial_dispatch_replay_model_and_migration_metadata():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from agent_workflow.infrastructure.database.models import AgentDispatch

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "alembic")
    )
    revision = ScriptDirectory.from_config(config).get_revision(
        "pg02g_partial_dispatch_replay"
    )
    assert revision is not None
    assert revision.down_revision == "pg02f_task_backlog"
    assert callable(revision.module.upgrade)
    assert callable(revision.module.downgrade)

    indexes = {idx.name: idx for idx in AgentDispatch.__table__.indexes}
    assert set(indexes) >= {"dispatch_replay_guard", "agent_dispatch_identity"}
    assert indexes["dispatch_replay_guard"].unique is True
    assert [col.name for col in indexes["dispatch_replay_guard"].columns] == [
        "task_id",
        "round_number",
        "input_sha",
    ]
    assert (
        str(indexes["dispatch_replay_guard"].dialect_options["postgresql"]["where"])
        == "status <> 'ACKNOWLEDGED'"
    )
    assert indexes["agent_dispatch_identity"].unique is True
    assert [col.name for col in indexes["agent_dispatch_identity"].columns] == [
        "role",
        "phase",
        "subject_type",
        "subject_id",
        "subject_version",
    ]
    assert (
        str(indexes["agent_dispatch_identity"].dialect_options["postgresql"]["where"])
        == "status <> 'ACKNOWLEDGED'"
    )


def test_partial_dispatch_replay_upgrade_and_downgrade():
    import uuid

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "alembic")
    )
    revision = ScriptDirectory.from_config(config).get_revision(
        "pg02g_partial_dispatch_replay"
    )
    assert revision.down_revision == "pg02f_task_backlog"

    engine = _test_engine()
    assert engine.url.database in {"workflow_test", "workflow_ci"}
    schema = "pg02g_" + uuid.uuid4().hex
    sha = "a" * 40
    try:
        with engine.connect() as conn, conn.begin() as transaction:
            conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(
                sa.text(
                    "CREATE TABLE agent_dispatches ("
                    "dispatch_id TEXT PRIMARY KEY, "
                    "role TEXT NOT NULL, "
                    "phase TEXT NOT NULL, "
                    "subject_type TEXT NOT NULL, "
                    "subject_id TEXT NOT NULL, "
                    "subject_version TEXT NOT NULL, "
                    "task_id TEXT, "
                    "round_number INTEGER, "
                    "input_sha TEXT, "
                    "status TEXT NOT NULL, "
                    "slot INTEGER, "
                    "CONSTRAINT dispatch_replay_guard UNIQUE (task_id, round_number, input_sha), "
                    "CONSTRAINT agent_dispatch_identity UNIQUE "
                    "(role, phase, subject_type, subject_id, subject_version)"
                    ")"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO agent_dispatches VALUES "
                    "('d1', 'dev', 'code', 'task', 'T1', '0:' || :sha, "
                    "'T1', 0, :sha, 'ACKNOWLEDGED', NULL)"
                ),
                {"sha": sha},
            )
            with Operations.context(MigrationContext.configure(conn)):
                revision.module.upgrade()

            # Prior ACKNOWLEDGED row allows a fresh ACTIVE retry row.
            conn.execute(
                sa.text(
                    "INSERT INTO agent_dispatches VALUES "
                    "('d2', 'dev', 'code', 'task', 'T1', '0:' || :sha, "
                    "'T1', 0, :sha, 'ACTIVE', 1)"
                ),
                {"sha": sha},
            )

            # Duplicate non-ACKNOWLEDGED rows remain strictly rejected.
            for idx, status in enumerate(("ACTIVE", "BLOCKED", "DONE"), 3):
                with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                    conn.execute(
                        sa.text(
                            "INSERT INTO agent_dispatches VALUES "
                            "(:did, 'dev', 'code', 'task', 'T1', '0:' || :sha, "
                            "'T1', 0, :sha, :status, NULL)"
                        ),
                        {"did": f"d{idx}", "sha": sha, "status": status},
                    )

            # Clear duplicate acknowledged row and verify downgrade restores constraints.
            conn.execute(
                sa.text("DELETE FROM agent_dispatches WHERE dispatch_id = 'd2'")
            )
            with Operations.context(MigrationContext.configure(conn)):
                revision.module.downgrade()
            with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(
                    sa.text(
                        "INSERT INTO agent_dispatches VALUES "
                        "('d6', 'dev', 'code', 'task', 'T1', '0:' || :sha, "
                        "'T1', 0, :sha, 'ACTIVE', 1)"
                    ),
                    {"sha": sha},
                )
            transaction.rollback()
    finally:
        engine.dispose()


def test_pr_terminal_states_migration_matches_model_and_factory():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "alembic")
    )
    graph = ScriptDirectory.from_config(config)
    revision = graph.get_revision("pg02h_pr_terminal_states")
    successor = graph.get_revision("pg02j_queued_promotion")
    assert revision.down_revision == "pg02g_partial_dispatch_replay"
    assert successor.module._PREVIOUS_STATUS_SET == revision.module._CURRENT
    assert (
        "MERGED" in revision.module._CURRENT and "CANCELLED" in revision.module._CURRENT
    )
    assert (
        "MERGED" not in revision.module._PREVIOUS
        and "CANCELLED" not in revision.module._PREVIOUS
    )


def test_pre_publish_blocked_migration_matches_model_and_factory():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from agent_workflow.infrastructure.database.models import AgentDispatch

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "alembic")
    )
    graph = ScriptDirectory.from_config(config)
    revision = graph.get_revision("pg02i_pre_publish_blocked")
    assert revision is not None
    assert revision.down_revision == "pg02h_pr_terminal_states"
    constraints = {
        constraint.name: str(constraint.sqltext)
        for constraint in AgentDispatch.__table__.constraints
        if isinstance(constraint, sa.CheckConstraint) and constraint.name is not None
    }
    assert constraints["dispatch_status_set"] == revision.module._CURRENT_STATUS_SET
    assert constraints["agent_slot_state"] == revision.module._CURRENT_SLOT_STATE
    assert "PRE_PUBLISH_BLOCKED" in revision.module._CURRENT_STATUS_SET
    assert "PRE_PUBLISH_BLOCKED" not in revision.module._PREVIOUS_STATUS_SET


def test_queued_dependency_promotion_migration_matches_model_and_factory():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from agent_workflow.infrastructure.database.models import Task
    from agent_workflow.infrastructure.database.session_factory import EXPECTED_REVISION

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "alembic")
    )
    graph = ScriptDirectory.from_config(config)
    assert all(len(rev.revision) <= 32 for rev in graph.walk_revisions())
    assert graph.get_current_head() == "pg02q_runtime_models_catalog"
    assert EXPECTED_REVISION == "pg02q_runtime_models_catalog"
    revision = graph.get_revision("pg02j_queued_promotion")
    status_revision = graph.get_revision("pg02m_ready_status")
    current_revision = graph.get_revision("pg02n_ready_null_base_sha")
    assert revision is not None
    assert status_revision is not None
    assert current_revision is not None
    assert revision.down_revision == "pg02i_pre_publish_blocked"
    constraints = {
        constraint.name: str(constraint.sqltext)
        for constraint in Task.__table__.constraints
        if isinstance(constraint, sa.CheckConstraint) and constraint.name is not None
    }
    assert constraints["task_status_set"] == status_revision.module._CURRENT_STATUS_SET
    assert (
        constraints["task_branch_base_sha_when_authorized"]
        == current_revision.module._CURRENT_CHECK
    )
    assert "QUEUED" in revision.module._CURRENT_STATUS_SET
    assert "QUEUED" not in revision.module._PREVIOUS_STATUS_SET


def test_dynamic_agent_config_migration_matches_model_and_factory():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from agent_workflow.infrastructure.database.models import (
        AgentConfigRow,
        RoleRoutingRow,
    )
    from agent_workflow.infrastructure.database.session_factory import EXPECTED_REVISION

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "alembic")
    )
    graph = ScriptDirectory.from_config(config)
    assert graph.get_current_head() == "pg02q_runtime_models_catalog"
    assert EXPECTED_REVISION == "pg02q_runtime_models_catalog"
    revision = graph.get_revision("pg02k_dynamic_agent_config")
    assert revision is not None
    assert revision.down_revision == "pg02j_queued_promotion"
    assert set(AgentConfigRow.__table__.columns.keys()) == {
        "agent_id",
        "runtime",
        "provider",
        "default_model",
        "default_effort",
        "allowed_models",
        "enabled",
        "updated_at",
    }
    assert set(RoleRoutingRow.__table__.columns.keys()) == {
        "role",
        "phase",
        "default_agent",
        "updated_at",
    }


def test_queued_dependency_promotion_upgrade_and_downgrade():
    import uuid

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "alembic")
    )
    revision = ScriptDirectory.from_config(config).get_revision(
        "pg02j_queued_promotion"
    )
    assert revision is not None
    assert revision.down_revision == "pg02i_pre_publish_blocked"

    engine = _test_engine()
    assert engine.url.database in {"workflow_test", "workflow_ci"}
    schema = "pg02j_" + uuid.uuid4().hex
    sha = "a" * 40
    try:
        with engine.connect() as conn, conn.begin() as transaction:
            conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(
                sa.text(
                    "CREATE TABLE tasks ("
                    "task_id TEXT PRIMARY KEY, "
                    "metadata TEXT NOT NULL, "
                    "repository TEXT NOT NULL, "
                    "branch TEXT, "
                    "base_sha TEXT, "
                    "requested_effort TEXT NOT NULL, "
                    "require_verified_effort INTEGER NOT NULL, "
                    "status TEXT NOT NULL, "
                    "created_at DOUBLE PRECISION NOT NULL, "
                    "updated_at DOUBLE PRECISION NOT NULL, "
                    "CONSTRAINT task_status_set CHECK ("
                    "status IN ('DRAFT','AWAITING_HANDOFF','READY_IN_REVIEW',"
                    "'IN_REVIEW','CHANGES_REQUESTED','APPROVED','ESCALATED',"
                    "'MERGED','CANCELLED')), "
                    "CONSTRAINT task_branch_base_sha_when_authorized CHECK ("
                    "status = 'DRAFT' OR (branch IS NOT NULL AND base_sha IS NOT NULL))"
                    ")"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO tasks VALUES "
                    "('parent-1', '{}', 'builacviet/agent-workflow', 'codex/p1', "
                    ":sha, 'medium', 1, 'AWAITING_HANDOFF', 1.0, 1.0)"
                ),
                {"sha": sha},
            )
            with Operations.context(MigrationContext.configure(conn)):
                revision.module.upgrade()

            # QUEUED allows NULL base_sha when branch is present.
            conn.execute(
                sa.text(
                    "INSERT INTO tasks VALUES "
                    "('queued-1', '{}', 'builacviet/agent-workflow', 'codex/q1', "
                    "NULL, 'medium', 1, 'QUEUED', 2.0, 2.0)"
                )
            )

            # QUEUED still rejects NULL branch; READY still rejects NULL base_sha.
            for bad_id, bad_branch, bad_sha, bad_status in (
                ("bad-q-no-branch", None, None, "QUEUED"),
                ("bad-auth-no-sha", "codex/b2", None, "READY"),
            ):
                with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                    conn.execute(
                        sa.text(
                            "INSERT INTO tasks VALUES "
                            "(:tid, '{}', 'builacviet/agent-workflow', :branch, "
                            ":sha, 'medium', 1, :status, 3.0, 3.0)"
                        ),
                        {
                            "tid": bad_id,
                            "branch": bad_branch,
                            "sha": bad_sha,
                            "status": bad_status,
                        },
                    )

            # Downgrade fails atomically if QUEUED rows exist.
            with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                with Operations.context(MigrationContext.configure(conn)):
                    revision.module.downgrade()

            conn.execute(sa.text("DELETE FROM tasks WHERE task_id = 'queued-1'"))
            with Operations.context(MigrationContext.configure(conn)):
                revision.module.downgrade()

            with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(
                    sa.text(
                        "INSERT INTO tasks VALUES "
                        "('queued-after-downgrade', '{}', 'builacviet/agent-workflow', "
                        "'codex/q2', NULL, 'medium', 1, 'QUEUED', 4.0, 4.0)"
                    )
                )
            transaction.rollback()
    finally:
        engine.dispose()


def test_dispatch_error_code_migration_and_check_constraint():
    import uuid

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[3]
    config = Config()
    config.set_main_option("script_location", str(root / "alembic"))
    revision = ScriptDirectory.from_config(config).get_revision(
        "pg02o_dispatch_error_code"
    )
    assert revision.down_revision == "pg02n_ready_null_base_sha"

    schema = "pg02o_" + uuid.uuid4().hex
    engine = _test_engine()
    assert engine.url.database in {"workflow_test", "workflow_ci"}
    try:
        with engine.connect() as conn, conn.begin() as transaction:
            conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(
                sa.text(
                    "CREATE TABLE agent_dispatches ("
                    "dispatch_id TEXT PRIMARY KEY, "
                    "status TEXT NOT NULL, "
                    "detail TEXT NOT NULL DEFAULT ''"
                    ")"
                )
            )
            conn.execute(
                sa.text(
                    "INSERT INTO agent_dispatches (dispatch_id, status) "
                    "VALUES ('hist-1', 'DONE')"
                )
            )

            # Idempotent upgrade.
            with Operations.context(MigrationContext.configure(conn)):
                revision.module.upgrade()
                revision.module.upgrade()

            assert (
                conn.execute(
                    sa.text(
                        "SELECT error_code FROM agent_dispatches WHERE dispatch_id = 'hist-1'"
                    )
                ).scalar_one()
                is None
            )

            conn.execute(
                sa.text(
                    "INSERT INTO agent_dispatches (dispatch_id, status, error_code) "
                    "VALUES ('valid-1', 'BLOCKED', 'WORKER_TIMEOUT')"
                )
            )
            with pytest.raises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(
                    sa.text(
                        "INSERT INTO agent_dispatches (dispatch_id, status, error_code) "
                        "VALUES ('bad-1', 'BLOCKED', 'NOT_A_VALID_CODE')"
                    )
                )

            # Idempotent downgrade.
            with Operations.context(MigrationContext.configure(conn)):
                revision.module.downgrade()
                revision.module.downgrade()

            cols = {
                col["name"]
                for col in sa.inspect(conn).get_columns(
                    "agent_dispatches", schema=schema
                )
            }
            assert "error_code" not in cols
            transaction.rollback()
    finally:
        engine.dispose()


def test_data_driven_routing_matrix_migration_linear_chain_and_roundtrip():
    import uuid

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[3]
    config = Config()
    config.set_main_option("script_location", str(root / "alembic"))
    graph = ScriptDirectory.from_config(config)
    revision = graph.get_revision("pg02p_data_driven_routing_matrix")
    assert graph.get_heads() == ["pg02q_runtime_models_catalog"]
    assert revision.down_revision == "pg02o_dispatch_error_code"

    schema = "pg02p_" + uuid.uuid4().hex
    engine = _test_engine()
    assert engine.url.database in {"workflow_test", "workflow_ci"}
    try:
        with engine.connect() as conn, conn.begin() as transaction:
            conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))

            with Operations.context(MigrationContext.configure(conn)):
                revision.module.upgrade()

            tables = set(sa.inspect(conn).get_table_names(schema=schema))
            assert "routing_matrix" in tables
            seed_count = conn.execute(
                sa.text("SELECT COUNT(*) FROM routing_matrix")
            ).scalar_one()
            assert seed_count > 0

            with Operations.context(MigrationContext.configure(conn)):
                revision.module.downgrade()

            tables_after = set(sa.inspect(conn).get_table_names(schema=schema))
            assert "routing_matrix" not in tables_after
            transaction.rollback()
    finally:
        engine.dispose()


def test_runtime_models_migration_matches_model_and_factory():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from agent_workflow.infrastructure.database.models import RuntimeModelRow
    from agent_workflow.infrastructure.database.session_factory import EXPECTED_REVISION

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "alembic")
    )
    graph = ScriptDirectory.from_config(config)
    assert graph.get_heads() == ["pg02q_runtime_models_catalog"]
    assert EXPECTED_REVISION == graph.get_current_head()
    revision = graph.get_revision(EXPECTED_REVISION)
    assert revision.down_revision == "pg02p_data_driven_routing_matrix"
    assert tuple(RuntimeModelRow.__table__.primary_key.columns.keys()) == (
        "runtime",
        "model",
    )
    assert set(RuntimeModelRow.__table__.columns.keys()) == {
        "runtime",
        "model",
        "provider",
        "quota_bucket",
        "supported_efforts",
        "enabled",
        "updated_at",
    }
    assert all(not column.nullable for column in RuntimeModelRow.__table__.columns)


def test_runtime_models_migration_pg16_seed_constraints_and_roundtrip():
    import json
    import uuid

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory

    from agent_workflow.infrastructure.database.models import RuntimeModelRow

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[3] / "alembic")
    )
    revision = ScriptDirectory.from_config(config).get_revision(
        "pg02q_runtime_models_catalog"
    )
    engine = _test_engine()
    assert engine.url.database in {"workflow_test", "workflow_ci"}
    schema = "pg02q_" + uuid.uuid4().hex
    try:
        with engine.connect() as connection, connection.begin() as transaction:
            connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
            connection.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))
            with Operations.context(MigrationContext.configure(connection)):
                revision.module.upgrade()
            inspector = sa.inspect(connection)
            assert inspector.get_pk_constraint("runtime_models", schema=schema)[
                "constrained_columns"
            ] == ["runtime", "model"]
            columns = {
                column["name"]: column
                for column in inspector.get_columns("runtime_models", schema=schema)
            }
            assert set(columns) == set(RuntimeModelRow.__table__.columns.keys())
            assert all(not column["nullable"] for column in columns.values())
            assert columns["enabled"]["default"] == "true"
            checks = {
                check["name"]
                for check in inspector.get_check_constraints(
                    "runtime_models", schema=schema
                )
            }
            expected_checks = {
                constraint.name
                for constraint in RuntimeModelRow.__table__.constraints
                if isinstance(constraint, sa.CheckConstraint)
            }
            assert checks == expected_checks
            rows = (
                connection.execute(sa.select(RuntimeModelRow.__table__))
                .mappings()
                .all()
            )
            assert len(rows) == 16
            assert {row["model"] for row in rows if row["runtime"] == "codex"} == {
                "gpt-6.3-astra",
                "gpt-6.2-sol",
                "gpt-6.1-terra",
                "gpt-6-luna",
                "gpt-6-astra",
                "gpt-6.1-sol",
                "gpt-6-sol",
            }
            assert {row["model"] for row in rows if row["runtime"] == "agy"} == {
                "gemini-helium",
                "gemini-4-hydrogen",
                "gemini-4-neon",
                "gemini-4-carbon",
                "claude-sonnet-5-5",
                "claude-opus-5-5",
            }
            assert {row["model"] for row in rows if row["runtime"] == "gemini"} == {
                "gemini-2.5-pro",
                "gemini-2.5-flash",
                "gemini-2.5-flash-lite",
            }
            efforts = {
                "codex": ["low", "medium", "high", "xhigh"],
                "agy": ["low", "medium", "high", "xhigh", "max"],
                "gemini": [],
            }
            for row in rows:
                assert row["enabled"] is True
                assert json.loads(row["supported_efforts"]) == efforts[row["runtime"]]
                assert row["provider"] == (
                    "openai" if row["runtime"] == "codex" else "google"
                )
                assert row["quota_bucket"] == (
                    "openai"
                    if row["runtime"] == "codex"
                    else "claude"
                    if row["model"].startswith("claude")
                    else "gemini"
                )
            for field in (
                "runtime",
                "model",
                "provider",
                "quota_bucket",
                "supported_efforts",
            ):
                values = dict(
                    runtime="codex",
                    model="test-blank",
                    provider="openai",
                    quota_bucket="openai",
                    supported_efforts="[]",
                    enabled=True,
                    updated_at=0.0,
                )
                values[field] = " "
                with connection.begin_nested() as savepoint:
                    with pytest.raises(sa.exc.IntegrityError):
                        connection.execute(
                            sa.insert(RuntimeModelRow.__table__).values(**values)
                        )
                    savepoint.rollback()
            with Operations.context(MigrationContext.configure(connection)):
                revision.module.downgrade()
            assert "runtime_models" not in sa.inspect(connection).get_table_names(
                schema=schema
            )
            transaction.rollback()
    finally:
        engine.dispose()
