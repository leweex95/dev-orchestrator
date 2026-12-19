# Version 1 interface contracts

The source of truth is the versioned models in `contracts/base_v1.py`, `github_v1.py`, `work_v1.py`, `v1.py` and `roadmap_v1.py`. JSON schemas in `schemas/v1` are generated with the locked environment. Models forbid unknown fields and are frozen after validation. Timestamps require offsets. The v1 contract is being finalized before D0 merges.

## Agent communication

`ConversationProvider` opens a stable session or attaches by conversation URL or ID. `submit` returns a `SubmissionReceipt`. Its certainty is accepted, not submitted or uncertain. Repeating an accepted request ID with identical content must recover the same submission. Conflicting content is rejected. `retrieve` reads running, completed or failed responses. `reconcile` resolves uncertain delivery without sending a prompt. Persist the original prompt before submission and reconcile uncertainty before retrying.

`ProviderFailure` carries a machine-readable code, retryability and submission certainty. Adapters may raise `ProviderError` with that value. Retryability alone does not establish that a submission was never accepted.

D1 implements `ResponseValidator`, `PromptGenerator` and `StrategicPrioritizer`. Prompts carry request, objective and milestone IDs and outstanding criterion references. Completed responses carry matching IDs and either raw text or a parsed report. D1 validates raw text before the coordinator consumes it. See [agent communication](agent-communication.md) for semantic validation, correction budgets and prompt events.

### Required response footer

Every orchestrated development response ends with exactly one `orchestrator-response-v1` fenced JSON block. No content follows the closing fence. The report includes a continuation action and rationale, completed work and evidence, typed next tasks, GitHub dependencies, blockers and a compact context update as applicable.

````text
Work summary.

```orchestrator-response-v1
{
  "schema_version": "1.0",
  "request_id": "r1",
  "objective_id": "O1",
  "milestone_id": "D1",
  "state": "waiting_for_dependencies",
  "next_action": "wait",
  "summary": "Adapter ready",
  "rationale": "Await verification",
  "outcome_actions": {
    "success": "Review the PR",
    "failure": "Investigate the failed check",
    "cancelled": "Assess cancellation",
    "timed_out": "Investigate the timeout"
  },
  "github_dependencies": [
    {"kind": "pr_checks", "target": {"repository": "owner/repo", "pull_request": 1},
     "required_checks": ["test"]}
  ]
}
```
````

## GitHub dependencies and observations

A report can contain multiple independent dependencies. Each selector has a discriminating `kind`.

| Kind | Identity and scope |
| --- | --- |
| `pr_checks` | PR target, optional pinned head SHA and required check names |
| `workflow_run` | Repository and run ID, optional attempt and head SHA |
| `workflow_job` | Repository, run ID and job ID, optional attempt and head SHA |
| `post_merge` | PR target, optional pinned merge commit, required checks and workflow IDs |

An omitted attempt means the latest observed attempt. Each workflow observation records repository, run ID, attempt and head SHA. PR observations include state, merge status, merge commit, head and required checks. Checks identify whether they are required when known. Outcomes distinguish pending, running, success, failure, timeout, cancellation, skipped, neutral, missing and uncertain. Missing required checks must be represented explicitly. Observations must match the selected identity and commit. D2 implements `GitHubVerifier` and returns a `GitHubVerification` with outcome, unmet checks and reasons. D3 consumes the result without making GitHub API calls directly.

## Planning and persistence

`ActiveRoadmap` holds objectives with constraints, milestone definitions, acceptance criteria and outstanding tasks. Tasks have stable IDs, objective and milestone references, priority, rationale, dependencies and criterion IDs. References must resolve and task dependencies must be acyclic. Completed tasks move to immutable `DevelopmentRecord` history. Only IDs still needed by active dependencies remain in `completed_dependency_ids`.

`AcceptanceEvidence` links a result and source to a criterion and optional head SHA. `ExecutionCheckpoint` retains state and roadmap revisions, current milestone definitions, unresolved criteria, architectural decisions, active blockers, pending dependencies, completed task IDs, evidence IDs and next task IDs. Its summary provides compact progress context.

D3 uses a transactional SQLite store and exposes the shared coordinator through `CoordinatorAdapter`. The store combines the state, event and planning writes in one transaction. State and roadmap saves use compare-and-swap revisions. A new revision starts at zero and updates increment by one. Event IDs and history IDs are idempotent and conflicting duplicates are rejected. Event reads use sequence order. Planning history reads use bounded pages. Separate writes can fail independently, so D3 must reconcile partial writes during recovery.

## Context and configuration

`ContextPackage` carries selected objectives, milestones, tasks and a checkpoint with decisions and outstanding obligations. The package is bounded by `max_bytes` measured as UTF-8 JSON. Project configuration exposes `context_max_bytes` for the coordinator. D4 owns compaction and rollover. The handoff helper includes the package and response instructions in a correlated prompt.

Generate the roadmap with `dev-orchestrator roadmap planning/active-roadmap.json --output docs/roadmap.md`. A test checks the generated view. The structured roadmap stays current while historical records remain in separate storage.

## Compatibility

Preserve v1 field meanings and wire behavior after D0 acceptance. Breaking changes require a new version, migration guidance and compatibility tests. Coordinate shared changes with D1, D2 and D3 owners.

## D3 acceptance extensions

Checks may include their commit identity in `head_sha`. D3 requires this field
for named acceptance checks. D2 supplies workflow run metadata for workflow
job evidence and verifies results against the selected commit. Provider
failures may include `retry_after_seconds`. D3 persists retry delays and
reconciles uncertain submissions before retrying. See [core engine](core-engine.md)
for evidence rules, attachment and deadline behavior.
