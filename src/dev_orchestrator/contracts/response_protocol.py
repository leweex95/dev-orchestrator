"""Shared wire format and correlation checks for development response footers."""

import json

from .v1 import AgentReport, AgentResponse, Prompt, ResponseStatus

OPEN = "```orchestrator-response-v1"
CLOSE = "```"

# D1 includes these instructions in every generated development prompt.
RESPONSE_INSTRUCTIONS = """End every development response with exactly one fenced
orchestrator-response-v1 block containing a JSON object. Place no text after the fence.
Copy request_id, objective_id and milestone_id from the prompt. Include schema_version
"1.0", state (waiting_for_dependencies, ready_for_next_task, human_blocked,
milestone_complete or failed), next_action (continue, wait, complete, blocked or
rollover), summary and rationale. Include completed_work and evidence for work done,
pull_requests with repository, number and URL, github_dependencies with typed selectors
(pr_checks, workflow_run, workflow_job, post_merge), and outcome_actions for success,
failure, cancelled and timed_out when monitoring is needed. Include blockers for human
decisions, milestone_completion_claim for completion claims, and context_update with a
compact progress_summary. Use next_tasks with stable task_id, objective_id, milestone_id,
title, priority, rationale, criterion_ids, deliverable, expected_contribution,
acceptance_checks, blocker_removal and effort. Reference only outstanding criteria.
Follow the agent-report v1 schema.
Example:
```orchestrator-response-v1
{"schema_version":"1.0","request_id":"r1","objective_id":"O1","milestone_id":"D1",
 "state":"ready_for_next_task","next_action":"continue","summary":"Run tests",
 "rationale":"Verify the adapter","next_tasks":[{"task_id":"T1","objective_id":"O1",
 "milestone_id":"D1","title":"Verify adapter","priority":"high","rationale":"Prove C1",
 "criterion_ids":["C1"],"deliverable":"Passing adapter tests",
 "expected_contribution":"Reliable transport",
 "acceptance_checks":["Tests pass"],
 "blocker_removal":"Unblocks integration","effort":"small"}]}
```
"""


def format_agent_message(text: str, report: AgentReport) -> str:
    body = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    return f"{text.rstrip()}\n\n{OPEN}\n{body}\n{CLOSE}"


def parse_agent_message(message: str) -> tuple[str, AgentReport]:
    """Parse a single final footer and require an explicit wire version."""
    lines = message.rstrip().splitlines()
    starts = [index for index, line in enumerate(lines) if line == OPEN]
    if len(starts) != 1 or not lines or lines[-1] != CLOSE:
        raise ValueError("response must end with one orchestrator-response-v1 block")
    start = starts[0]
    body = "\n".join(lines[start + 1 : -1])

    def unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        raise ValueError(f"invalid JSON constant: {value}")

    data = json.loads(body, object_pairs_hook=unique_keys, parse_constant=reject_constant)
    if not isinstance(data, dict) or data.get("schema_version") != "1.0":
        raise ValueError("footer must explicitly declare schema_version 1.0")
    if "state" not in data:
        raise ValueError("footer must explicitly declare state")
    report = AgentReport.model_validate_json(body)
    return "\n".join(lines[:start]).rstrip(), report


def validate_agent_message(message: str, *, conversation_id: str, prompt: Prompt) -> AgentResponse:
    """Validate a completed response against the submitted prompt."""
    text, report = parse_agent_message(message)
    if (report.request_id, report.objective_id, report.milestone_id) != (
        prompt.request_id,
        prompt.objective_id,
        prompt.milestone_id,
    ):
        raise ValueError("response correlation does not match prompt")
    return AgentResponse(
        conversation_id=conversation_id,
        request_id=prompt.request_id,
        status=ResponseStatus.COMPLETED,
        text=text,
        report=report,
    )
