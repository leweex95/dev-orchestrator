import asyncio

import pytest

from dev_orchestrator.contracts.github_v1 import (
    CheckStatus,
    ExecutionIdentity,
    GitHubObservation,
    WorkflowRun,
    WorkflowRunObservation,
)
from dev_orchestrator.contracts.v1 import (
    AgentReport,
    AgentState,
    ConversationReference,
    FailureCode,
    NextAction,
    ProviderFailure,
    ResponseStatus,
    SubmissionCertainty,
)
from dev_orchestrator.providers.fakes import (
    FakeConversationProvider,
    FakeGitHubProvider,
    ScriptedReply,
)


def test_async_conversation_attachment_and_reconciliation(prompt):
    async def run():
        report = AgentReport(
            schema_version="1.0",
            state=AgentState.WAITING,
            request_id="r1",
            objective_id="O1",
            milestone_id="D1",
            next_action=NextAction.WAIT,
            summary="CI",
            rationale="Await checks",
        )
        provider = FakeConversationProvider(
            (
                ScriptedReply(
                    text="Done",
                    report=report,
                    running_polls=2,
                    uncertain_submission=True,
                    reconciliation_polls=1,
                ),
            )
        )
        conversation = await provider.open(session_key="run")
        cid = conversation.conversation_id
        assert await provider.open(session_key="run") == conversation
        assert await provider.attach(ConversationReference(url=conversation.url)) == conversation
        assert await provider.attach(ConversationReference(conversation_id=cid)) == conversation
        receipt = await provider.submit(cid, prompt)
        assert receipt.certainty == SubmissionCertainty.UNCERTAIN
        assert await provider.submit(cid, prompt) == receipt
        with pytest.raises(ValueError):
            await provider.retrieve(cid, "r1")
        assert receipt.failure.code == FailureCode.TIMEOUT
        assert (await provider.reconcile(cid, "r1")).certainty == SubmissionCertainty.UNCERTAIN
        assert (await provider.reconcile(cid, "r1")).certainty == SubmissionCertainty.ACCEPTED
        assert (await provider.retrieve(cid, "r1")).status == ResponseStatus.RUNNING
        assert (await provider.retrieve(cid, "r1")).status == ResponseStatus.RUNNING
        assert (await provider.retrieve(cid, "r1")).report == report
        with pytest.raises(ValueError):
            await provider.submit(cid, prompt.model_copy(update={"text": "Changed"}))
        assert (
            await provider.reconcile(cid, "absent")
        ).certainty == SubmissionCertainty.NOT_SUBMITTED

    asyncio.run(run())


def test_independent_github_transitions(now):
    async def run():
        dependency = WorkflowRun(repository="owner/repo", run_id=10)
        other = WorkflowRun(repository="owner/repo", run_id=20)
        statuses = (
            CheckStatus.PENDING,
            CheckStatus.RUNNING,
            CheckStatus.TIMED_OUT,
            CheckStatus.RUNNING,
            CheckStatus.SUCCESS,
        )
        observations = []
        for index, status in enumerate(statuses):
            identity = ExecutionIdentity(
                repository="owner/repo",
                run_id=10,
                attempt=1 if index < 3 else 2,
                head_sha="a" * 40,
            )
            observations.append(
                GitHubObservation(
                    dependency=dependency,
                    observed_at=now,
                    outcome=status,
                    runs=(
                        WorkflowRunObservation(execution=identity, workflow_id=1, status=status),
                    ),
                )
            )
        observations.append(
            GitHubObservation(
                dependency=other,
                observed_at=now,
                outcome=CheckStatus.MISSING,
            )
        )
        provider = FakeGitHubProvider(tuple(observations))
        assert (await provider.observe(other)).outcome == CheckStatus.MISSING
        results = [await provider.observe(dependency) for _ in statuses]
        assert tuple(result.outcome for result in results) == statuses
        assert results[-1].runs[0].execution.attempt == 2
        assert (await provider.observe(dependency)).outcome == CheckStatus.SUCCESS

    asyncio.run(run())


def test_scripted_provider_failure(prompt):
    async def run():
        failure = ProviderFailure(
            code=FailureCode.UNAVAILABLE,
            message="Generation failed",
            retryable=True,
            submission=SubmissionCertainty.ACCEPTED,
        )
        provider = FakeConversationProvider((ScriptedReply(failure=failure),))
        conversation = await provider.open(session_key="run")
        await provider.submit(conversation.conversation_id, prompt)
        response = await provider.retrieve(conversation.conversation_id, prompt.request_id)
        assert response.status == ResponseStatus.FAILED
        assert response.failure == failure

    asyncio.run(run())
