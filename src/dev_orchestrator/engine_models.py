"""Durable D3 execution models and authorization policy."""

from enum import StrEnum
from typing import Annotated

from pydantic import Field

from .contracts.base_v1 import Contract, Identifier, Versioned
from .contracts.github_v1 import GitHubDependency, GitHubObservation, GitHubTarget
from .contracts.v1 import AgentReport, Blocker, Conversation, Prompt, SubmissionReceipt
from .contracts.verification import GitHubVerification
from .contracts.work_v1 import AcceptanceEvidence, ArchitecturalDecision, RoadmapTask


class AuthorizationPolicy(Contract):
    merge: bool = False
    deploy: bool = False
    destructive: bool = False
    expenditure: bool = False
    scope_changes: bool = False
    post_merge_checks: tuple[Identifier, ...] = ()
    post_merge_workflows: tuple[int, ...] = ()
    criterion_sources: dict[Identifier, tuple[str, ...]] = Field(default_factory=dict)


class RetryPolicy(Contract):
    corrections: Annotated[int, Field(ge=0, le=5)] = 2
    failures: Annotated[int, Field(ge=1, le=20)] = 3
    reconciliation: Annotated[int, Field(ge=1, le=20)] = 3
    no_progress: Annotated[int, Field(ge=2, le=50)] = 4
    lease_seconds: Annotated[int, Field(ge=10)] = 300
    generation_polls: Annotated[int, Field(ge=1, le=10000)] = 120
    observation_max_age_seconds: Annotated[int, Field(ge=1)] = 300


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
    generation_polls: int = 0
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
