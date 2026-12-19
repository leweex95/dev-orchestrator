"""Shared planning primitives used by responses and roadmaps."""

from enum import StrEnum

from pydantic import AwareDatetime

from .base_v1 import CommitSha, Contract, Identifier, Text, Versioned


class Priority(StrEnum):
    HIGH = "high"
    NORMAL = "normal"
    LOW = "low"


class AcceptanceCriterion(Contract):
    criterion_id: Identifier
    description: Text


class ProductObjective(Contract):
    objective_id: Identifier
    title: Text
    outcome: Text
    constraints: tuple[Text, ...] = ()


class MilestoneDefinition(Contract):
    milestone_id: Identifier
    objective_id: Identifier
    title: Text
    acceptance_criteria: tuple[AcceptanceCriterion, ...] = ()


class TaskStatus(StrEnum):
    TODO = "todo"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"


class RoadmapTask(Contract):
    task_id: Identifier
    objective_id: Identifier
    milestone_id: Identifier
    title: Text
    status: TaskStatus = TaskStatus.TODO
    priority: Priority = Priority.NORMAL
    rationale: Text
    depends_on: tuple[Identifier, ...] = ()
    criterion_ids: tuple[Identifier, ...] = ()
    deliverable: Text | None = None
    expected_contribution: Text | None = None
    acceptance_checks: tuple[Text, ...] = ()
    blocker_removal: Text | None = None
    effort: Text | None = None


class EvidenceResult(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    INCONCLUSIVE = "inconclusive"


class AcceptanceEvidence(Versioned):
    evidence_id: Identifier
    criterion_id: Identifier
    source: Text
    result: EvidenceResult
    observed_at: AwareDatetime
    head_sha: CommitSha | None = None


class CompletedWork(Contract):
    task_id: Identifier
    summary: Text
    criterion_ids: tuple[Identifier, ...] = ()
    evidence_ids: tuple[Identifier, ...] = ()


class ArchitecturalDecision(Contract):
    decision_id: Identifier
    decision: Text
    rationale: Text
