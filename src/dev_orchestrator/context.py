"""Build bounded handovers from authoritative planning state."""

import hashlib

from .contracts.github_v1 import RepositorySnapshot
from .contracts.response_protocol import RESPONSE_INSTRUCTIONS
from .contracts.roadmap_v1 import ActiveRoadmap, ContextPackage, ExecutionCheckpoint
from .contracts.v1 import Prompt
from .contracts.work_v1 import AcceptanceEvidence, ProductObjective


def build_handover(
    roadmap: ActiveRoadmap,
    checkpoint: ExecutionCheckpoint,
    *,
    package_id: str,
    request_id: str,
    max_bytes: int,
    operating_instructions: str = "",
    evidence: tuple[AcceptanceEvidence, ...] = (),
    snapshots: tuple[RepositorySnapshot, ...] = (),
    original_objectives: tuple[ProductObjective, ...] = (),
) -> ContextPackage:
    """Include all current obligations. Refuse an undersized budget without losing data."""
    milestone = next(iter(checkpoint.current_milestones), None)
    if not milestone or checkpoint.roadmap_revision != roadmap.revision:
        raise ValueError("Handover requires a current milestone and roadmap revision")
    selected = {t.task_id for t in roadmap.tasks if t.milestone_id == milestone.milestone_id}
    by_id = {t.task_id: t for t in roadmap.tasks}
    pending = list(selected)
    while pending:
        for dependency in by_id[pending.pop()].depends_on:
            if dependency in by_id and dependency not in selected:
                selected.add(dependency)
                pending.append(dependency)
    tasks = tuple(
        sorted(
            (by_id[task_id] for task_id in selected),
            key=lambda t: ({"high": 0, "normal": 1, "low": 2}[t.priority.value], t.task_id),
        )
    )
    referenced = {d for t in tasks for d in t.depends_on}
    milestone_ids = {t.milestone_id for t in tasks} | {milestone.milestone_id}
    milestones = tuple(m for m in roadmap.milestones if m.milestone_id in milestone_ids)
    criteria = {c.criterion_id for m in milestones for c in m.acceptance_criteria}
    relevant = tuple(
        sorted(
            (e for e in evidence if e.criterion_id in criteria),
            key=lambda e: (e.observed_at, e.evidence_id),
        )[-10:]
    )
    digest = hashlib.sha256(roadmap.model_dump_json().encode()).hexdigest()
    compact = checkpoint.model_copy(
        update={
            "completed_task_ids": (),
            "evidence_ids": checkpoint.evidence_ids[-10:],
        }
    )
    return ContextPackage(
        package_id=package_id,
        execution_id=checkpoint.execution_id,
        checkpoint=compact,
        max_bytes=max_bytes,
        objectives=roadmap.objectives,
        original_objectives=original_objectives or roadmap.objectives,
        milestones=milestones,
        tasks=tasks,
        completed_dependency_ids=tuple(sorted(referenced & set(roadmap.completed_dependency_ids))),
        roadmap_reference=f"{roadmap.product}@{roadmap.revision}:sha256:{digest}",
        evidence_references=tuple(e.evidence_id for e in relevant) or compact.evidence_ids,
        verified_evidence=relevant,
        repository_snapshots=snapshots,
        handover_request_id=request_id,
        instructions=(
            "Continue from verified state. Preserve task priorities and outstanding criteria. "
            "Inspect current GitHub state before making changes. Do not replay an interrupted "
            "request. The durable roadmap and checkpoint are authoritative. "
            + operating_instructions
        ),
    )


def make_handoff_prompt(
    request_id: str,
    package: ContextPackage,
    instruction: str,
    *,
    objective_id: str,
    milestone_id: str,
) -> Prompt:
    """Include the full package so the new conversation can recover its context."""
    return Prompt(
        request_id=request_id,
        objective_id=objective_id,
        milestone_id=milestone_id,
        context_package_id=package.package_id,
        text=(
            f"{instruction}\n\n{RESPONSE_INSTRUCTIONS}"
            f"\nDevelopment context package (JSON):\n{package.model_dump_json()}"
        ),
    )
