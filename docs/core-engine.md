# D3 core engine

## Boundaries

The engine owns scheduling, authorization decisions, bounded retries, evidence
promotion and durable state. D1 owns prompt generation, validation and task
ranking. D2 owns GitHub verification policy. Inject a `GitHubProvider` and
`GitHubVerifier` through their shared protocols. D3 never queries GitHub
directly. The D0 `ExecutionCoordinator` interface is available through
`CoordinatorAdapter`. The engine also exposes a bounded `tick` and a polling
`run` for direct use.

D4 owns rollover and bounded handovers. D5 owns TextGenHub transport.
The offline adapter is a single-process fixture
with simulated evidence and must never be used for production verification.

## Lifecycle

Initialize from a validated structured roadmap and an operator-owned policy.
The first prompt requests strategic reassessment. Persist the prompt intent
before submission. Reconcile that intent on every submission attempt, including
after restart. Retrieve generation separately from GitHub polling. While checks
are pending, no conversational request is submitted.

Verified failures, cancellations and timeouts route to D1's corresponding
prompts. Successful PR checks require merge authorization. The subsequent
response must be followed by verified merge and required post-merge checks.
Multiple dependencies are observed independently and follow-ups are queued.
After verified progress, the engine archives finished tasks and requests
strategic reassessment when work remains. Repeated cycles without progress
trigger reassessment and eventually pause. Provider failures and unresolved
submissions have bounded retry budgets.

The engine accepts evidence only for outstanding criteria, with a matching
operator-approved repository and workflow or check rule. The evidence URL and
commit must match a freshly verified GitHub observation. PR-related progress
requires successful post-merge verification on the merge commit. Agent claims
alone cannot complete a milestone.

Configure `evidence_rules` by criterion ID. Workflow evidence requires an
approved workflow ID. Each configured check must succeed on the evidence
commit, and all configured restrictions must pass. PR evidence is evaluated
against the verified merge commit. Dynamic PR and run IDs need no individual
approval. Configure checks that actually establish the criterion. A green check
establishes only what that check tests. Legacy URL allowlists are retained for
inspection and grant no permission. Replace them with explicit rules through
`Engine.authorize`.

## Persistence and recovery

SQLite stores original objectives, current objectives, milestones, tasks,
blockers, conversations, requests, dependencies, evidence and immutable
checkpoints. Completed tasks move to the archive. The execution journal is
append-only through the store API and can be read in bounded pages. The
structured roadmap is authoritative. Generate Markdown from the current state.

A transaction commits the execution revision, planning changes, evidence,
archive, checkpoint and journal entry together. Compare-and-swap revisions and
a renewable project lease protect concurrent workers. External calls occur
outside SQLite transactions. Providers must honor request IDs and accurately
reconcile uncertain delivery. A crash after submission therefore reconciles
before another submission is permitted. An adapter that cannot determine
delivery must return uncertainty, and the engine pauses at its budget.

Generation and GitHub wait deadlines are elapsed time, persisted across
restarts. The defaults are two hours and one hour respectively. A pending
dependency deadline requests remediation with an unverified outcome. A failed
dependency routes immediately, and remaining dependencies are checked again
after remediation. An expired generation pauses the execution. Explicit
resume extends its deadline and retrieves the same request.

Transport calls have a separate timeout. Retryable failures use persisted
exponential backoff, honoring provider retry-after values. A requested delay
above the configured maximum pauses the execution until that delay has passed.
A submission timeout is uncertain and must be reconciled before any retry.
Each submission attempt is persisted before transport I/O. The reconciliation
budget also caps submission attempts. A definitive non-submission permits a
retry only after its persisted delay; exhausting the budget pauses execution.
A failed retrieval retries retrieval of the same request. Configure limits
with `--retries examples/engine-retries.json` at initialization.

Keep the SQLite database on durable local storage and back it up with SQLite's
backup facilities. Provider-side conversations and request identities must survive
process restarts. The fake provider keeps its own state in memory.

## Authorization and controls

All permissions default to false. Merge permission gates PR progression.
Deployment, destructive operations, expenditure and scope changes require
explicit operator authorization. The engine has no deployment, shell or spending
tools. Provider integrations must enforce the same policy for any tools they
expose. Prompt instructions alone cannot enforce permissions on an external
agent.

Use `Engine.authorize` with a reason for an operator policy change.
`Engine.change_roadmap` requires scope authorization and a reason. Original
objectives remain recorded. Changing current objectives additionally requires
`change_objectives=True`. Verified criteria cannot be silently rewritten.
These methods are operator interfaces and must never be exposed as agent tools.
Pause and stop prevent new work. Resume reconciles any outstanding intent.
Stop is terminal. Resolve human blockers with `Engine.resolve_blockers` or the CLI `engine resolve --reason` command.

## Context and diagnostics

Checkpoints carry current milestone definitions, outstanding criteria,
architectural decisions, blockers, pending dependencies, next task IDs and a
compact progress summary. D1 builds a context package within the configured
byte budget. Essential context that cannot fit causes a safe pause. Historical
journal entries are never inserted into prompts. Full conversation rollover
is documented in [D4 context rollover](context-rollover.md).

`engine status` prints structured state and record counts. The store's
`journal(execution_id, after=..., limit=...)` returns bounded diagnostic pages.
The database contains prompts and potentially sensitive project information.
Restrict filesystem access accordingly.

## Offline example

Run from the repository root with the development environment installed.

```sh
uv sync --locked --extra dev
uv run python -m dev_orchestrator engine init demo --database .orchestrator/demo.sqlite --roadmap examples/engine-roadmap.json --policy examples/engine-policy.json
uv run python -m dev_orchestrator engine run demo --database .orchestrator/demo.sqlite --factory examples.offline_adapter:create_engine --interval 0 --max-steps 30
uv run python -m dev_orchestrator engine status demo --database .orchestrator/demo.sqlite
uv run python -m dev_orchestrator engine roadmap demo --database .orchestrator/demo.sqlite
```

To attach to an existing conversation, add `--conversation-id ID` or
`--conversation-url URL` to `engine init`. Both may be supplied for identity
checking. The reference and resolved identity are persisted. Attachment failure
pauses the execution without opening a new conversation.

The example finishes with phase `complete` and one verified fixture criterion.
Use a fresh database for another demonstration. A production factory accepts
the store and returns an engine with persistent conversational transport and
the D2 verifier.

```sh
uv run dev-orchestrator engine pause demo --database .orchestrator/demo.sqlite
uv run dev-orchestrator engine resume demo --database .orchestrator/demo.sqlite
uv run dev-orchestrator engine stop demo --database .orchestrator/demo.sqlite
```

The lifecycle, restart, duplicate delivery, uncertain submission, stale evidence,
authorization, no-progress and bounded-context cases are covered by
`tests/test_engine.py`.

## D1 and D2 integration

D1 adds the `dependency_deadline` prompt event for an elapsed orchestration
deadline. It explicitly describes an unverified outcome. Completed
`AgentResponse` messages may carry raw text without a parsed report. D1
validates that text and produces a bounded, response-only correction. A failed
response with `invalid_response` and recovered raw text follows the same path.
A parsed response carries prose in `text` and the report separately.

D2 continues to own GitHub verification. Observations must bind runs to the
repository, run ID, attempt and head SHA. For workflow-job evidence include
the corresponding workflow run observation. Checks used for acceptance must
include `Check.head_sha` for the PR head or merge commit being verified.
Missing identities fail closed for evidence promotion. D2 must verify required
checks and workflow results on the selected commit. D3 applies the operator's
criterion rules to that verified observation.
