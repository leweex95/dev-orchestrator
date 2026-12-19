"""Version 1 planning, history and bounded handoff contracts."""

from typing import Annotated

from pydantic import AwareDatetime, Field, model_validator

from .base_v1 import Identifier, Text, Versioned
from .github_v1 import GitHubDependency, RepositorySnapshot
from .v1 import Blocker
from .work_v1 import (
    AcceptanceCriterion,
    AcceptanceEvidence,
    ArchitecturalDecision,
    MilestoneDefinition,
    ProductObjective,
    RoadmapTask,
)


class ActiveRoadmap(Versioned):
    """Current planning state. Completed work is archived in development records."""

    product: Identifier
    revision: Annotated[int, Field(ge=0)] = 0
    objectives: tuple[ProductObjective, ...] = ()
    milestones: tuple[MilestoneDefinition, ...] = ()
    tasks: tuple[RoadmapTask, ...] = ()
    completed_dependency_ids: tuple[Identifier, ...] = ()

    @model_validator(mode="after")
    def validate_references(self) -> "ActiveRoadmap":
        objectives = {item.objective_id: item for item in self.objectives}
        milestones = {item.milestone_id: item for item in self.milestones}
        tasks = {item.task_id: item for item in self.tasks}
        if (len(objectives), len(milestones), len(tasks)) != (
            len(self.objectives),
            len(self.milestones),
            len(self.tasks),
        ):
            raise ValueError("roadmap IDs must be unique within each collection")
        criteria = [c.criterion_id for m in self.milestones for c in m.acceptance_criteria]
        if len(set(criteria)) != len(criteria):
            raise ValueError("criterion IDs must be unique across milestones")
        if any(m.objective_id not in objectives for m in self.milestones):
            raise ValueError("milestone references an unknown objective")
        completed = set(self.completed_dependency_ids)
        if completed & tasks.keys():
            raise ValueError("completed dependencies cannot be active tasks")
        for task in self.tasks:
            milestone = milestones.get(task.milestone_id)
            if not milestone or milestone.objective_id != task.objective_id:
                raise ValueError("task objective and milestone must match")
            allowed = {c.criterion_id for c in milestone.acceptance_criteria}
            if not set(task.criterion_ids) <= allowed:
                raise ValueError("task references a criterion outside its milestone")
            if not set(task.depends_on) <= tasks.keys() | completed:
                raise ValueError("task references an unknown dependency")
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(task_id: str) -> None:
            if task_id in visiting:
                raise ValueError("task dependency cycle")
            if task_id in visited or task_id not in tasks:
                return
            visiting.add(task_id)
            for dependency in tasks[task_id].depends_on:
                visit(dependency)
            visiting.remove(task_id)
            visited.add(task_id)

        for task_id in tasks:
            visit(task_id)
        return self


class ExecutionCheckpoint(Versioned):
    checkpoint_id: Identifier
    execution_id: Identifier
    roadmap_revision: Annotated[int, Field(ge=0)]
    state_revision: Annotated[int, Field(ge=0)]
    created_at: AwareDatetime
    summary: Text
    current_milestones: tuple[MilestoneDefinition, ...] = ()
    unresolved_criteria: tuple[AcceptanceCriterion, ...] = ()
    decisions: tuple[ArchitecturalDecision, ...] = ()
    active_blockers: tuple[Blocker, ...] = ()
    pending_dependencies: tuple[GitHubDependency, ...] = ()
    completed_task_ids: tuple[Identifier, ...] = ()
    evidence_ids: tuple[Identifier, ...] = ()
    next_task_ids: tuple[Identifier, ...] = ()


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
    """Bounded handoff. The checkpoint carries decisions and outstanding obligations."""

    package_id: Identifier
    execution_id: Identifier
    checkpoint: ExecutionCheckpoint
    max_bytes: Annotated[int, Field(gt=0)]
    objectives: tuple[ProductObjective, ...] = ()
    original_objectives: tuple[ProductObjective, ...] = ()
    milestones: tuple[MilestoneDefinition, ...] = ()
    tasks: tuple[RoadmapTask, ...] = ()
    completed_dependency_ids: tuple[Identifier, ...] = ()
    instructions: str = ""
    roadmap_reference: str | None = None
    evidence_references: tuple[Identifier, ...] = ()
    verified_evidence: tuple[AcceptanceEvidence, ...] = ()
    repository_snapshots: tuple[RepositorySnapshot, ...] = ()
    handover_request_id: Identifier | None = None

    @model_validator(mode="after")
    def validate_budget(self) -> "ContextPackage":
        if self.checkpoint.execution_id != self.execution_id:
            raise ValueError("checkpoint belongs to a different execution")
        if len(self.model_dump_json().encode("utf-8")) > self.max_bytes:
            raise ValueError("context package exceeds its byte budget")
        return self
