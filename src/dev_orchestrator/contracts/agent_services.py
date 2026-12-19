"""D1 service boundaries used by the coordinator."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from .roadmap_v1 import ContextPackage
from .v1 import AgentResponse, Prompt
from .verification import GitHubVerification
from .work_v1 import RoadmapTask


class EventKind(StrEnum):
    INITIAL = "initial"
    STRATEGIC_REASSESSMENT = "strategic_reassessment"
    CI_FAILED = "ci_failed"
    CI_SUCCEEDED = "ci_succeeded"
    PR_MERGED = "pr_merged"
    POST_MERGE_SUCCEEDED = "post_merge_succeeded"
    POST_MERGE_FAILED = "post_merge_failed"
    WORKFLOW_CANCELLED = "workflow_cancelled"
    WORKFLOW_TIMED_OUT = "workflow_timed_out"
    DEPENDENCY_DEADLINE = "dependency_deadline"
    MALFORMED_RESPONSE = "malformed_response"
    BLOCKER_RESOLVED = "blocker_resolved"
    MILESTONE_AUDIT = "milestone_audit"
    ROLLOVER = "rollover"


@dataclass(frozen=True)
class PromptEvent:
    kind: EventKind
    verification: GitHubVerification | None = None
    detail: str = ""


@dataclass(frozen=True)
class ValidationAttempt:
    response: AgentResponse | None = None
    correction: Prompt | None = None
    error: str | None = None


class ResponseValidator(Protocol):
    def validate(self, message: str, *, conversation_id: str, prompt: Prompt) -> AgentResponse:
        """Validate the footer and match request, objective and milestone references."""
        ...

    def correction(
        self, prompt: Prompt, *, request_id: str, attempt: int, error: str
    ) -> Prompt | None:
        """Prepare a response-only correction, or return None when the budget is exhausted."""
        ...

    def validate_or_correct(
        self,
        message: str,
        *,
        conversation_id: str,
        prompt: Prompt,
        correction_request_id: str,
        attempt: int,
    ) -> ValidationAttempt:
        """Validate once and return a bounded correction on failure."""
        ...


class PromptGenerator(Protocol):
    def generate(
        self,
        context: ContextPackage,
        *,
        request_id: str,
        task_id: str | None = None,
        event: PromptEvent | None = None,
    ) -> Prompt:
        """Generate a correlated, event-specific prompt with bounded context."""
        ...


class StrategicPrioritizer(Protocol):
    def prioritize(self, context: ContextPackage) -> tuple[RoadmapTask, ...]:
        """Return ordered tasks with stable IDs, rationale and criterion references."""
        ...
