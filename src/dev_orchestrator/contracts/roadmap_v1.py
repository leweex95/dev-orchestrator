"""Version 1 product planning, history and context contracts."""

from enum import StrEnum
from typing import Annotated

from pydantic import AwareDatetime, Field, model_validator

from .v1 import (
    AcceptanceCriterion,
    CommitSha,
    Contract,
    Identifier,
    Text,
    Versioned,
)


class ProductObjective(Contract):
    objective_id: Identifier
    title: Text
    outcome: Text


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
    milestone_id: Identifier
    title: Text
    status: TaskStatus = TaskStatus.TODO
    acceptance_criteria: tuple[AcceptanceCriterion, ...] = ()


class ActiveRoadmap(Versioned):
    """Current planning state. Completed work is archived in development records."""

    product: Identifier
    revision: Annotated[int, Field(ge=0)] = 0
    objectives: tuple[ProductObjective, ...] = ()
    milestones: tuple[MilestoneDefinition, ...] = ()
    tasks: tuple[RoadmapTask, ...] = ()

    @model_validator(mode="after")
    def validate_references(self) -> "ActiveRoadmap":
        objectives = {item.objective_id for item in self.objectives}
        milestones = {item.milestone_id for item in self.milestones}
        tasks = {item.task_id for item in self.tasks}
        if (len(objectives), len(milestones), len(tasks)) != (
            len(self.objectives),
            len(self.milestones),
            len(self.tasks),
        ):
            raise ValueError("roadmap IDs must be unique within each collection")
        if any(item.objective_id not in objectives for item in self.milestones):
            raise ValueError("milestone references an unknown objective")
        if any(item.milestone_id not in milestones for item in self.tasks):
            raise ValueError("task references an unknown milestone")
        return self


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


class ExecutionCheckpoint(Versioned):
    checkpoint_id: Identifier
    execution_id: Identifier
    roadmap_revision: Annotated[int, Field(ge=0)]
    state_revision: Annotated[int, Field(ge=0)] = 0
    created_at: AwareDatetime
    summary: Text
    completed_task_ids: tuple[Identifier, ...] = ()
    evidence_ids: tuple[Identifier, ...] = ()
    next_steps: tuple[Text, ...] = ()


class DevelopmentRecord(Versioned):
    """Append-only historical entry, stored separately from the active roadmap."""

    record_id: Identifier
    execution_id: Identifier
    recorded_at: AwareDatetime
    summary: Text
    task_ids: tuple[Identifier, ...] = ()
    evidence_ids: tuple[Identifier, ...] = ()
    checkpoint_id: Identifier | None = None


class ContextPackage(Versioned):
    """Bounded handoff for a new conversation. Budget covers UTF-8 JSON bytes."""

    package_id: Identifier
    execution_id: Identifier
    checkpoint: ExecutionCheckpoint
    max_bytes: Annotated[int, Field(gt=0)]
    objectives: tuple[ProductObjective, ...] = ()
    tasks: tuple[RoadmapTask, ...] = ()
    instructions: str = ""

    @model_validator(mode="after")
    def validate_budget(self) -> "ContextPackage":
        if self.checkpoint.execution_id != self.execution_id:
            raise ValueError("checkpoint belongs to a different execution")
        if len(self.model_dump_json().encode("utf-8")) > self.max_bytes:
            raise ValueError("context package exceeds its byte budget")
        return self
