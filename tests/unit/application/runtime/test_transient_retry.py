import pytest

from agent_workflow.application.exceptions import RuntimeContractError
from agent_workflow.application.runtime.services.transient_retry import (
    is_transient_infra_error,
    run_with_transient_retry,
)
from agent_workflow.contracts.exceptions import BusinessRuleError


class HttpFailure(RuntimeError):
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}")


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError(),
        ConnectionError(),
        HttpFailure(429),
        HttpFailure(502),
        HttpFailure(503),
        HttpFailure(504),
        ValueError("invalid Codex receipt: Expecting value"),
    ],
)
def test_transient_whitelist(error):
    assert is_transient_infra_error(error)


@pytest.mark.parametrize(
    "error",
    [
        BusinessRuleError("no"),
        RuntimeContractError("invalid scope"),
        HttpFailure(400),
        ValueError("invalid scope"),
    ],
)
def test_non_transient_and_contract_errors_fail_closed(error):
    assert not is_transient_infra_error(error)


def test_retry_checks_fences_then_sleeps_before_each_retry():
    calls = []
    attempts = 0

    def operation():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TimeoutError("temporary")
        return "ok"

    result = run_with_transient_retry(
        operation,
        phase="prepare",
        delays_s=(5, 15),
        require_leadership=lambda: calls.append("leadership"),
        check_budget=lambda: calls.append("budget"),
        sleep=lambda delay: calls.append(delay),
    )

    assert result == "ok"
    assert calls == ["leadership", "budget", 5.0, "leadership", "budget", 15.0]


def test_retry_stops_when_budget_check_fails():
    calls = 0

    def check_budget():
        nonlocal calls
        calls += 1
        raise TimeoutError("deadline")

    with pytest.raises(TimeoutError, match="deadline"):
        run_with_transient_retry(
            lambda: (_ for _ in ()).throw(ConnectionError("temporary")),
            phase="code",
            delays_s=(5,),
            require_leadership=lambda: None,
            check_budget=check_budget,
            sleep=lambda _delay: pytest.fail("must not sleep after deadline"),
        )
    assert calls == 1


def test_retry_does_not_retry_business_failure():
    attempts = 0

    def operation():
        nonlocal attempts
        attempts += 1
        raise BusinessRuleError("ineligible")

    with pytest.raises(BusinessRuleError):
        run_with_transient_retry(
            operation,
            phase="publish",
            delays_s=(5, 15),
            require_leadership=lambda: None,
            check_budget=lambda: None,
            sleep=lambda _delay: None,
        )
    assert attempts == 1
