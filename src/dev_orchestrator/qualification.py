"""Qualification evidence and conservative verdicts for live unattended runs."""

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Annotated

from pydantic import Field, model_validator

from .contracts.base_v1 import Contract


class QualificationPolicy(Contract):
    minimum_active_seconds: Annotated[int, Field(ge=1)] = 28800
    maximum_wall_seconds: Annotated[int, Field(ge=1)] = 36000
    maximum_gap_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 90
    minimum_coverage: Annotated[float, Field(gt=0, le=1)] = 0.99
    minimum_concurrent_seconds: Annotated[int, Field(ge=1)] = 300
    maximum_restarts: Annotated[int, Field(ge=0)] = 0
    minimum_ci_recoveries: Annotated[int, Field(ge=0)] = 1
    minimum_conversation_recoveries: Annotated[int, Field(ge=0)] = 1

    @model_validator(mode="after")
    def validate_window(self):
        if self.maximum_wall_seconds < self.minimum_active_seconds:
            raise ValueError("Wall limit must cover minimum active duration")
        if self.maximum_wall_seconds < self.minimum_concurrent_seconds:
            raise ValueError("Wall limit must cover minimum concurrent duration")
        return self


class EvidenceChain:
    def __init__(self, path: Path, commit: str):
        self.path = path
        self.commit = commit
        self.entries = []
        self.previous = "0" * 64
        if path.exists():
            for line in path.read_text("utf-8").splitlines():
                entry = json.loads(line)
                digest = entry.pop("sha256")
                if (
                    entry["previous"] != self.previous
                    or entry["commit"] != commit
                    or self.digest(entry) != digest
                ):
                    raise ValueError("Invalid evidence chain or commit mismatch")
                self.entries.append(entry)
                self.previous = digest

    @staticmethod
    def digest(entry):
        return hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()

    def append(self, entry):
        entry = {**entry, "commit": self.commit, "previous": self.previous}
        digest = self.digest(entry)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({**entry, "sha256": digest}, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.entries.append(entry)
        self.previous = digest


def assess(entries, policy, audit=None):
    """Only credit adjacent live heartbeats within one process session."""
    policy.validate_window()
    active = 0.0
    concurrent = 0.0
    gaps = []
    restarts = 0
    last = None
    for entry in entries:
        if entry["kind"] not in ("start", "sample", "stop"):
            continue
        if last:
            elapsed = (
                datetime.fromisoformat(entry["time"]) - datetime.fromisoformat(last["time"])
            ).total_seconds()
            if elapsed < 0:
                raise ValueError("Evidence clock moved backwards")
            if entry["session"] != last["session"]:
                restarts += 1
                gaps.append(elapsed)
            elif elapsed > policy.maximum_gap_seconds or last["kind"] == "stop":
                gaps.append(elapsed)
            elif entry["heartbeat"] > last["heartbeat"]:
                # Monotonic time prevents wall-clock jumps from inflating credit.
                credit = max(0, min(elapsed, entry["monotonic"] - last["monotonic"]))
                active += credit
                before, after = last.get("ticks", {}), entry.get("ticks", {})
                if sum(n > before.get(k, 0) for k, n in after.items()) >= 2:
                    concurrent += credit
            elif elapsed:
                gaps.append(elapsed)
        last = entry
    wall = (
        0.0
        if not last
        else (
            datetime.fromisoformat(last["time"])
            - datetime.fromisoformat(next(e for e in entries if e["kind"] == "start")["time"])
        ).total_seconds()
    )
    coverage = active / wall if wall > 0 else 0
    reasons = []
    if active < policy.minimum_active_seconds:
        reasons.append("Insufficient active execution time")
    if concurrent < policy.minimum_concurrent_seconds:
        reasons.append("Insufficient concurrent project evidence")
    if (
        coverage < policy.minimum_coverage
        or restarts > policy.maximum_restarts
        or any(g > policy.maximum_gap_seconds for g in gaps)
    ):
        reasons.append("Evidence coverage or sampling gaps outside policy")
    if not audit or not audit.get("verified"):
        reasons.append("Independent live audit missing or unavailable")
    elif audit.get("missing"):
        reasons.extend(audit["missing"])
    if wall > policy.maximum_wall_seconds:
        reasons.append("Maximum wall duration exceeded")
    if wall > policy.maximum_wall_seconds or (audit and audit.get("failed")):
        verdict = "FAIL"
        reasons.extend((audit or {}).get("failed", []))
    elif reasons:
        verdict = "INCOMPLETE"
    else:
        verdict = "PASS"
    return {
        "verdict": verdict,
        "active_seconds": active,
        "concurrent_seconds": concurrent,
        "wall_seconds": wall,
        "downtime_seconds": max(0, wall - active),
        "coverage": coverage,
        "sampling_gaps": gaps,
        "restarts": restarts,
        "reasons": reasons,
    }


def baseline(supervisor):
    result = {}
    for project in supervisor.projects():
        key = project.execution_id
        state = supervisor.store.load(key)
        with supervisor.store.transaction() as db:
            cursor = db.execute(
                "SELECT coalesce(max(sequence),0) FROM journal WHERE execution=?", (key,)
            ).fetchone()[0]
            tasks = [
                r[0]
                for r in db.execute("SELECT task FROM archive WHERE product=?", (state.product,))
            ]
        result[key] = {
            "cursor": cursor,
            "tasks": tasks,
            "evidence": [e.evidence_id for e in supervisor.store.evidence(key)],
            "merges": [t.model_dump(mode="json") for t in state.merged_targets],
            "rollovers": supervisor.store.rollover_history(key),
            "metrics": supervisor.report()[key],
        }
    return result


def ci_identity(dep):
    """Correlate PR checks across remediation heads; other runs stay pinned."""
    if dep.get("kind") not in {"pr_checks", "workflow_run", "workflow_job", "post_merge"}:
        return None
    if dep["kind"] == "pr_checks":
        return json.dumps({"kind": "pr_checks", "target": dep.get("target")}, sort_keys=True)
    return json.dumps(
        {k: dep.get(k) for k in ("kind", "repository", "target", "run_id", "job_id", "head_sha")},
        sort_keys=True,
    )


async def audit_live(supervisor, initial, policy):
    """Recheck recorded GitHub identities and evidence through authenticated GETs."""
    import os
    import sqlite3
    from contextlib import closing

    from pydantic import TypeAdapter

    from .contracts.github_v1 import (
        CheckStatus,
        GitHubDependency,
        PostMergeValidation,
        PullRequestChecks,
        WorkflowJob,
        WorkflowRun,
    )
    from .engine import Engine, dependency_sources
    from .github_monitor import GitHubREST, ReadOnlyGitHubMonitor
    from .live_factory import AdapterConfig

    try:
        config = AdapterConfig.model_validate_json(
            Path(os.environ["DEV_ORCHESTRATOR_ADAPTER_CONFIG"]).read_text("utf-8")
        )
    except (KeyError, OSError, ValueError):
        config = None
    api = GitHubREST(config.github if config else None)
    monitor = ReadOnlyGitHubMonitor(api)
    parse_dependency = TypeAdapter(GitHubDependency)
    current = supervisor.report()
    metrics = {}
    missing, failed = [], []
    accepted_ids = set()

    for project in supervisor.projects():
        key = project.execution_id
        if key not in initial:
            failed.append(f"{key}: project added during qualification")
            continue
        old = initial[key]
        state = supervisor.store.load(key)
        with supervisor.store.transaction() as db:
            rows = db.execute(
                "SELECT kind,data FROM journal WHERE execution=? AND sequence>? ORDER BY sequence",
                (key, old["cursor"]),
            ).fetchall()
            archived = db.execute(
                "SELECT task,data FROM archive WHERE product=?", (state.product,)
            ).fetchall()
        events = [(kind, json.loads(data)) for kind, data in rows]
        if not any(k == "submission.accepted" for k, _ in events) or not any(
            k in {"roadmap.verified", "response.processed"} for k, _ in events
        ):
            missing.append(f"{key}: live submission and response evidence missing")
        accepted_ids.update(
            data["request_id"]
            for kind, data in events
            if kind == "submission.accepted" and data.get("request_id")
        )
        observed = []
        seen = set()
        failed_ci, recovered_ci = set(), set()
        for kind, data in events:
            if kind != "github.verified":
                continue
            for result in data.get("results", []):
                identity_key = ci_identity(result["dependency"])
                outcome = result["verification"]["outcome"]
                if outcome in {"failure", "cancelled", "timed_out"} and identity_key:
                    failed_ci.add(identity_key)
                if result["verification"]["outcome"] != "success":
                    continue
                dep = parse_dependency.validate_python(result["dependency"])
                identity = dep.model_dump_json()
                if identity in seen:
                    continue
                seen.add(identity)
                try:
                    checked = await monitor.inspect(dep)
                    if checked.verification.outcome == CheckStatus.SUCCESS:
                        observed.append(checked.observation)
                        if (
                            isinstance(
                                dep,
                                (PullRequestChecks, PostMergeValidation, WorkflowJob, WorkflowRun),
                            )
                            and identity_key in failed_ci
                        ):
                            recovered_ci.add(identity_key)
                    else:
                        missing.append(f"{key}: GitHub dependency no longer verifies")
                except Exception as exc:
                    missing.append(f"{key}: GitHub audit unavailable ({type(exc).__name__})")
        evidence = [
            e
            for e in supervisor.store.evidence(key)
            if e.evidence_id not in old["evidence"]
            and e.result.value == "passed"
            and any((e.source, e.head_sha) in dependency_sources(o) for o in observed)
            and Engine._authorized_evidence(
                state.policy.evidence_rules.get(e.criterion_id), e, observed
            )
        ]
        criteria = {e.criterion_id for e in evidence}
        tasks = 0
        for task_id, raw in archived:
            ids = set(json.loads(raw).get("criterion_ids", []))
            if task_id not in old["tasks"] and ids and ids <= criteria:
                tasks += 1
        merges = 0
        for target in state.merged_targets:
            if target.model_dump(mode="json") in old["merges"]:
                continue
            try:
                pr = await api.get(f"repos/{target.repository}/pulls/{target.pull_request}")
                if (
                    pr["number"] == target.pull_request
                    and pr["merged"] is True
                    and pr["base"]["repo"]["full_name"].casefold() == target.repository.casefold()
                    and any(
                        isinstance(o.dependency, PostMergeValidation)
                        and o.dependency.target == target
                        for o in observed
                    )
                ):
                    merges += 1
                else:
                    missing.append(f"{key}: merged PR lacks verified post-merge evidence")
            except Exception as exc:
                missing.append(f"{key}: PR audit unavailable ({type(exc).__name__})")
        counts = {
            name: max(0, current[key][name] - old["metrics"][name])
            for name in (
                "ci_failures_resolved",
                "conversation_recoveries",
                "duplicate_requests",
                "manual_interventions",
            )
        }
        counts["ci_failures_resolved"] = len(recovered_ci)
        old_completed = {r["generation"] for r in old["rollovers"] if r.get("stage") == "complete"}
        counts["conversation_recoveries"] = sum(
            r.get("stage") == "complete"
            and r.get("generation") not in old_completed
            and r.get("reason") in {"context_exhausted", "conversation_inaccessible"}
            and bool(r.get("interrupted_request_id"))
            and bool(r.get("successor"))
            for r in supervisor.store.rollover_history(key)
        )
        counts.update(
            verified_tasks=tasks,
            merged_prs=merges,
            acceptance_criteria=len(criteria),
            unresolved_blockers=current[key]["unresolved_blockers"],
        )
        metrics[key] = counts
        if not (tasks and merges and criteria):
            missing.append(f"{key}: verified task, merge and criterion evidence required")
        for name in ("duplicate_requests", "manual_interventions", "unresolved_blockers"):
            if counts[name]:
                failed.append(f"{key}: {name}={counts[name]}")
    try:
        if config is None:
            raise ValueError("Adapter configuration unavailable")
        with closing(
            sqlite3.connect(config.transport_database.as_uri() + "?mode=ro", uri=True)
        ) as db:
            for request in accepted_ids:
                count = db.execute(
                    "SELECT count(*) FROM submissions WHERE request_id=?", (request,)
                ).fetchone()[0]
                if count == 0:
                    missing.append("Accepted request missing from transport ledger")
                elif count > 1:
                    failed.append("Duplicate request across transport conversations")
    except Exception as exc:
        missing.append(f"Transport ledger audit unavailable ({type(exc).__name__})")
    totals = {
        name: sum(m[name] for m in metrics.values())
        for name in (
            "verified_tasks",
            "merged_prs",
            "acceptance_criteria",
            "ci_failures_resolved",
            "conversation_recoveries",
            "duplicate_requests",
            "manual_interventions",
            "unresolved_blockers",
        )
    }
    for name, minimum in (
        ("verified_tasks", 1),
        ("merged_prs", 1),
        ("acceptance_criteria", 1),
        ("ci_failures_resolved", policy.minimum_ci_recoveries),
        ("conversation_recoveries", policy.minimum_conversation_recoveries),
    ):
        if totals[name] < minimum:
            missing.append(f"Insufficient verified {name}")
    return {
        "verified": True,
        "metrics": metrics,
        "totals": totals,
        "missing": missing,
        "failed": failed,
    }
