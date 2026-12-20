# D6 multi-project operation

Use one private local state directory per provider account. All projects and
supervisors using that account must share it. Declare every repository a project
may modify. Registration reserves each repository exclusively, case
insensitively, for the lifetime of the registration. Do not run independent
engine runners or external writers against these repositories while supervising.
The supervisor uses a process lock and the engine uses durable project leases.
After a process crash, an existing engine lease may need to expire before work
continues. Pending submissions are reconciled by D3 before replay.

## Launch on Windows

Install uv, Python 3.13, Node.js 22.12+ and authenticated gh. Configure the
TextGenHub browser session as described in D5. From the repository root run

```powershell
uv sync --locked --python 3.13 --extra dev --extra textgenhub
uv run --no-sync python scripts/install_textgenhub.py
$state = "C:\private\dev-d6"
New-Item -ItemType Directory -Force $state
$env:DEV_ORCHESTRATOR_ADAPTER_CONFIG = "$state\adapter.json"
```

Create adapter.json in that directory with the actual authenticated session
index and required checks for every repository. Keep the directory private.

```json
{
  "transport_database": "C:/private/dev-d6/transport.sqlite",
  "session": 0,
  "github": {"required_pr_checks": {"OWNER/REPO": ["ci"]}}
}
```

Prepare a validated D3 roadmap and authorization policy per project. Set
evidence_rules for each criterion and explicitly authorize merge only where
intended. The agent integration must have the repository access and tools needed
to perform development and open PRs. The included GitHub monitor is read-only.
Initialize each execution using its own product name and unique execution ID.

```powershell
uv run --no-sync dev-orchestrator engine init alpha --database "$state\engine.sqlite" --roadmap alpha-roadmap.json --policy alpha-policy.json --retries alpha-retries.json
uv run --no-sync dev-orchestrator engine init beta --database "$state\engine.sqlite" --roadmap beta-roadmap.json --policy beta-policy.json --retries beta-retries.json
```

The optional retries file follows RetryPolicy in engine_models.py. For each
execution create a registration JSON file, substituting the real repository.
Use IANA time zones with system zone data installed, or UTC.

```json
{
  "execution_id": "alpha",
  "repositories": ["OWNER/REPO"],
  "factory": "dev_orchestrator.live_factory:create_engine",
  "window": {"timezone": "UTC", "start_hour": 22, "end_hour": 6}
}
```

Equal window hours permit all-day execution. Register and start

```powershell
uv run --no-sync dev-orchestrator projects --directory $state register alpha-project.json
uv run --no-sync dev-orchestrator projects --directory $state register beta-project.json
uv run --no-sync dev-orchestrator projects --directory $state run --interval 5
```

In another terminal set $state to the same path. Inspect status and reports,
or control a project between ticks. A busy lease can require retrying the
control command. Stop is terminal.

```powershell
uv run --no-sync dev-orchestrator projects --directory $state status
uv run --no-sync dev-orchestrator projects --directory $state report
uv run --no-sync dev-orchestrator projects --directory $state pause alpha
uv run --no-sync dev-orchestrator projects --directory $state resume alpha
uv run --no-sync dev-orchestrator projects --directory $state stop beta
```

Unexpected worker errors and engine pauses are reported on stderr. Inspect
the persisted diagnostic before resuming. For human blockers use the D3
`engine resolve` command with a reason. Account rate-limit responses persist
a cooldown shared by all projects on that account. The scheduler continues
servicing independent projects while individual ticks wait. Scheduling turns,
generation slots and submission attempts survive restarts. A slot remains
reserved for an uncertain or paused generation until reconciliation confirms
it can be released. External clients must observe the same account restrictions
independently.

Save the following as account-limits.json and configure the account before
starting the supervisor

```json
{
  "max_active_generations": 2,
  "max_concurrent_calls": 2,
  "max_submission_attempts": 3,
  "retry_budget": 100
}
```

```powershell
uv run --no-sync dev-orchestrator projects --directory $state configure-account default account-limits.json
uv run --no-sync dev-orchestrator projects --directory $state diagnostics
```

The retry budget counts repeat submissions across requests for the account.
The first submission of each request does not consume it. Limits persist
until explicitly reconfigured. Set each project's account to the adapter's
account value, which defaults to `default`. The live adapter uses one
configured session and account per supervisor instance. Keep repository
credentials scoped to the project's declared repositories. The supervisor
cannot constrain an external agent's filesystem or credentials.

## Eight-hour qualification

**Live D6 qualification remains pending.** D5 passed Windows live acceptance
and [PR #6](https://github.com/leweex95/dev-orchestrator/pull/6) merged at
`4a47cf3cff77e0c78eea4b7f985ccfc8219ba6fc`. D6 retains the accepted
TextGenHub 3.4.1 release, adapter and lockfile. Run qualification from the
clean integrated committed checkout. Keep the accepted D5 report and its
review record in the private evidence directory. See the
[D6 acceptance report](d6-acceptance.md) for implementation checks.

Use at least two fresh disposable repositories, independently verifiable
criteria and enough authorized work to sustain the window. Configure windows
to cover the entire run. The live agent must have repository access and the
tools to implement changes, open PRs and merge when authorized. The included
GitHub monitor is read-only. Configure real agent capabilities and repository
permissions before launching.

Create d5-acceptance.json beside the passing D5 qualification.json. Supply the
actual reviewed values in the following record

```json
{
  "accepted": true,
  "reviewed_by": "REVIEWER",
  "merge_commit": "FULL_PR_6_MERGE_COMMIT",
  "report": "qualification.json",
  "sha256": "SHA256_OF_REPORT"
}
```

The runner checks the report, PR #6's merged state and ancestry, and checkout
cleanliness. The reviewer must independently accept the D5 live evidence.
Launch from the repository root with the private state and adapter configured
as above

```powershell
$sha = (git rev-parse HEAD).Trim()
uv run --no-sync dev-orchestrator projects --directory $state qualify --commit $sha --evidence "$state\evidence" --d5-acceptance "$state\d5-acceptance.json" --interval 30
```

Monitor in a second terminal

```powershell
Get-Content "$state\evidence\progress.jsonl" -Wait -Tail 1
# In another terminal
uv run --no-sync dev-orchestrator projects --directory $state report
uv run --no-sync dev-orchestrator projects --directory $state diagnostics
```

Verify the finalized evidence chain and verdict

```powershell
uv run --no-sync dev-orchestrator projects --directory $state verify-qualification --commit $sha --evidence "$state\evidence"
```

The default policy requires 28,800 active seconds, 300 seconds of concurrent
project evidence, 99% coverage, gaps at most 90 seconds and zero restarts.
It allows up to 36,000 wall seconds. Configure stricter thresholds with
`--policy policy.json`. The active minimum cannot fall below eight hours.
The wall limit must cover both minimum active and concurrent durations.
Policies are validated on construction. Exceeding the wall limit produces FAIL
even when the active and concurrent thresholds have been met.
For example

```json
{
  "minimum_active_seconds": 28800,
  "maximum_wall_seconds": 36000,
  "maximum_gap_seconds": 90,
  "minimum_coverage": 0.99,
  "minimum_concurrent_seconds": 300,
  "maximum_restarts": 0,
  "minimum_ci_recoveries": 1,
  "minimum_conversation_recoveries": 1
}
```

Samples record UTC and monotonic time, completed scheduler ticks per project,
process sessions and a SHA-256 chain. Downtime and oversized gaps receive
zero active credit. Restart the identical command after an interruption to
preserve the chain and diagnostics. The default clean-run policy rejects
restarts. Use fresh evidence and fresh fixtures for a clean attempt.

The final audit rechecks GitHub PR merges, post-merge checks and authorized
criterion sources. It counts archived tasks with verified criteria, failed
CI dependencies later verified successful under the same identity, and
completed conversation recoveries following context or access failures.
It checks the local transport ledger for duplicate requests. A changed
workflow identity requires independent correlation and does not count
automatically. Provider-side duplicates require a separate provider audit.
Manual controls and unresolved blockers prevent a pass. Missing live evidence
or insufficient duration produces INCOMPLETE. Observed violations produce FAIL.
PASS requires all thresholds and the live audit. Exit status is nonzero for
FAIL and INCOMPLETE.

Preserve engine.sqlite, supervisor.sqlite, transport.sqlite and the evidence
directory together. The hash chain detects accidental edits and requires
trusted local storage. Keep credentials and conversation identifiers private.
No live eight-hour qualification has been completed.
