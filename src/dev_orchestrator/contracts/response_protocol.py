"""Wire format for the final block of an orchestrated development response."""

import json

from .v1 import AgentReport

OPEN = "```orchestrator-response-v1"
CLOSE = "```"

# Include these instructions in every development prompt sent by the D1 adapter.
RESPONSE_INSTRUCTIONS = """End every development response with exactly one fenced
orchestrator-response-v1 block containing a JSON object. Include schema_version
"1.0", next_action (continue, wait, complete or blocked), and summary.
Include priority, strategic_priorities, next_steps, github_dependencies,
acceptance_criteria and blockers as applicable. Place no text after the closing fence.
Example:
```orchestrator-response-v1
{"schema_version":"1.0","next_action":"continue","summary":"Run tests"}
```
"""


def format_agent_message(text: str, report: AgentReport) -> str:
    """Append the machine-readable footer to human-readable text."""
    body = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
    return f"{text.rstrip()}\n\n{OPEN}\n{body}\n{CLOSE}"


def parse_agent_message(message: str) -> tuple[str, AgentReport]:
    """Parse a single final footer. Reject missing, malformed or trailing content."""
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
