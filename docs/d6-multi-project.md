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
a cooldown. Calls through the supervisor share a provider lock. External
clients must observe the same account restrictions independently.

## Eight-hour qualification

Use fresh disposable repositories, real independently verifiable criteria,
and enough authorized work to sustain the window. Configure windows to cover
the entire eight hours. From a clean committed checkout with the same setup
above, launch

```powershell
$sha = (git rev-parse HEAD).Trim()
uv run --no-sync dev-orchestrator projects --directory $state qualify --commit $sha --evidence "$state\evidence" --interval 30
```

Monitor `evidence/progress.jsonl` and the report command in a second terminal.
Each sample contains UTC timestamps, commit label, per-project metrics and a
SHA-256 link to the previous sample. Restart the identical command with the
same directory and SHA after a controlled interruption. The recorder retains
the original start time. Preserve engine.sqlite, supervisor.sqlite,
transport.sqlite and evidence together. Keep credentials and conversation
identifiers private.

The recorder measures elapsed wall time and retains gaps during downtime.
Review the chain, sampling gaps, actual commit, GitHub PR/CI evidence and
manual controls before declaring qualification. The commit label is supplied
by the operator. Duplicate requests count repeated accepted request IDs;
provider-side duplicates require external audit. CI recovery counts a
previously failed dependency subsequently observed successful under the same
identity. A changed workflow run identity requires external correlation.
A completed eight-hour recording alone does not establish qualification.
Verify nonzero completed tasks, merges, satisfied criteria and recovery
evidence against the intended acceptance plan. Investigate blockers and
manual interventions. No eight-hour live qualification is claimed here.
