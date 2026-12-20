"""Version 1 execution, agent and event contracts."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from .base_v1 import CommitSha, Contract, Identifier, Repository, Text, Versioned
from .github_v1 import GitHubDependency, GitHubObservation, GitHubTarget
from .work_v1 import (
    AcceptanceCriterion,
    AcceptanceEvidence,
    ArchitecturalDecision,
    CompletedWork,
    RoadmapTask,
)


class NextAction(StrEnum):
    CONTINUE = "continue"
    WAIT = "wait"
    COMPLETE = "complete"
    BLOCKED = "blocked"
    ROLLOVER = "rollover"


class AgentState(StrEnum):
    WAITING = "waiting_for_dependencies"
    READY = "ready_for_next_task"
    BLOCKED = "human_blocked"
    COMPLETE = "milestone_complete"
    FAILED = "failed"


class OutcomeActions(Contract):
    success: Text
    failure: Text
    cancelled: Text
    timed_out: Text


class ReferencedPullRequest(Contract):
    repository: Repository
    number: Annotated[int, Field(gt=0)]
    url: Text
    head_sha: CommitSha | None = None

    @model_validator(mode="after")
    def validate_url(self) -> "ReferencedPullRequest":
        if self.url != f"https://github.com/{self.repository}/pull/{self.number}":
            raise ValueError("PR URL must match repository and number")
        return self


class Blocker(Contract):
    blocker_id: Identifier
    description: Text
    dependencies: tuple[GitHubDependency, ...] = ()


class ContextUpdate(Contract):
    progress_summary: Text
    decisions: tuple[ArchitecturalDecision, ...] = ()
    resolved_blocker_ids: tuple[Identifier, ...] = ()


class AgentReport(Versioned):
    """Structured footer required on completed development responses."""

    schema_version: Literal["1.0"]
    request_id: Identifier
    objective_id: Identifier
    milestone_id: Identifier
    next_action: NextAction
    state: AgentState
    summary: Text
    rationale: Text
    completed_work: tuple[CompletedWork, ...] = ()
    evidence: tuple[AcceptanceEvidence, ...] = ()
    next_tasks: tuple[RoadmapTask, ...] = ()
    github_dependencies: tuple[GitHubDependency, ...] = ()
    pull_requests: tuple[ReferencedPullRequest, ...] = ()
    outcome_actions: OutcomeActions | None = None
    milestone_completion_claim: bool = False
    acceptance_criteria: tuple[AcceptanceCriterion, ...] = ()
    blockers: tuple[Blocker, ...] = ()
    context_update: ContextUpdate | None = None

    @model_validator(mode="after")
    def validate_tasks(self) -> "AgentReport":
        ids = [task.task_id for task in self.next_tasks]
        if len(set(ids)) != len(ids):
            raise ValueError("next task IDs must be unique")
        if any(
            (task.objective_id, task.milestone_id) != (self.objective_id, self.milestone_id)
            for task in self.next_tasks
        ):
            raise ValueError("next tasks must reference the response objective and milestone")
        return self


class FailureCode(StrEnum):
    AUTHENTICATION = "authentication"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    INVALID_RESPONSE = "invalid_response"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    UNKNOWN = "unknown"
    CONTEXT_EXHAUSTED = "context_exhausted"
    CONVERSATION_INACCESSIBLE = "conversation_inaccessible"


class SubmissionCertainty(StrEnum):
    ACCEPTED = "accepted"
    NOT_SUBMITTED = "not_submitted"
    UNCERTAIN = "uncertain"


class ProviderFailure(Versioned):
    code: FailureCode
    message: Text
    retryable: bool
    submission: SubmissionCertainty = SubmissionCertainty.NOT_SUBMITTED
    retry_after_seconds: Annotated[float, Field(ge=0)] | None = None


class ProviderError(Exception):
    def __init__(self, failure: ProviderFailure) -> None:
        super().__init__(failure.message)
        self.failure = failure


class ResponseStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class AgentResponse(Versioned):
    conversation_id: Identifier
    request_id: Identifier
    status: ResponseStatus
    text: str = ""
    report: AgentReport | None = None
    failure: ProviderFailure | None = None

    @model_validator(mode="after")
    def validate_response(self) -> "AgentResponse":
        if (self.status == ResponseStatus.FAILED) != (self.failure is not None):
            raise ValueError("only failed responses require a provider failure")
        if self.report is not None and self.status != ResponseStatus.COMPLETED:
            raise ValueError("only completed responses may contain a report")
        # A completed response without a report carries the raw message in text.
        # D1 validates or corrects it, including an empty or malformed message.
        if self.report and self.report.request_id != self.request_id:
            raise ValueError("report request ID does not match response")
        return self


class Conversation(Versioned):
    conversation_id: Identifier
    url: str | None = None


class ConversationReference(Versioned):
    conversation_id: Identifier | None = None
    url: Annotated[str, Field(pattern=r"^https?://[^\s/]+(?:/[^\s]*)?$")] | None = None

    @model_validator(mode="after")
    def validate_reference(self) -> "ConversationReference":
        if not self.conversation_id and not self.url:
            raise ValueError("provide a conversation ID or URL")
        return self


class Prompt(Versioned):
    request_id: Identifier
    objective_id: Identifier
    milestone_id: Identifier
    text: Text
    task_id: Identifier | None = None
    context_package_id: Identifier | None = None
    outstanding_criterion_ids: tuple[Identifier, ...] = ()
    execution_id: Identifier | None = None
    development_event: bool = False


class SubmissionReceipt(Versioned):
    conversation_id: Identifier
    request_id: Identifier
    certainty: SubmissionCertainty
    provider_submission_id: Identifier | None = None
    failure: ProviderFailure | None = None

    @model_validator(mode="after")
    def validate_certainty(self) -> "SubmissionReceipt":
        if self.failure and self.failure.submission != self.certainty:
            raise ValueError("failure and receipt submission certainty must agree")
        return self


class RequestResolutionStatus(StrEnum):
    COMPLETED = "completed"
    TERMINATED = "terminated"
    PENDING = "pending"
    UNKNOWN = "unknown"


class RequestResolution(Versioned):
    """Independent request recovery. TERMINATED guarantees no further response or execution."""

    conversation_id: Identifier
    request_id: Identifier
    status: RequestResolutionStatus
    response: AgentResponse | None = None

    @model_validator(mode="after")
    def validate_resolution(self):
        if (self.status == RequestResolutionStatus.COMPLETED) != (self.response is not None):
            raise ValueError("Only completed resolutions carry a response")
        if self.response and (
            self.response.conversation_id != self.conversation_id
            or self.response.request_id != self.request_id
            or self.response.status != ResponseStatus.COMPLETED
        ):
            raise ValueError("Recovered response identity or status is invalid")
        return self


class ExecutionStatus(StrEnum):
    NEW = "new"
    RUNNING = "running"
    WAITING = "waiting"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ExecutionState(Versioned):
    execution_id: Identifier
    revision: Annotated[int, Field(ge=0)] = 0
    status: ExecutionStatus = ExecutionStatus.NEW
    conversation_id: Identifier | None = None
    target: GitHubTarget | None = None
    pending_request_id: Identifier | None = None
    pending_prompt: Prompt | None = None
    pending_submission: SubmissionReceipt | None = None
    last_head_sha: CommitSha | None = None
    checkpoint_id: Identifier | None = None
    context_package_id: Identifier | None = None
    updated_at: AwareDatetime

    @model_validator(mode="after")
    def validate_pending(self) -> "ExecutionState":
        if self.pending_prompt and self.pending_prompt.request_id != self.pending_request_id:
            raise ValueError("pending prompt must match execution request")
        if self.pending_submission and (
            self.pending_submission.request_id != self.pending_request_id
            or self.pending_submission.conversation_id != self.conversation_id
        ):
            raise ValueError("pending submission must match execution conversation and request")
        return self


class ResponseReceived(Contract):
    kind: Literal["response.received"] = "response.received"
    response: AgentResponse


class GitHubObserved(Contract):
    kind: Literal["github.observed"] = "github.observed"
    observation: GitHubObservation


class PromptRequested(Contract):
    kind: Literal["prompt.requested"] = "prompt.requested"
    prompt: Prompt


class ExecutionChanged(Contract):
    kind: Literal["execution.changed"] = "execution.changed"
    status: ExecutionStatus


EventPayload = Annotated[
    ResponseReceived | GitHubObserved | PromptRequested | ExecutionChanged,
    Field(discriminator="kind"),
]


class OrchestrationEvent(Versioned):
    event_id: Identifier
    execution_id: Identifier
    sequence: Annotated[int, Field(ge=0)]
    occurred_at: AwareDatetime
    payload: EventPayload
