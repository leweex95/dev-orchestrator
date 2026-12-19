"""Render human-readable views from active structured roadmap state."""

from .contracts.roadmap_v1 import ActiveRoadmap


def render_roadmap(roadmap: ActiveRoadmap) -> str:
    lines = [
        f"# Roadmap: {roadmap.product}",
        "",
        "Generated from structured roadmap state. Edit the source and regenerate this view.",
        "",
        f"Revision: {roadmap.revision}",
        "",
    ]
    for objective in roadmap.objectives:
        lines.extend([f"## {objective.title}", "", objective.outcome, ""])
        for milestone in roadmap.milestones:
            if milestone.objective_id != objective.objective_id:
                continue
            lines.extend([f"### {milestone.milestone_id} \u2014 {milestone.title}", ""])
            for criterion in milestone.acceptance_criteria:
                lines.append(f"- Acceptance {criterion.criterion_id}: {criterion.description}")
            for task in roadmap.tasks:
                if task.milestone_id == milestone.milestone_id:
                    lines.append(f"- [{task.status.value}] {task.task_id}: {task.title}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"
