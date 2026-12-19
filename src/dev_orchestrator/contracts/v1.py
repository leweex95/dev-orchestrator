"""Version 1 public wire contracts. Breaking changes require a new version."""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

Version = Literal["1.0"]
Identifier = Annotated[str, Field(min_length=1, max_length=256)]
Repository = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")]
CommitSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Text = Annotated[str, Field(min_length=1)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Versioned(Contract):
    schema_version: Version = "1.0"


class GitHubTarget(Contract):
    repository: Repository
    pull_request: Annotated[int, Field(gt=0)]


class GitHubDependency(Contract):
    target: GitHubTarget
    head_sha: CommitSha | None = None
    required_checks: tuple[Identifier, ...] = ()


class Priority(StrEnum):
    HIGH = "high"
    NORMAL = "normal"
    LOW = "low"


class NextAction(StrEnum):
    CONTINUE = "continue"
    WAIT = "wait"
    COMPLETE = "complete"
    BLOCKED = "blocked"


class AcceptanceCriterion(Contract):
    criterion_id: Identifier
    description: Text


class Blocker(Contract):
    blocker_id: Identifier
    description: Text
    dependency: GitHubDependency | None = None


class AgentReport(Versioned):
    """Structured footer required on completed development responses."""

    next_action: NextAction
    summary: Text
    priority: Priority = Priority.NORMAL
    strategic_priorities: tuple[Text, ...] = ()
    next_steps: tuple[Text, ...] = ()
    github_dependencies: tuple[GitHubDependency, ...] = ()
    acceptance_criteria: tuple[AcceptanceCriterion, ...] = ()
    blockers: tuple[Blocker, ...] = ()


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
    error: str | None = None

    def model_post_init(self, context: object) -> None:
        if self.status == ResponseStatus.FAILED and not self.error:
            raise ValueError("failed responses require an error")
        if self.status != ResponseStatus.FAILED and self.error is not None:
            raise ValueError("only failed responses may contain an error")
        if self.status == ResponseStatus.COMPLETED and self.report is None:
            raise ValueError("completed responses require a report")
        if self.status != ResponseStatus.COMPLETED and self.report is not None:
            raise ValueError("only completed responses may contain a report")


class Conversation(Versioned):
    conversation_id: Identifier


class Prompt(Versioned):
    request_id: Identifier
    text: Text
    context_package_id: Identifier | None = None


class CheckStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILURE = "failure"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    NEUTRAL = "neutral"
    UNKNOWN = "unknown"


class Check(Contract):
    name: Identifier
    status: CheckStatus
    url: str | None = None


class GitHubSnapshot(Versioned):
    target: GitHubTarget
    head_sha: CommitSha
    observed_at: AwareDatetime
    checks: tuple[Check, ...] = ()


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
    last_head_sha: CommitSha | None = None
    checkpoint_id: Identifier | None = None
    context_package_id: Identifier | None = None
    updated_at: AwareDatetime


class ResponseReceived(Contract):
    kind: Literal["response.received"] = "response.received"
    response: AgentResponse


class GitHubObserved(Contract):
    kind: Literal["github.observed"] = "github.observed"
    snapshot: GitHubSnapshot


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


def utc_now() -> datetime:
    """Return an aware UTC timestamp for adapters."""
    return datetime.now(UTC)
