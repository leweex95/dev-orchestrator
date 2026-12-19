import json
from datetime import datetime

import pytest
from pydantic import ValidationError

from dev_orchestrator.contracts.v1 import (
    AgentReport,
    AgentResponse,
    Check,
    CheckStatus,
    ExecutionState,
    GitHubObserved,
    GitHubSnapshot,
    GitHubTarget,
    NextAction,
    OrchestrationEvent,
    ResponseStatus,
)

TIME = datetime.fromisoformat("2026-01-01T00:00:00+00:00")
TARGET = GitHubTarget(repository="owner/repo", pull_request=7)


def test_event_round_trip():
    snapshot = GitHubSnapshot(
        target=TARGET,
        head_sha="a" * 40,
        observed_at=TIME,
        checks=(Check(name="test", status=CheckStatus.SUCCESS),),
    )
    event = OrchestrationEvent(
        event_id="e1",
        execution_id="x",
        sequence=0,
        occurred_at=TIME,
        payload=GitHubObserved(snapshot=snapshot),
    )
    assert OrchestrationEvent.model_validate_json(event.model_dump_json()) == event
    assert json.loads(event.model_dump_json())["payload"]["kind"] == "github.observed"


@pytest.mark.parametrize(
    "changes",
    [
        {"schema_version": "2.0"},
        {"revision": -1},
        {"updated_at": "2026-01-01T00:00:00"},
        {"unexpected": True},
        {"last_head_sha": "abc"},
    ],
)
def test_state_rejects_invalid_data(changes):
    values = {"execution_id": "x", "updated_at": TIME, **changes}
    with pytest.raises(ValidationError):
        ExecutionState.model_validate(values)


def test_response_invariants():
    base = {"conversation_id": "c", "request_id": "r"}
    with pytest.raises(ValidationError):
        AgentResponse(**base, status=ResponseStatus.FAILED)
    with pytest.raises(ValidationError):
        AgentResponse(**base, status=ResponseStatus.COMPLETED, error="oops")
    with pytest.raises(ValidationError):
        AgentResponse(**base, status=ResponseStatus.COMPLETED)
    report = AgentReport(next_action=NextAction.COMPLETE, summary="Done")
    assert AgentResponse(**base, status=ResponseStatus.COMPLETED, report=report).report == report
    assert AgentResponse(**base, status=ResponseStatus.FAILED, error="offline").error


def test_target_and_event_validation():
    with pytest.raises(ValidationError):
        GitHubTarget(repository="invalid", pull_request=0)
    with pytest.raises(ValidationError):
        OrchestrationEvent(
            event_id="e",
            execution_id="x",
            sequence=0,
            occurred_at=TIME,
            payload={"kind": "unknown"},
        )
