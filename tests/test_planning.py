from pathlib import Path

import pytest
from pydantic import ValidationError

from dev_orchestrator.cli import main
from dev_orchestrator.context import make_handoff_prompt
from dev_orchestrator.contracts.roadmap_v1 import ActiveRoadmap, ContextPackage, ExecutionCheckpoint
from dev_orchestrator.contracts.work_v1 import (
    AcceptanceCriterion,
    MilestoneDefinition,
    ProductObjective,
    RoadmapTask,
)
from dev_orchestrator.roadmap import render_roadmap

ROOT = Path(__file__).resolve().parents[1]


def test_roadmap_references_and_generated_view(capsys):
    path = ROOT / "planning/active-roadmap.json"
    roadmap = ActiveRoadmap.model_validate_json(path.read_text(encoding="utf-8"))
    assert [m.milestone_id for m in roadmap.milestones] == [f"D{i}" for i in range(7)]
    assert (ROOT / "docs/roadmap.md").read_text(encoding="utf-8") == render_roadmap(roadmap)
    assert main(["roadmap", str(path)]) == 0
    assert "TextGenHub integration" in capsys.readouterr().out


def test_task_traceability_and_cycles():
    objective = ProductObjective(
        objective_id="O", title="O", outcome="Done", constraints=("Offline",)
    )
    milestone = MilestoneDefinition(
        milestone_id="M",
        objective_id="O",
        title="M",
        acceptance_criteria=(AcceptanceCriterion(criterion_id="C", description="Pass"),),
    )

    def task(task_id, **kwargs):
        return RoadmapTask(
            task_id=task_id,
            objective_id="O",
            milestone_id="M",
            title="T",
            rationale="Deliver outcome",
            criterion_ids=("C",),
            **kwargs,
        )

    base = {"product": "p", "objectives": (objective,), "milestones": (milestone,)}
    assert ActiveRoadmap(**base, tasks=(task("T1"), task("T2", depends_on=("T1",))))
    assert ActiveRoadmap(
        **base, tasks=(task("T2", depends_on=("done",)),), completed_dependency_ids=("done",)
    )
    with pytest.raises(ValidationError, match="cycle"):
        ActiveRoadmap(
            **base, tasks=(task("T1", depends_on=("T2",)), task("T2", depends_on=("T1",)))
        )
    with pytest.raises(ValidationError, match="unknown dependency"):
        ActiveRoadmap(**base, tasks=(task("T1", depends_on=("absent",)),))
    with pytest.raises(ValidationError, match="criterion"):
        ActiveRoadmap(**base, tasks=(task("T1").model_copy(update={"criterion_ids": ("other",)}),))
    with pytest.raises(ValidationError, match="objective"):
        ActiveRoadmap(**base, tasks=(task("T1").model_copy(update={"objective_id": "other"}),))


def test_context_budget_and_handoff(now, target):
    from dev_orchestrator.contracts.github_v1 import PullRequestChecks
    from dev_orchestrator.contracts.v1 import Blocker
    from dev_orchestrator.contracts.work_v1 import ArchitecturalDecision

    checkpoint = ExecutionCheckpoint(
        checkpoint_id="cp",
        execution_id="run",
        roadmap_revision=3,
        state_revision=4,
        created_at=now,
        summary="D0 done",
        current_milestones=(MilestoneDefinition(milestone_id="D1", objective_id="O1", title="D1"),),
        unresolved_criteria=(AcceptanceCriterion(criterion_id="C", description="Pass"),),
        decisions=(ArchitecturalDecision(decision_id="A", decision="Async", rationale="Polling"),),
        active_blockers=(Blocker(blocker_id="B", description="CI"),),
        pending_dependencies=(PullRequestChecks(target=target),),
    )
    values = {"package_id": "pkg", "execution_id": "run", "checkpoint": checkpoint}
    package = ContextPackage(**values, max_bytes=8192, instructions="Resume")
    prompt = make_handoff_prompt("r", package, "Resume", objective_id="O1", milestone_id="D1")
    assert prompt.context_package_id == "pkg"
    assert '"checkpoint_id":"cp"' in prompt.text
    with pytest.raises(ValidationError, match="budget"):
        ContextPackage(**values, max_bytes=10)
    with pytest.raises(ValidationError, match="different execution"):
        ContextPackage(**{**values, "execution_id": "other"}, max_bytes=8192)
