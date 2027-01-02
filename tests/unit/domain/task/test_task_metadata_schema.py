"""Canonical metadata shape, strict persistence parsing, and projection parity."""

import json
from dataclasses import fields
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_workflow.application.exceptions import CorruptedPersistenceDataError
from agent_workflow.application.task.backlog_dtos import TaskBacklogRecord
from agent_workflow.domain.exceptions import BusinessRuleError
from agent_workflow.domain.states import WorkflowStatus
from agent_workflow.domain.task.backlog import (
    PhaseAssignment,
    TaskMetadata,
    decode_stored_task_metadata,
    decode_task_metadata,
    encode_stored_task_metadata,
)
from agent_workflow.infrastructure.database.readers.task_backlog_reader import (
    _parse_details_metadata,
    _parse_summary_metadata,
)
from agent_workflow.infrastructure.database.repositories.task_backlog_repository import (
    PostgresTaskBacklogRepository,
    _decode_record,
    _encode_metadata,
)

KEYS = {
    "task_id",
    "title",
    "description",
    "acceptance_criteria",
    "definition_of_done",
    "repository",
    "branch",
    "base_sha",
    "requested_effort",
    "risk_level",
    "require_verified_effort",
    "context_paths",
    "allowed_write_paths",
    "phase_assignments",
    "synthetic",
}
OPTIONAL = {
    "branch",
    "base_sha",
    "require_verified_effort",
    "allowed_write_paths",
    "phase_assignments",
    "synthetic",
}


@pytest.fixture
def metadata():
    return TaskMetadata(
        task_id="SCHEMA-1",
        title="Schema",
        description="Strict metadata",
        acceptance_criteria=("AC1",),
        definition_of_done="Checks pass",
        repository="builacviet/agent-workflow",
        requested_effort="medium",
        risk_level="medium",
        context_paths=("src/example.py",),
        allowed_write_paths=("src/example.py",),
        phase_assignments={"dev.code": PhaseAssignment("codex-dev")},
    )


def test_exact_schema_keys_and_repository_reader_round_trip(metadata):
    assert {item.name for item in fields(TaskMetadata)} == KEYS
    record = TaskBacklogRecord(
        **{name: getattr(metadata, name) for name in KEYS},
        parent_task_id=None,
        depends_on=(),
        priority=0,
        status=WorkflowStatus.DRAFT,
        created_at=1.0,
        updated_at=2.0,
    )
    encoded = _encode_metadata(record)
    assert set(json.loads(encoded)) == KEYS
    assert decode_task_metadata(encoded) == metadata
    row = SimpleNamespace(
        **vars(record),
        metadata_text=encoded,
    )
    assert _decode_record(row, ()) == record
    details = _parse_details_metadata(encoded)
    for name, value in details.items():
        assert value == getattr(metadata, name)
    assert _parse_summary_metadata(encoded) == (
        metadata.title,
        metadata.risk_level,
        metadata.allowed_write_paths,
        metadata.phase_assignments,
    )


@pytest.mark.parametrize("name", sorted(KEYS))
def test_every_field_rejects_wrong_type(metadata, name):
    payload = metadata.to_mapping()
    payload[name] = 42
    with pytest.raises(BusinessRuleError):
        decode_task_metadata(json.dumps(payload))
    with pytest.raises(CorruptedPersistenceDataError):
        _parse_summary_metadata(json.dumps(payload))


@pytest.mark.parametrize("name", sorted(KEYS - OPTIONAL))
def test_missing_required_fields_rejected(metadata, name):
    payload = metadata.to_mapping()
    del payload[name]
    with pytest.raises(BusinessRuleError):
        decode_task_metadata(json.dumps(payload))


def test_legacy_optional_fields_and_minimal_projection(metadata):
    payload = metadata.to_mapping()
    for name in OPTIONAL:
        del payload[name]
    parsed = decode_task_metadata(json.dumps(payload))
    assert parsed.branch is None
    assert parsed.phase_assignments == {}
    assert parsed.synthetic is False
    assert _parse_summary_metadata('{"title":"Legacy"}') == ("Legacy", "", (), {})
    details = _parse_details_metadata('{"title":"Legacy"}')
    assert details["description"] == ""
    assert details["context_paths"] == ()


@pytest.mark.parametrize("extra", ["unexpected", "resume_mode"])
def test_canonical_schema_rejects_unknown_keys(metadata, extra):
    payload = metadata.to_mapping() | {extra: "retry_publish"}
    with pytest.raises(BusinessRuleError):
        decode_task_metadata(json.dumps(payload))


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        "null",
        "{",
        '{"title":"one","title":"two"}',
        '{"title":"X","phase_assignments":null}',
        '{"title":"X","context_paths":[false]}',
        '{"title":"X","synthetic":0}',
        '{"title":"X","phase_assignments":{"dev.code":{"agent":"dev","x":1}}}',
    ],
)
def test_corruption_rejected_by_both_read_projections(text):
    for parse in (_parse_summary_metadata, _parse_details_metadata):
        with pytest.raises(CorruptedPersistenceDataError):
            parse(text)


@pytest.mark.parametrize(
    "key", ['"dev.code"', "devcode", "dev.code.more", " dev.code", "dev.code\n"]
)
def test_malformed_phase_keys_rejected(metadata, key):
    payload = metadata.to_mapping()
    payload["phase_assignments"] = {key: {"agent": "codex-dev"}}
    with pytest.raises(BusinessRuleError):
        decode_task_metadata(json.dumps(payload))


def test_retry_marker_storage_compatibility_and_strict_validation(metadata):
    encoded = encode_stored_task_metadata(metadata, "retry_publish")
    assert decode_stored_task_metadata(encoded) == (metadata, "retry_publish")
    assert decode_task_metadata(encode_stored_task_metadata(metadata, None)) == metadata
    with pytest.raises(BusinessRuleError):
        decode_stored_task_metadata(encoded.replace("retry_publish", "invalid"))
    with pytest.raises(BusinessRuleError):
        decode_stored_task_metadata(encoded.replace('"retry_publish"', "null"))
    with pytest.raises(BusinessRuleError):
        decode_stored_task_metadata(encoded[:-1] + ',"extra":true}')


def test_resume_rejects_corrupt_metadata_before_writes(metadata):
    session = Mock()
    session.get.return_value = SimpleNamespace(metadata_text='{"title":"X","extra":1}')
    repository = PostgresTaskBacklogRepository(session)
    with pytest.raises(CorruptedPersistenceDataError):
        repository.resume_task(
            record=metadata,
            previous_status=WorkflowStatus.BLOCKED,
            next_status=WorkflowStatus.READY,
            resume_mode="resume_code",
            reason="Retry",
            now=1.0,
        )
    session.execute.assert_not_called()
    session.flush.assert_not_called()
