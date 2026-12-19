# D1 agent communication

The `AgentServices` implementation in `dev_orchestrator.agent` implements the
response validation, prompt generation and prioritization interfaces. The
`agent-report` schema in `schemas/v1` describes the response footer.
Conversation transport uses the existing `ConversationProvider` interface.

## Wire protocol

Every development response ends with exactly one fenced
`orchestrator-response-v1` JSON block. The version and state must be explicit.
The parser rejects extra fields, duplicate JSON keys, invalid JSON constants,
unsupported versions and trailing content. D1 additionally checks correlation,
state/action consistency, required fields for each state and task traceability.
The free-form text is retained for review. Only validated structured fields
are consumed as proposed actions. The coordinator remains responsible for
deciding which actions to authorize.

The states are `waiting_for_dependencies`, `ready_for_next_task`,
`human_blocked`, `milestone_complete` and `failed`. Waiting requires
GitHub dependencies and proposed actions for success, failure, cancellation
and timeout. Blocked and failed responses require blockers. Completion requires
an explicit claim, which D3 must audit against acceptance evidence.
Proposed tasks require stable IDs, outstanding criterion references,
deliverables, expected contributions, measurable checks, blocker-removal value,
effort and rationale. Tasks are proposals and never execute directly.

## Prompt construction

Use `make_context_package` with a current roadmap and checkpoint, then
`AgentServices.generate` with a unique request ID. The package includes the
current objective and constraints, milestone, unresolved criteria, selected
tasks, decisions, blockers, dependencies and progress. Completed task history
is excluded and evidence references are limited to the latest ten checkpoint
references. Tasks are removed from the end of the ranking if needed to fit the
UTF-8 byte budget. If essential context cannot fit, construction fails explicitly.
The original checkpoint remains unchanged. D4 owns long-term compaction and
rollover policy.

Pass a `PromptEvent` for CI failure or success, PR merge, post-merge success or
failure, cancellation, timeout, malformed response, blocker resolution,
milestone audit or handover. GitHub events require matching D2 verification
with pinned execution identity. Prompts include the verification and direct
GitHub links. The caller must supply trustworthy D2 results and fresh evidence.
For attachment, generate an initial or rollover prompt and submit it through
the transport after attachment. Every generated prompt reinforces the footer.

Strategic reassessment runs only when the coordinator explicitly requests
`EventKind.STRATEGIC_REASSESSMENT`. Operational prompts restrict work to the
event. A successful CI event requests PR review, merge when authorized,
verification of the merge commit and required post-merge validation. New
development waits for verified post-merge success.

The strategic reassessment instruction is fixed apart from the configured
number of proposed tasks. The default is three, with a permitted range of one
to ten. Local selection orders executable, criterion-linked tasks by priority
and stable ID. Agent proposals carry the strategic rationale for review.

## Correction and ownership

`validate_or_correct` returns a validated response, a corrective prompt and
error, or an error with no correction when the budget is exhausted. The default
budget is two attempts, configurable from zero to five. D3 persists the attempt
count and submits each correction with a fresh request ID. It decides how to
handle exhaustion and reconciles uncertain delivery through the provider.
No retry loop, GitHub polling, browser automation or execution state machine
is implemented in D1.
Corrections request only a repaired footer for the preceding response. They
carry correlation IDs, criterion IDs and a bounded validation error without
repeating the original development prompt.

D1 owns `agent.py`, the response parser and prompt templates. D2 owns GitHub
observation and verification policy. D3 owns scheduling, persistence,
checkpoint writes and execution decisions. Changes to shared v1 models and
schemas require coordination with all owners.

## D2 and D3 integration

The shared Python interfaces in `contracts/agent_services.py` export
`EventKind`, `PromptEvent` and `ValidationAttempt`. D3 can call
`PromptGenerator.generate(..., event=...)` and
`ResponseValidator.validate_or_correct(...)` or `correction(...)` through
the protocols. D3 owns attempt counts, fresh request IDs and authorization
to merge. D2 supplies `GitHubVerification` with the matching pinned identity
and outcome. D3 routes verified merge and post-merge results as separate events.
This interface update leaves the GitHub, execution-state and response JSON
schemas unchanged. Consumers should import the event types from the shared
contract module.

## D3 acceptance integration

`dependency_deadline` requests recovery for an orchestration deadline and
carries no fabricated GitHub verification. Completed transport responses may
carry raw text without a parsed report. D3 passes it to
`validate_or_correct` for the existing bounded correction flow.
