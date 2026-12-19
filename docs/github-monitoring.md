# GitHub monitoring

D2 supplies a read-only GitHub REST adapter and a deterministic verifier. D3 owns
execution scheduling, authorization, persistence and recovery. D1 owns prompts.
The adapter never merges, reruns, comments or writes repository state.

## Setup

Install the GitHub CLI and authenticate with `gh auth login`, or supply an
authorized `GH_TOKEN` to the process. The adapter runs `gh api --method GET`
against GitHub.com. The credential needs read access to repository contents,
pull requests, checks, commit statuses and Actions. Branch protection and
ruleset discovery also require permission to read those settings. An inaccessible
protection configuration produces an uncertain result. Some ruleset-only
repositories return 404 for classic protection; this is treated conservatively
as uncertain because GitHub also uses 404 for inaccessible settings.

## Python API

```python
import asyncio

from dev_orchestrator.github_monitor import (
    GitHubMonitorConfig,
    GitHubPollingMonitor,
    GitHubREST,
    ReadOnlyGitHubMonitor,
    dependency_from_url,
    orchestration_event,
)


async def main():
    config = GitHubMonitorConfig(
        polling_seconds=30,
        retries=3,
        backoff_seconds=2,
        max_backoff_seconds=60,
        request_timeout_seconds=30,
        check_creation_grace_seconds=120,
    )
    monitor = ReadOnlyGitHubMonitor(GitHubREST(config))
    dependency = dependency_from_url("https://github.com/owner/repo/pull/7")
    result = await monitor.inspect(dependency)
    print(result.verification.outcome, result.health)
    # D3 supplies the execution ID and sequence when persisting an event.
    event = orchestration_event(result.observation, execution_id="run-1", sequence=0)
    print(event.event_id)
    changes = await GitHubPollingMonitor(monitor).poll((dependency,))
    print(changes)


asyncio.run(main())
```

`ReadOnlyGitHubMonitor.observe` implements `GitHubProvider`. Inject
`monitor.verifier` as `GitHubVerifier` in the engine so operator selections
are shared with D3. A dependency
can also be constructed directly with `PullRequestChecks`, `WorkflowRun`,
`WorkflowJob` or `PostMergeValidation`. Pin `head_sha`, `attempt` or
`merge_commit` where the intended identity is known. URL parsing accepts
canonical HTTPS PR, run and run/job URLs. Post-merge validation is constructed
explicitly with the PR target and required workflow IDs or check names.

For repositories without branch protection, configure `required_pr_checks`
by repository name. These names are combined with explicit selectors and
branch requirements, including for PRs automatically registered by D3.
Without any required names, verification returns missing and D3 eventually
pauses for operator intervention. No optional check is implicitly trusted.
Workflow-job observations include the independently fetched run and its
workflow ID, execution attempt and head SHA.
The response validator accepts a PR reference with outcome actions as a
waiting response. D3 registers the PR checks automatically. URL-derived
workflow selectors are pinned to the observed commit and attempt for routing.

`inspect` returns the observation, verification and machine-readable health.
The observation includes direct check/run/job links where GitHub supplies them;
failed run observations include job names, links and failed step summaries.
Errors distinguish authentication, access denial, missing resources, rate
limits, invalid responses and transport failures. `inspect` returns health
details. The `GitHubProvider.observe` entry point raises `ProviderError`
with retryability and retry-after information for D3's durable recovery.
Rate limits return immediately so the coordinator can persist the delay.
The `github-*` schemas
export the public models with `dev-orchestrator schema --output schemas/v1`.
The configuration model can be loaded from JSON, such as
[`examples/github-monitor.json`](../examples/github-monitor.json).

## Verification policy

- PR checks are read for the current head SHA. Required names are the union of
  explicit selectors and the branch's effective ruleset and classic protection
  requirements. App-bound checks must come from the specified app. Optional
  checks cannot turn a required failure into success.
- A required check that has not appeared remains pending during the configured
  creation grace period, then becomes missing. No required checks means missing.
  Skipped, neutral and unidentifiable evidence cannot establish success.
- When Actions produces both push and pull-request checks with the same name,
  the verifier prefers the unique PR-associated `pull_request` check if all
  candidates have verified run identities, the same workflow and app, and
  the same commit. A failing PR check remains a failure even if push passes.
  Other duplicate combinations remain uncertain. Old jobs from a verified
  superseded attempt are discarded; the current attempt must supply evidence.
- Operators can select a workflow and trigger per repository and check name
  using `check_selections`. For example,
  `{"owner/repo": {"checks (3.11)": {"workflow_id": 460235756, "event": "pull_request"}}}`.
  The selected PR run must include the target PR in GitHub's associations.
  Missing selections never fall back to another workflow or trigger. Multiple
  matching current executions remain uncertain. Explicit push selections use
  the same commit and attempt checks without requiring PR association.
- Actions checks are tied to the current run attempt through their job identity.
  Old attempts, changed PR heads and mixed PR snapshots cannot establish success.
  A pinned attempt must still be current. Independent runs and jobs verify the
  repository, run, attempt and commit.
- Post-merge validation requires GitHub's merged state and merge commit.
  Required workflows must be push runs for that commit on the PR base branch.
  The latest matching run and its current attempt determine the outcome.
- Retries use capped exponential backoff. GitHub rate-limit reset and
  `Retry-After` delays are honored across requests, including after a retry budget
  is exhausted. Each CLI invocation has a timeout and pagination is bounded.
  API errors produce uncertain observations with health details.
- Polling emits a content-addressed change ID and suppresses repeated identical
  observations in memory. D3 can persist the ID for deduplication across restarts.
  `watch` uses the configured polling interval. The event's observation can be
  passed to `orchestration_event` for the shared D0 event envelope.

The monitor's creation grace is local to the process. D3's persisted dependency
deadline bounds waiting across restarts. Allow enough D3 transport timeout for
the number of checks and the configured API retries. Normal CI uses injected
REST fixtures and fault injection and needs no credentials.
