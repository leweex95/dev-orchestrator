"""Deterministic, in-memory provider simulations for offline tests."""

from collections import deque
from dataclasses import dataclass

from ..contracts.github_v1 import GitHubDependency, GitHubObservation, RepositorySnapshot
from ..contracts.response_protocol import format_agent_message, validate_agent_message
from ..contracts.v1 import (
    AgentReport,
    AgentResponse,
    AgentState,
    Blocker,
    Conversation,
    ConversationReference,
    FailureCode,
    NextAction,
    Prompt,
    ProviderFailure,
    RequestResolution,
    RequestResolutionStatus,
    ResponseStatus,
    SubmissionCertainty,
    SubmissionReceipt,
)
from ..contracts.work_v1 import RoadmapTask


@dataclass(frozen=True)
class ScriptedReply:
    text: str = "Offline response"
    report: AgentReport | None = None
    running_polls: int = 0
    uncertain_submission: bool = False
    reconciliation_polls: int = 0
    failure: ProviderFailure | None = None
    raw_message: str | None = None
    retrieval_failures: tuple[ProviderFailure, ...] = ()
    resolution: RequestResolutionStatus = RequestResolutionStatus.UNKNOWN

    def __post_init__(self) -> None:
        if self.running_polls < 0 or self.reconciliation_polls < 0:
            raise ValueError("poll counts must be nonnegative")
        if sum(x is not None for x in (self.failure, self.report, self.raw_message)) > 1:
            raise ValueError("a scripted reply must select one response form")


class FakeConversationProvider:
    """Script one reply per unique submission. Retrieval advances simulated generation."""

    def __init__(self, replies: tuple[ScriptedReply, ...] = ()) -> None:
        self._replies = deque(replies)
        self._sessions: dict[str, Conversation] = {}
        self._conversations: dict[str, Conversation] = {}
        self._requests: dict[tuple[str, str], tuple[Prompt, ScriptedReply]] = {}
        self._remaining: dict[tuple[str, str], int] = {}
        self._receipts: dict[tuple[str, str], SubmissionReceipt] = {}
        self._reconciliations: dict[tuple[str, str], int] = {}
        self._retrieval_failures: dict[tuple[str, str], deque[ProviderFailure]] = {}

    async def open(self, *, session_key: str) -> Conversation:
        if session_key not in self._sessions:
            cid = f"conversation-{len(self._conversations) + 1}"
            conversation = Conversation(conversation_id=cid, url=f"https://example.test/{cid}")
            self._sessions[session_key] = conversation
            self._conversations[cid] = conversation
        return self._sessions[session_key]

    async def attach(self, reference: ConversationReference) -> Conversation:
        for conversation in self._conversations.values():
            if (
                reference.conversation_id
                and conversation.conversation_id != reference.conversation_id
            ):
                continue
            if reference.url and conversation.url != reference.url:
                continue
            return conversation
        raise KeyError("conversation not found")

    async def submit(self, conversation_id: str, prompt: Prompt) -> SubmissionReceipt:
        if conversation_id not in self._conversations:
            raise KeyError(conversation_id)
        key = (conversation_id, prompt.request_id)
        if key in self._requests:
            if self._requests[key][0] != prompt:
                raise ValueError("request ID reused with a different prompt")
            return self._receipts[key]
        reply = (
            self._replies.popleft() if self._replies else ScriptedReply(text=f"Echo: {prompt.text}")
        )
        self._requests[key] = (prompt, reply)
        self._remaining[key] = reply.running_polls
        self._reconciliations[key] = reply.reconciliation_polls
        self._retrieval_failures[key] = deque(reply.retrieval_failures)
        receipt = SubmissionReceipt(
            conversation_id=conversation_id,
            request_id=prompt.request_id,
            failure=(
                ProviderFailure(
                    code=FailureCode.TIMEOUT,
                    message="Submission acknowledgement timed out",
                    retryable=True,
                    submission=SubmissionCertainty.UNCERTAIN,
                )
                if reply.uncertain_submission
                else None
            ),
            certainty=(
                SubmissionCertainty.UNCERTAIN
                if reply.uncertain_submission
                else SubmissionCertainty.ACCEPTED
            ),
        )
        self._receipts[key] = receipt
        return receipt

    async def reconcile(self, conversation_id: str, request_id: str) -> SubmissionReceipt:
        key = (conversation_id, request_id)
        if key not in self._requests:
            return SubmissionReceipt(
                conversation_id=conversation_id,
                request_id=request_id,
                certainty=SubmissionCertainty.NOT_SUBMITTED,
            )
        if self._reconciliations[key] > 0:
            self._reconciliations[key] -= 1
            return self._receipts[key]
        receipt = SubmissionReceipt(
            conversation_id=conversation_id,
            request_id=request_id,
            certainty=SubmissionCertainty.ACCEPTED,
        )
        self._receipts[key] = receipt
        return receipt

    async def resolve_request(self, conversation_id: str, request_id: str) -> RequestResolution:
        entry = self._requests.get((conversation_id, request_id))
        return RequestResolution(
            conversation_id=conversation_id,
            request_id=request_id,
            status=entry[1].resolution if entry else RequestResolutionStatus.UNKNOWN,
        )

    async def retrieve(self, conversation_id: str, request_id: str) -> AgentResponse:
        key = (conversation_id, request_id)
        prompt, reply = self._requests[key]
        if self._receipts[key].certainty != SubmissionCertainty.ACCEPTED:
            raise ValueError("reconcile uncertain submission before retrieval")
        if self._retrieval_failures[key]:
            return AgentResponse(
                conversation_id=conversation_id,
                request_id=request_id,
                status=ResponseStatus.FAILED,
                failure=self._retrieval_failures[key].popleft(),
            )
        if self._remaining[key] > 0:
            self._remaining[key] -= 1
            return AgentResponse(
                conversation_id=conversation_id,
                request_id=request_id,
                status=ResponseStatus.RUNNING,
            )
        if reply.failure:
            return AgentResponse(
                conversation_id=conversation_id,
                request_id=request_id,
                status=ResponseStatus.FAILED,
                failure=reply.failure,
            )
        if reply.raw_message is not None:
            return AgentResponse(
                conversation_id=conversation_id,
                request_id=request_id,
                status=ResponseStatus.COMPLETED,
                text=reply.raw_message,
            )
        if reply.report:
            report = reply.report
        elif prompt.outstanding_criterion_ids:
            report = AgentReport(
                schema_version="1.0",
                state=AgentState.READY,
                request_id=request_id,
                objective_id=prompt.objective_id,
                milestone_id=prompt.milestone_id,
                next_action=NextAction.CONTINUE,
                summary="Offline response",
                rationale="Advance the outstanding criterion",
                next_tasks=(
                    RoadmapTask(
                        task_id="offline-task",
                        objective_id=prompt.objective_id,
                        milestone_id=prompt.milestone_id,
                        title="Offline task",
                        rationale="Advance acceptance",
                        criterion_ids=prompt.outstanding_criterion_ids[:1],
                        deliverable="Offline result",
                        acceptance_checks=("Fixture passes",),
                        expected_contribution="Proves offline communication",
                        blocker_removal="Unblocks verification",
                        effort="Small",
                    ),
                ),
            )
        else:
            report = AgentReport(
                schema_version="1.0",
                state=AgentState.BLOCKED,
                request_id=request_id,
                objective_id=prompt.objective_id,
                milestone_id=prompt.milestone_id,
                next_action=NextAction.BLOCKED,
                summary="Offline response",
                rationale="No outstanding criterion supplied",
                blockers=(
                    Blocker(blocker_id="missing-criterion", description="Provide a criterion"),
                ),
            )
        if (report.request_id, report.objective_id, report.milestone_id) != (
            request_id,
            prompt.objective_id,
            prompt.milestone_id,
        ):
            raise ValueError("scripted report does not match prompt")
        return validate_agent_message(
            format_agent_message(reply.text, report), conversation_id=conversation_id, prompt=prompt
        )


class FakeGitHubProvider:
    """Advance each dependency's observation script independently, then repeat its last value."""

    def __init__(
        self,
        observations: tuple[GitHubObservation, ...] = (),
        snapshots: tuple[RepositorySnapshot, ...] = (),
    ) -> None:
        self.snapshots = {s.repository.casefold(): s for s in snapshots}
        self._observations: dict[GitHubDependency, deque[GitHubObservation]] = {}
        for observation in observations:
            self._observations.setdefault(observation.dependency, deque()).append(observation)

    async def observe(self, dependency: GitHubDependency) -> GitHubObservation:
        observations = self._observations.get(dependency)
        if not observations:
            raise KeyError(dependency)
        return observations.popleft() if len(observations) > 1 else observations[0]

    async def snapshot(self, repository: str) -> RepositorySnapshot:
        return self.snapshots[repository.casefold()]
