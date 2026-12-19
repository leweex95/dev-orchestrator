# D4 bounded context and conversation rollover

The SQLite roadmap, original objectives, verified evidence, checkpoints and journal
remain authoritative across conversations. Conversations are transport identities.
Historical requests, evidence, checkpoints and completed tasks remain available in
the store. The active roadmap retains completed task IDs only while active tasks
reference them. The completed-task index prevents reuse of archived identities.

## Context packages

Normal prompts continue in the current conversation. A rollover handover includes
original and current objectives, current milestone definitions and unresolved
criteria, prioritized tasks and their transitive dependencies, architectural
decisions, blockers, pending GitHub dependencies, a progress summary, relevant
verified evidence and fresh repository snapshots. A roadmap revision and SHA-256
digest identify the full structured source. Later milestones remain in the store.
The byte limit is configured by the engine's `context_max_bytes` constructor
argument, defaulting to 32768. It applies to the UTF-8 JSON package. Historical
evidence references are capped at ten. If essential information cannot fit,
execution pauses instead of dropping obligations. Increase the budget or review
the active plan before resuming.

## Recovery protocol

Providers may report `context_exhausted` or `conversation_inaccessible` when
retrieving a request. Ordinary outages and rate limits follow the existing
bounded retry policy. For explicit exhaustion or permanent inaccessibility, the
engine first calls `resolve_request`. A recovered completed response is processed
in place. Pending requests remain pending until the generation deadline. Unknown
outcomes pause. Only a definitive termination permits rollover. A completed
agent response may also request rollover using `next_action=rollover`.
Uncertain submission delivery continues through normal reconciliation.

The engine persists the rollover intent and generation before opening a successor.
`open(session_key=execution:generation)` must be idempotent and recover the same
conversation after a lost acknowledgement or crash. The predecessor and successor
are recorded in SQLite, accessible through `SQLiteStore.rollover_history`.
Before preparing the handover, the engine refreshes known GitHub dependencies
and reads the default branch and open PR heads for authorized repositories.
Missing or stale evidence prevents progression. The handover is submitted through
the normal durable request and reconciliation path. Interrupted handovers can
roll forward after definitive termination, subject to the rollover failure budget.
An unresolved request is never replayed in a new conversation.

## Configuration and ownership

Set `rollover_repositories` in the operator-owned authorization policy, for
example `["owner/product"]`. Repositories in `evidence_rules` are also included.
Without an authorized repository the engine pauses before handover. The GitHub
adapter uses authenticated GET requests only. Snapshot collection fails closed
on identity mismatches or incomplete pagination. Repository snapshots establish
observed heads and open PRs, and the D2 verifier independently checks registered
dependencies. External side effects still require review of the current GitHub
state and the operator's authorization policy.

D4 owns context assembly and rollover transitions. D3 owns the execution lease,
transactional state, request reconciliation and scheduling. D2 owns read-only
GitHub observations and verification. D1 owns response validation and prompt
protocol. D5 must implement durable session-key recovery and honest request
resolution in its transport. A provider unable to prove termination must return
unknown. The deterministic provider supports fault injection for offline tests.

Run `uv run pytest tests/test_rollover.py` for rollover regression coverage.
