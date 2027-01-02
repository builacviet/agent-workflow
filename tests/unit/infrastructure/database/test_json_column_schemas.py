"""Strict persistence schemas preserve existing serialized column contracts."""

import json
from copy import deepcopy

import pytest

from agent_workflow.infrastructure.database import json_schemas as schemas

FINDING = {
    "finding_id": "F1",
    "severity": "high",
    "acceptance_criterion": "AC1",
    "file_path": "src/example.py",
    "line": 1,
    "description": "Problem",
    "suggested_correction": "Fix",
    "required_verification": "Test",
}
SUBMISSION = {
    "task_id": "TASK-1",
    "claim_token": "claim",
    "reviewed_head_sha": "a" * 40,
    "review_round": 1,
    "verdict": "CHANGES_REQUESTED",
    "summary": "Review",
    "findings": [FINDING],
    "prior_resolutions": {"F0": "FIXED"},
    "requested_effort": "medium",
    "actual_effort": None,
    "verification_evidence": None,
}
JSON_COLUMNS = [
    (
        schemas.encode_task_event_metadata,
        schemas.decode_task_event_metadata,
        {"round": 1, "nested": {"paths": ["a", "b"]}, "flag": True, "none": None},
    ),
    (
        schemas.encode_prior_resolutions,
        schemas.decode_prior_resolutions,
        {
            "F1": "FIXED",
            "F2": "NOT_FIXED",
            "F3": "PARTIALLY_FIXED",
            "F4": "NOT_VERIFIED",
        },
    ),
    (schemas.encode_submitted_payload, schemas.decode_submitted_payload, SUBMISSION),
    (
        schemas.encode_allowed_models,
        schemas.decode_allowed_models,
        ["model-a", "model-b"],
    ),
    (
        schemas.encode_supported_efforts,
        schemas.decode_supported_efforts,
        ["low", "high"],
    ),
]


@pytest.mark.parametrize("encode,decode,value", JSON_COLUMNS)
def test_json_column_round_trip_exact_shape(encode, decode, value):
    expected = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert encode(value) == expected
    assert json.loads(encode(value)) == value
    assert decode(encode(value)) == value
    assert encode(decode(json.dumps(value, indent=2))) == expected


@pytest.mark.parametrize("encode,decode,value", JSON_COLUMNS)
@pytest.mark.parametrize("text", ["", "{", "null", "42", '"text"', "NaN", "Infinity"])
def test_json_columns_reject_invalid_json_and_container(encode, decode, value, text):
    with pytest.raises(ValueError):
        decode(text)


@pytest.mark.parametrize("encode,decode,value", JSON_COLUMNS)
@pytest.mark.parametrize("invalid", [None, 1, "text", True])
def test_encoders_reject_wrong_types(encode, decode, value, invalid):
    with pytest.raises(ValueError):
        encode(invalid)


@pytest.mark.parametrize(
    "decode", [schemas.decode_allowed_models, schemas.decode_supported_efforts]
)
@pytest.mark.parametrize("text", ["[1]", "[true]", "[null]", "[{}]", '[["a"]]', "{}"])
def test_string_arrays_reject_non_strings(decode, text):
    with pytest.raises(ValueError):
        decode(text)


@pytest.mark.parametrize(
    "encode", [schemas.encode_allowed_models, schemas.encode_supported_efforts]
)
@pytest.mark.parametrize("value", [[1], [None], [True], [{}], ("a",)])
def test_string_array_encoders_are_strict(encode, value):
    with pytest.raises(ValueError):
        encode(value)


@pytest.mark.parametrize(
    "text",
    ["[]", '{"F":1}', '{"F":null}', '{"F":"unknown"}', '{"F":"FIXED","F":"NOT_FIXED"}'],
)
def test_prior_resolutions_reject_invalid_entries(text):
    with pytest.raises(ValueError):
        schemas.decode_prior_resolutions(text)


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        '{"a":NaN}',
        '{"a":Infinity}',
        '{"a":1e999}',
        '{"a":1,"a":2}',
        '{"nested":{"a":1,"a":2}}',
    ],
)
def test_event_metadata_rejects_corrupt_objects(text):
    with pytest.raises(ValueError):
        schemas.decode_task_event_metadata(text)


@pytest.mark.parametrize(
    "value", [{1: "bad key"}, {"a": float("nan")}, {"a": object()}, {"a": (1, 2)}]
)
def test_event_metadata_encoder_rejects_non_json_values(value):
    with pytest.raises(ValueError):
        schemas.encode_task_event_metadata(value)


@pytest.mark.parametrize("field", SUBMISSION)
def test_submission_requires_every_canonical_field(field):
    value = deepcopy(SUBMISSION)
    del value[field]
    with pytest.raises(ValueError):
        schemas.encode_submitted_payload(value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("extra", "unexpected"),
        ("task_id", 1),
        ("claim_token", None),
        ("review_round", True),
        ("review_round", "1"),
        ("review_round", 3),
        ("verdict", "READY"),
        ("summary", ""),
        ("findings", {}),
        ("prior_resolutions", {"F": "unknown"}),
        ("requested_effort", 1),
        ("actual_effort", []),
        ("verification_evidence", {}),
    ],
)
def test_submission_rejects_extra_or_wrong_values(field, value):
    payload = {**SUBMISSION, field: value}
    with pytest.raises(ValueError):
        schemas.encode_submitted_payload(payload)
    with pytest.raises(ValueError):
        schemas.decode_submitted_payload(json.dumps(payload))


@pytest.mark.parametrize("field", FINDING)
def test_submission_findings_require_exact_shape(field):
    finding = dict(FINDING)
    del finding[field]
    with pytest.raises(ValueError):
        schemas.encode_submitted_payload({**SUBMISSION, "findings": [finding]})


@pytest.mark.parametrize(
    "field,value",
    [
        ("extra", "bad"),
        ("severity", "unknown"),
        ("line", True),
        ("line", 0),
        ("description", 1),
    ],
)
def test_submission_rejects_malformed_findings(field, value):
    with pytest.raises(ValueError):
        schemas.encode_submitted_payload(
            {**SUBMISSION, "findings": [{**FINDING, field: value}]}
        )


@pytest.mark.parametrize(
    "encode,decode,value",
    [
        (
            schemas.encode_verification_evidence,
            schemas.decode_verification_evidence,
            "unverified",
        ),
        (
            schemas.encode_verification_evidence,
            schemas.decode_verification_evidence,
            "fixture",
        ),
        (
            schemas.encode_inference_telemetry,
            schemas.decode_inference_telemetry,
            "UNVERIFIED",
        ),
    ],
)
def test_existing_text_evidence_contract(encode, decode, value):
    assert encode(value) == value
    assert decode(encode(value)) == value


@pytest.mark.parametrize(
    "encode,decode",
    [
        (schemas.encode_verification_evidence, schemas.decode_verification_evidence),
        (schemas.encode_inference_telemetry, schemas.decode_inference_telemetry),
    ],
)
@pytest.mark.parametrize("value", [None, "", " ", [], {}, 1, True])
def test_evidence_rejects_wrong_values(encode, decode, value):
    with pytest.raises(ValueError):
        encode(value)
    with pytest.raises(ValueError):
        decode(value)


def test_telemetry_cannot_claim_verified_inference():
    with pytest.raises(ValueError):
        schemas.encode_inference_telemetry("VERIFIED")


@pytest.mark.parametrize("encode,decode,value", JSON_COLUMNS)
def test_json_decoders_require_text(encode, decode, value):
    with pytest.raises(ValueError):
        decode(b"{}")


@pytest.mark.parametrize(
    "encode,decode,empty",
    [
        (schemas.encode_task_event_metadata, schemas.decode_task_event_metadata, {}),
        (schemas.encode_prior_resolutions, schemas.decode_prior_resolutions, {}),
        (schemas.encode_allowed_models, schemas.decode_allowed_models, []),
        (schemas.encode_supported_efforts, schemas.decode_supported_efforts, []),
    ],
)
def test_empty_json_containers_preserve_schema(encode, decode, empty):
    assert decode(encode(empty)) == empty


def test_submission_preserves_null_line_and_evidence_strings():
    payload = {
        **SUBMISSION,
        "findings": [{**FINDING, "line": None}],
        "actual_effort": "high",
        "verification_evidence": "opaque evidence",
    }
    assert (
        schemas.decode_submitted_payload(schemas.encode_submitted_payload(payload))
        == payload
    )


def test_schema_matches_application_idempotency_serialization():
    from unittest.mock import MagicMock, Mock

    from agent_workflow.application.review.use_cases.submit_review import (
        SubmitReviewUseCase,
    )
    from agent_workflow.application.review.use_cases.write_contracts import (
        ReviewSubmission,
        SubmitReviewInput,
    )
    from agent_workflow.domain.review.policy import ClaimFacts, TaskFacts
    from agent_workflow.domain.states import WorkflowStatus

    repo = Mock()
    repo.lock_task.return_value = TaskFacts(
        "TASK-1", WorkflowStatus.IN_REVIEW, "a" * 40, "b" * 40, 0, "medium", False
    )
    repo.find_claim.return_value = ClaimFacts(
        "claim", "reviewer", "a" * 40, 100, "ACTIVE", None
    )
    repo.prior_findings.return_value = set()
    uow = MagicMock()
    use_case = SubmitReviewUseCase(
        uow, repo, clock=lambda: 1, token=lambda: "id", require_ci=False
    )
    submission = ReviewSubmission(
        "TASK-1",
        "claim",
        "a" * 40,
        1,
        WorkflowStatus.APPROVED,
        "Review",
        (),
        {},
        "medium",
    )
    use_case.execute(SubmitReviewInput(submission, "reviewer"))
    canonical = repo.submit.call_args.args[2]
    expected = {
        **SUBMISSION,
        "findings": [],
        "prior_resolutions": {},
        "verdict": "APPROVED",
    }
    assert schemas.decode_submitted_payload(canonical) == expected
    assert schemas.encode_submitted_payload(expected) == canonical


@pytest.mark.parametrize(
    "field,text", [("allowed_models", "[1]"), ("supported_efforts", "[true]")]
)
def test_dynamic_config_reader_translates_corrupt_arrays(field, text):
    from types import SimpleNamespace

    from agent_workflow.application.exceptions import CorruptedPersistenceDataError
    from agent_workflow.infrastructure.database.readers.dynamic_config_reader import (
        decode_agent_row,
        decode_runtime_model_row,
    )

    row = SimpleNamespace(
        agent_id="agent",
        runtime="codex",
        provider="openai",
        default_model="model",
        default_effort="medium",
        allowed_models='["model"]',
        enabled=True,
        updated_at=1,
        model="model",
        quota_bucket="default",
        supported_efforts='["medium"]',
    )
    setattr(row, field, text)
    decode = decode_agent_row if field == "allowed_models" else decode_runtime_model_row
    with pytest.raises(CorruptedPersistenceDataError):
        decode(row)


@pytest.mark.parametrize(
    "canonical,evidence", [("{}", "unverified"), (json.dumps(SUBMISSION), "")]
)
def test_review_write_rejects_corruption_before_session_effects(canonical, evidence):
    from unittest.mock import Mock

    from agent_workflow.infrastructure.database.repositories.review_writes import (
        PostgresReviewWrites,
    )

    session = Mock()
    with pytest.raises(ValueError):
        PostgresReviewWrites(session).submit(
            None, None, canonical, "review", "reviewer", 1, None, evidence
        )
    assert session.mock_calls == []


def test_claim_read_rejects_corrupt_submitted_payload():
    from types import SimpleNamespace

    from agent_workflow.application.exceptions import CorruptedPersistenceDataError
    from agent_workflow.infrastructure.database.repositories.review_writes import (
        _claim_facts,
    )

    with pytest.raises(CorruptedPersistenceDataError):
        _claim_facts(SimpleNamespace(submitted_payload="{}"))
