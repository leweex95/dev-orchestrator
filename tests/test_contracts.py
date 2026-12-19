import json

import pytest
from pydantic import ValidationError

from dev_orchestrator.contracts.github_v1 import (
    Check,
    CheckStatus,
    ExecutionIdentity,
    GitHubObservation,
    MergeStatus,
    PostMergeValidation,
    PullRequestChecks,
    PullRequestObservation,
    PullRequestState,
    WorkflowJob,
    WorkflowJobObservation,
    WorkflowRun,
    WorkflowRunObservation,
)
from dev_orchestrator.contracts.v1 import (
    AgentReport,
    AgentResponse,
    AgentState,
    ExecutionState,
    FailureCode,
    GitHubObserved,
    NextAction,
    OrchestrationEvent,
    ProviderFailure,
    ResponseStatus,
    SubmissionCertainty,
    SubmissionReceipt,
)

SHA = "a" * 40


def test_event_round_trip(now, target):
    observation = GitHubObservation(
        dependency=PullRequestChecks(target=target, required_checks=("test",)),
        observed_at=now,
        outcome=CheckStatus.SUCCESS,
        pull_request=PullRequestObservation(
            target=target,
            state=PullRequestState.OPEN,
            merge_status=MergeStatus.MERGEABLE,
            head_sha=SHA,
            required_checks=("test",),
        ),
        checks=(Check(name="test", status=CheckStatus.SUCCESS, required=True),),
    )
    event = OrchestrationEvent(
        event_id="e1",
        execution_id="x",
        sequence=0,
        occurred_at=now,
        payload=GitHubObserved(observation=observation),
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
def test_state_rejects_invalid_data(now, changes):
    with pytest.raises(ValidationError):
        ExecutionState.model_validate({"execution_id": "x", "updated_at": now, **changes})


def test_response_invariants(prompt):
    base = {"conversation_id": "c", "request_id": prompt.request_id}
    report = AgentReport(
        schema_version="1.0",
        state=AgentState.COMPLETE,
        request_id="r1",
        objective_id="O1",
        milestone_id="D1",
        next_action=NextAction.COMPLETE,
        summary="Done",
        rationale="Verified",
    )
    with pytest.raises(ValidationError):
        AgentResponse(**base, status=ResponseStatus.FAILED)
    raw = AgentResponse(**base, status=ResponseStatus.COMPLETED, text="Malformed footer")
    assert raw.report is None and raw.text == "Malformed footer"
    with pytest.raises(ValidationError):
        AgentResponse(**base, status=ResponseStatus.RUNNING, report=report)
    with pytest.raises(ValidationError):
        AgentResponse(
            **{**base, "request_id": "other"}, status=ResponseStatus.COMPLETED, report=report
        )
    failure = ProviderFailure(code=FailureCode.TIMEOUT, message="Timed out", retryable=True)
    assert AgentResponse(**base, status=ResponseStatus.FAILED, failure=failure).failure == failure
    with pytest.raises(ValidationError):
        AgentResponse(**base, status=ResponseStatus.RUNNING, failure=failure)


def test_pending_submission_correlation(now, prompt):
    receipt = SubmissionReceipt(
        conversation_id="c",
        request_id="r1",
        certainty=SubmissionCertainty.UNCERTAIN,
    )
    state = ExecutionState(
        execution_id="x",
        updated_at=now,
        conversation_id="c",
        pending_request_id="r1",
        pending_prompt=prompt,
        pending_submission=receipt,
    )
    assert ExecutionState.model_validate_json(state.model_dump_json()) == state
    with pytest.raises(ValidationError):
        ExecutionState(execution_id="x", updated_at=now, pending_submission=receipt)
    with pytest.raises(ValidationError):
        SubmissionReceipt(
            conversation_id="c",
            request_id="r1",
            certainty=SubmissionCertainty.ACCEPTED,
            failure=ProviderFailure(
                code=FailureCode.TIMEOUT,
                message="Timeout",
                retryable=True,
                submission=SubmissionCertainty.UNCERTAIN,
            ),
        )


def test_workflow_and_job_identity(now):
    identity = ExecutionIdentity(repository="owner/repo", run_id=12, attempt=2, head_sha=SHA)
    run = WorkflowRunObservation(execution=identity, workflow_id=3, status=CheckStatus.TIMED_OUT)
    job = WorkflowJobObservation(
        execution=identity, job_id=9, name="test", status=CheckStatus.FAILURE
    )
    run_dep = WorkflowRun(repository="owner/repo", run_id=12, attempt=2, head_sha=SHA)
    job_dep = WorkflowJob(repository="owner/repo", run_id=12, job_id=9, attempt=2)
    assert GitHubObservation(
        dependency=run_dep, observed_at=now, outcome=CheckStatus.TIMED_OUT, runs=(run,)
    ).runs == (run,)
    assert GitHubObservation(
        dependency=job_dep, observed_at=now, outcome=CheckStatus.FAILURE, jobs=(job,)
    ).jobs == (job,)
    with pytest.raises(ValidationError):
        GitHubObservation(
            dependency=WorkflowRun(repository="owner/repo", run_id=12, attempt=1),
            observed_at=now,
            outcome=CheckStatus.SUCCESS,
            runs=(run,),
        )
    with pytest.raises(ValidationError):
        GitHubObservation(
            dependency=WorkflowJob(repository="owner/repo", run_id=12, job_id=10),
            observed_at=now,
            outcome=CheckStatus.FAILURE,
            jobs=(job,),
        )


def test_post_merge_and_missing_outcomes(now, target):
    dep = PostMergeValidation(target=target, merge_commit=SHA, workflow_ids=(1,))
    pr = PullRequestObservation(
        target=target,
        state=PullRequestState.MERGED,
        merge_status=MergeStatus.MERGED,
        merge_commit=SHA,
    )
    assert (
        GitHubObservation(
            dependency=dep, observed_at=now, outcome=CheckStatus.SUCCESS, pull_request=pr
        ).pull_request.merge_commit
        == SHA
    )
    for status in (CheckStatus.MISSING, CheckStatus.UNCERTAIN):
        assert GitHubObservation(dependency=dep, observed_at=now, outcome=status).outcome == status
    with pytest.raises(ValidationError):
        GitHubObservation(dependency=dep, observed_at=now, outcome=CheckStatus.SUCCESS)
    with pytest.raises(ValidationError):
        GitHubObservation(
            dependency=dep,
            observed_at=now,
            outcome=CheckStatus.SUCCESS,
            pull_request=pr.model_copy(update={"merge_commit": "b" * 40}),
        )
