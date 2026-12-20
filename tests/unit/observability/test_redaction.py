"""Unit tests for centralized secret redaction and single-line log bounding."""

import pytest

from agent_workflow.observability.redaction import redact_secrets, sanitize_log_text


@pytest.mark.parametrize(
    ("raw", "secret_fragment"),
    [
        (
            "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAsecret\n-----END RSA PRIVATE KEY-----",
            "MIIEowIBAAKCAQEAsecret",
        ),
        (
            "-----BEGIN PRIVATE KEY-----\nunclosed-key-material",
            "unclosed-key-material",
        ),
        (
            "connect failed postgresql://wf_user:s3cr3tPass@db.internal:5432/workflow",
            "s3cr3tPass",
        ),
        (
            "dsn postgresql+psycopg://admin:pg_pass_99@localhost/app",
            "pg_pass_99",
        ),
        (
            "Authorization: Bearer eyJhbGciOiJSUzI1NiJ9.secret.sig",
            "eyJhbGciOiJSUzI1NiJ9",
        ),
        ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA=="),
        ("token ghp_1234567890abcdefABCDEF", "ghp_1234567890abcdefABCDEF"),
        ("token ghs_installationToken98765", "ghs_installationToken98765"),
        ("token gho_oauthToken54321", "gho_oauthToken54321"),
        ("token github_pat_11ABCDEF_secret123", "github_pat_11ABCDEF_secret123"),
        ("password=my_plain_password", "my_plain_password"),
        ('api_key: "super-secret-api-key"', "super-secret-api-key"),
        ("client_secret='quoted_secret_val'", "quoted_secret_val"),
    ],
)
def test_redact_secrets_masks_all_sensitive_patterns(raw: str, secret_fragment: str):
    redacted = redact_secrets(raw)
    assert secret_fragment not in redacted
    assert "[REDACTED" in redacted


def test_sanitize_log_text_enforces_single_line_and_max_length():
    raw = "line1\nline2\r\n\ttab\x00null token=ghp_SecretToken12345 " + ("x" * 100)
    sanitized = sanitize_log_text(raw, max_length=60)
    assert "\n" not in sanitized
    assert "\r" not in sanitized
    assert "\t" not in sanitized
    assert "\x00" not in sanitized
    assert "ghp_SecretToken12345" not in sanitized
    assert len(sanitized) <= 60
    assert sanitized.endswith("...")


def test_sanitize_log_text_handles_non_str_and_non_positive_limit():
    assert sanitize_log_text(None) == ""  # type: ignore[arg-type]
    assert sanitize_log_text("hello", max_length=0) == ""
    assert sanitize_log_text("abcdef", max_length=3) == "abc"
