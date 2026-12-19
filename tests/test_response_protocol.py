import pytest
from pydantic import ValidationError

from dev_orchestrator.contracts.github_v1 import PostMergeValidation, PullRequestChecks, WorkflowRun
from dev_orchestrator.contracts.response_protocol import (
    format_agent_message,
    parse_agent_message,
    validate_agent_message,
)
from dev_orchestrator.contracts.v1 import (
    AgentReport,
    AgentState,
    Blocker,
    ContextUpdate,
    NextAction,
)
from dev_orchestrator.contracts.work_v1 import ArchitecturalDecision, Priority, RoadmapTask


def test_structured_footer_round_trip(prompt, target):
    task = RoadmapTask(
        task_id="T1",
        objective_id="O1",
        milestone_id="D1",
        title="Test",
        priority=Priority.HIGH,
        rationale="Protect recovery",
        criterion_ids=("C1",),
    )
    report = AgentReport(
        schema_version="1.0",
        state=AgentState.WAITING,
        request_id="r1",
        objective_id="O1",
        milestone_id="D1",
        next_action=NextAction.WAIT,
        summary="Await CI",
        rationale="Verify the change",
        next_tasks=(task,),
        github_dependencies=(
            PullRequestChecks(target=target, required_checks=("test",)),
            WorkflowRun(repository="owner/repo", run_id=4),
            PostMergeValidation(target=target),
        ),
        blockers=(Blocker(blocker_id="B1", description="CI pending"),),
        context_update=ContextUpdate(
            progress_summary="Adapter ready",
            decisions=(
                ArchitecturalDecision(decision_id="A1", decision="Use async", rationale="Polling"),
            ),
        ),
    )
    message = format_agent_message("Work summary", report)
    assert parse_agent_message(message) == ("Work summary", report)
    assert validate_agent_message(message, conversation_id="c", prompt=prompt).report == report
    with pytest.raises(ValueError, match="correlation"):
        validate_agent_message(
            message, conversation_id="c", prompt=prompt.model_copy(update={"request_id": "r2"})
        )


@pytest.mark.parametrize(
    "message",
    [
        "No footer",
        "```orchestrator-response-v1\n{}\n```\ntrailing",
        '```orchestrator-response-v1\n{"schema_version":"2.0"}\n```',
        '```orchestrator-response-v1\n{"next_action":"continue"}\n```',
        "```orchestrator-response-v1\nnot json\n```",
        "```orchestrator-response-v1\n```\n```orchestrator-response-v1\n{}\n```",
    ],
)
def test_reject_invalid_footer(message):
    with pytest.raises((ValueError, ValidationError)):
        parse_agent_message(message)
