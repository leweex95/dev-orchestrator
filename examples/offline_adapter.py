"""Single-process offline demonstration. This fixture is not a GitHub verifier."""

from dev_orchestrator.agent import AgentServices
from dev_orchestrator.contracts.base_v1 import utc_now
from dev_orchestrator.contracts.github_v1 import (
    CheckStatus,
    ExecutionIdentity,
    GitHubObservation,
    WorkflowRun,
    WorkflowRunObservation,
)
from dev_orchestrator.contracts.v1 import AgentReport, AgentState, NextAction, OutcomeActions
from dev_orchestrator.contracts.verification import GitHubVerification
from dev_orchestrator.contracts.work_v1 import AcceptanceEvidence, EvidenceResult
from dev_orchestrator.engine import Engine
from dev_orchestrator.providers.fakes import (
    FakeConversationProvider,
    FakeGitHubProvider,
    ScriptedReply,
)

SHA = "a" * 40
DEPENDENCY = WorkflowRun(repository="example/example", run_id=42, attempt=1, head_sha=SHA)
SOURCE = "https://github.com/example/example/actions/runs/42"


class FixtureVerifier:
    def verify(self, dependency, observation):
        if dependency != DEPENDENCY or observation.dependency != DEPENDENCY:
            raise ValueError("Unexpected offline dependency")
        return GitHubVerification(
            dependency=dependency, outcome=observation.outcome, evaluated_at=utc_now()
        )


class DemoConversation(FakeConversationProvider):
    async def submit(self, conversation_id, prompt):
        key = (conversation_id, prompt.request_id)
        if key not in self._requests:
            common = dict(
                schema_version="1.0",
                request_id=prompt.request_id,
                objective_id=prompt.objective_id,
                milestone_id=prompt.milestone_id,
                summary="Offline fixture",
                rationale="Demonstrate verified progress",
            )
            if not self._requests:
                report = AgentReport(
                    **common,
                    state=AgentState.WAITING,
                    next_action=NextAction.WAIT,
                    github_dependencies=(DEPENDENCY,),
                    outcome_actions=OutcomeActions(
                        success="Review", failure="Fix", cancelled="Assess", timed_out="Assess"
                    ),
                )
            else:
                report = AgentReport(
                    **common,
                    state=AgentState.COMPLETE,
                    next_action=NextAction.COMPLETE,
                    milestone_completion_claim=True,
                    evidence=(
                        AcceptanceEvidence(
                            evidence_id="demo-evidence",
                            criterion_id="C1",
                            source=SOURCE,
                            head_sha=SHA,
                            result=EvidenceResult.PASSED,
                            observed_at=utc_now(),
                        ),
                    ),
                )
            self._replies.append(ScriptedReply(report=report))
        return await super().submit(conversation_id, prompt)


def create_engine(store):
    identity = ExecutionIdentity(
        repository=DEPENDENCY.repository, run_id=42, attempt=1, head_sha=SHA
    )
    observation = GitHubObservation(
        dependency=DEPENDENCY,
        observed_at=utc_now(),
        outcome=CheckStatus.SUCCESS,
        runs=(
            WorkflowRunObservation(execution=identity, workflow_id=7, status=CheckStatus.SUCCESS),
        ),
    )
    services = AgentServices()
    return Engine(
        store,
        DemoConversation(),
        FakeGitHubProvider((observation,)),
        FixtureVerifier(),
        services,
        services,
    )
