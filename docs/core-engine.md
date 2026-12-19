# D3 core engine

## Boundaries

The engine owns scheduling, authorization decisions, bounded retries, evidence
promotion and durable state. D1 owns prompt generation, validation and task
ranking. D2 owns GitHub verification policy. Inject a `GitHubProvider` and
`GitHubVerifier` through their shared protocols. D3 never queries GitHub
directly. The D0 `ExecutionCoordinator` interface is available through
`CoordinatorAdapter`. The engine also exposes a bounded `tick` and a polling
`run` for direct use.

D4 owns live rollover and advanced compaction. D5 owns TextGenHub transport.
Neither is implemented here. The offline adapter is a single-process fixture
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
operator-approved source URL, exact commit and independently verified successful
dependency. Evidence is refreshed before promotion. PR-related progress requires
successful post-merge verification on the merge commit. Agent claims alone
cannot complete a milestone. Configure criterion sources to correspond to checks
that actually establish each criterion. A green check establishes only what that
check tests.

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
remains D4 work.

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
