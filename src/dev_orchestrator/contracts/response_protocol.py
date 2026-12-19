"""Shared wire format and correlation checks for development response footers."""

import json

from .v1 import AgentReport, AgentResponse, Prompt, ResponseStatus

OPEN = "```orchestrator-response-v1"
CLOSE = "```"

# D1 includes these instructions in every generated development prompt.
RESPONSE_INSTRUCTIONS = """End every development response with exactly one fenced
orchestrator-response-v1 block containing a JSON object. Copy request_id,
objective_id and milestone_id from the prompt. Include schema_version "1.0",
next_action (continue, wait, complete, blocked or rollover), summary and rationale.
Use next_tasks with stable task IDs, objective and milestone IDs, priority,
rationale and criterion_ids. Include completed_work, evidence, github_dependencies,
acceptance_criteria, blockers and context_update as applicable. Place no text after
the closing fence.
Example:
```orchestrator-response-v1
{"schema_version":"1.0","request_id":"r1","objective_id":"O1","milestone_id":"D1",
 "next_action":"continue","summary":"Run tests","rationale":"Verify the adapter"}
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
    data = json.loads(body)
    if not isinstance(data, dict) or data.get("schema_version") != "1.0":
        raise ValueError("footer must explicitly declare schema_version 1.0")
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
