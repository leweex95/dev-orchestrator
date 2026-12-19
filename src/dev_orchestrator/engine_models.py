"""Durable D3 execution models and authorization policy."""

from enum import StrEnum
from typing import Annotated

from pydantic import AwareDatetime, Field, model_validator

from .contracts.base_v1 import Contract, Identifier, PositiveId, Repository, Versioned
from .contracts.github_v1 import GitHubDependency, GitHubObservation, GitHubTarget
from .contracts.roadmap_v1 import ContextPackage
from .contracts.v1 import (
    AgentReport,
    Blocker,
    Conversation,
    ConversationReference,
    Prompt,
    SubmissionReceipt,
)
from .contracts.verification import GitHubVerification
from .contracts.work_v1 import AcceptanceEvidence, ArchitecturalDecision, RoadmapTask


class EvidenceRule(Contract):
    repositories: tuple[Repository, ...]
    workflow_ids: tuple[PositiveId, ...] = ()
    checks: tuple[Identifier, ...] = ()

    @model_validator(mode="after")
    def require_scope(self):
        if not self.repositories or not (self.workflow_ids or self.checks):
            raise ValueError("Evidence rules require repositories and workflows or checks")
        return self


class AuthorizationPolicy(Contract):
    merge: bool = False
    deploy: bool = False
    destructive: bool = False
    expenditure: bool = False
    scope_changes: bool = False
    post_merge_checks: tuple[Identifier, ...] = ()
    post_merge_workflows: tuple[int, ...] = ()
    evidence_rules: dict[Identifier, EvidenceRule] = Field(default_factory=dict)
    rollover_repositories: tuple[Repository, ...] = ()
    legacy_criterion_sources: dict[Identifier, tuple[str, ...]] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def retain_legacy_sources(cls, value):
        if isinstance(value, dict) and "criterion_sources" in value:
            value = dict(value)
            value["legacy_criterion_sources"] = value.pop("criterion_sources")
        return value


class RetryPolicy(Contract):
    corrections: Annotated[int, Field(ge=0, le=5)] = 2
    failures: Annotated[int, Field(ge=1, le=20)] = 3
    reconciliation: Annotated[int, Field(ge=1, le=20)] = 3
    no_progress: Annotated[int, Field(ge=2, le=50)] = 4
    lease_seconds: Annotated[int, Field(ge=10)] = 300
    generation_timeout_seconds: Annotated[int, Field(ge=1)] = 7200
    github_timeout_seconds: Annotated[int, Field(ge=1)] = 3600
    retry_initial_seconds: Annotated[float, Field(ge=0)] = 2
    retry_max_seconds: Annotated[float, Field(ge=0)] = 60
    transport_timeout_seconds: Annotated[float, Field(gt=0)] = 60
    observation_max_age_seconds: Annotated[int, Field(ge=1)] = 300
    generation_polls: Annotated[int | None, Field(exclude=True)] = None

    @model_validator(mode="after")
    def validate_delay(self):
        if self.retry_max_seconds < self.retry_initial_seconds:
            raise ValueError("Maximum retry delay must cover the initial delay")
        return self


class Phase(StrEnum):
    READY = "ready"
    SUBMITTING = "submitting"
    GENERATING = "generating"
    MONITORING = "monitoring"
    COMPLETE = "complete"


class Control(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    STOPPED = "stopped"


class RolloverStage(StrEnum):
    REQUESTED = "requested"
    OPENING = "opening"
    HANDOVER = "handover"
    COMPLETE = "complete"
    ABORTED = "aborted"


class Rollover(Contract):
    predecessor: Conversation
    generation: Annotated[int, Field(ge=1)]
    reason: str
    stage: RolloverStage = RolloverStage.REQUESTED
    successor: Conversation | None = None
    package: ContextPackage | None = None
    request_id: Identifier | None = None
    interrupted_request_id: Identifier | None = None
    verification_deadline: AwareDatetime | None = None


class DependencyResult(Contract):
    dependency: GitHubDependency
    observation: GitHubObservation
    verification: GitHubVerification


class EngineState(Versioned):
    execution_id: Identifier
    product: Identifier
    revision: Annotated[int, Field(ge=0)] = 0
    phase: Phase = Phase.READY
    control: Control = Control.ACTIVE
    policy: AuthorizationPolicy
    retries: RetryPolicy
    conversation: Conversation | None = None
    conversation_generation: int = 0
    prompt: Prompt | None = None
    receipt: SubmissionReceipt | None = None
    report: AgentReport | None = None
    dependencies: tuple[GitHubDependency, ...] = ()
    results: tuple[DependencyResult, ...] = ()
    next_event: str = "strategic_reassessment"
    event_detail: str = ""
    event_verification: GitHubVerification | None = None
    task_id: Identifier | None = None
    sequence: int = 0
    corrections: int = 0
    failures: int = 0
    github_failures: int = 0
    reconciliations: int = 0
    submission_attempts: int = 0
    generation_polls: int = 0
    generation_deadline: AwareDatetime | None = None
    dependency_deadlines: dict[str, AwareDatetime] = Field(default_factory=dict)
    retry_at: AwareDatetime | None = None
    attachment: ConversationReference | None = None
    stagnant_cycles: int = 0
    reassessed_stagnation: bool = False
    diagnostic: str = ""
    checkpoint_id: Identifier | None = None
    candidate_evidence: tuple[AcceptanceEvidence, ...] = ()
    decisions: tuple[ArchitecturalDecision, ...] = ()
    progress_summary: str = ""
    proposed_tasks: tuple[RoadmapTask, ...] = ()
    blockers: tuple[Blocker, ...] = ()
    merged_targets: tuple[GitHubTarget, ...] = ()

    observation_signatures: tuple[str, ...] = ()
    followups: tuple[GitHubVerification, ...] = ()
    deferred_dependencies: tuple[GitHubDependency, ...] = ()
    rollover: Rollover | None = None
    rollover_failures: int = 0
