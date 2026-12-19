import pytest
from pydantic import ValidationError

from dev_orchestrator.contracts.response_protocol import format_agent_message, parse_agent_message
from dev_orchestrator.contracts.v1 import (
    AcceptanceCriterion,
    AgentReport,
    Blocker,
    GitHubDependency,
    GitHubTarget,
    NextAction,
    Priority,
)


def test_footer_round_trip():
    report = AgentReport(
        next_action=NextAction.WAIT,
        summary="Await CI",
        priority=Priority.HIGH,
        strategic_priorities=("Ship D1",),
        next_steps=("Inspect CI",),
        github_dependencies=(
            GitHubDependency(target=GitHubTarget(repository="a/b", pull_request=1)),
        ),
        acceptance_criteria=(AcceptanceCriterion(criterion_id="a", description="Tests pass"),),
        blockers=(Blocker(blocker_id="b", description="CI pending"),),
    )
    message = format_agent_message("Work summary", report)
    assert parse_agent_message(message) == ("Work summary", report)


@pytest.mark.parametrize(
    "message",
    [
        "No footer",
        "```orchestrator-response-v1\n{}\n```\ntrailing",
        '```orchestrator-response-v1\n{"schema_version":"2.0"}\n```',
        "```orchestrator-response-v1\nnot json\n```",
        "```orchestrator-response-v1\n```\n```orchestrator-response-v1\n{}\n```",
    ],
)
def test_reject_invalid_footer(message):
    with pytest.raises((ValueError, ValidationError)):
        parse_agent_message(message)


def test_footer_requires_explicit_version():
    with pytest.raises(ValueError):
        parse_agent_message(
            '```orchestrator-response-v1\n{"next_action":"continue","summary":"x"}\n```'
        )
