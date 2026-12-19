from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from dev_orchestrator.cli import main
from dev_orchestrator.context import make_handoff_prompt
from dev_orchestrator.contracts.roadmap_v1 import (
    ActiveRoadmap,
    ContextPackage,
    ExecutionCheckpoint,
    MilestoneDefinition,
    ProductObjective,
    RoadmapTask,
)
from dev_orchestrator.roadmap import render_roadmap

ROOT = Path(__file__).resolve().parents[1]


def test_roadmap_references_and_rendering(capsys):
    path = ROOT / "examples/roadmap.json"
    roadmap = ActiveRoadmap.model_validate_json(path.read_text(encoding="utf-8"))
    assert "D1-1" in render_roadmap(roadmap)
    assert main(["roadmap", str(path)]) == 0
    assert "Conversational adapter" in capsys.readouterr().out
    with pytest.raises(ValidationError):
        ActiveRoadmap(
            product="p", tasks=(RoadmapTask(task_id="t", milestone_id="missing", title="T"),)
        )
    objective = ProductObjective(objective_id="o", title="O", outcome="Done")
    with pytest.raises(ValidationError):
        ActiveRoadmap(product="p", objectives=(objective, objective))
    with pytest.raises(ValidationError):
        ActiveRoadmap(
            product="p",
            milestones=(MilestoneDefinition(milestone_id="m", objective_id="missing", title="M"),),
        )


def test_context_budget_and_handoff():
    checkpoint = ExecutionCheckpoint(
        checkpoint_id="cp",
        execution_id="run",
        roadmap_revision=3,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        summary="D0 done",
    )
    values = {"package_id": "pkg", "execution_id": "run", "checkpoint": checkpoint}
    package = ContextPackage(**values, max_bytes=4096, instructions="Continue")
    prompt = make_handoff_prompt("r", package, "Resume")
    assert prompt.context_package_id == "pkg"
    assert '"checkpoint_id":"cp"' in prompt.text
    with pytest.raises(ValidationError):
        ContextPackage(**values, max_bytes=10)
    with pytest.raises(ValidationError):
        ContextPackage(**{**values, "execution_id": "other"}, max_bytes=4096)


def test_checked_in_roadmap_is_generated():
    source = ROOT / "planning/active-roadmap.json"
    roadmap = ActiveRoadmap.model_validate_json(source.read_text(encoding="utf-8"))
    assert (ROOT / "docs/roadmap.md").read_text(encoding="utf-8") == render_roadmap(roadmap)
