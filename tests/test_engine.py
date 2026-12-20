"""Offline D3 acceptance tests. The verifier is a scripted D2 boundary double."""

import asyncio
from collections import deque
from datetime import UTC, datetime

import pytest

from dev_orchestrator.agent import AgentServices
from dev_orchestrator.contracts.github_v1 import (
    Check,
    CheckStatus,
    ExecutionIdentity,
    GitHubObservation,
    GitHubTarget,
    MergeStatus,
    PostMergeValidation,
    PullRequestChecks,
    PullRequestObservation,
    PullRequestState,
    WorkflowRun,
    WorkflowRunObservation,
)
from dev_orchestrator.contracts.roadmap_v1 import ActiveRoadmap
from dev_orchestrator.contracts.v1 import (
    AgentReport,
    AgentState,
    GitHubObserved,
    NextAction,
    OrchestrationEvent,
    OutcomeActions,
)
from dev_orchestrator.contracts.verification import GitHubVerification
from dev_orchestrator.contracts.work_v1 import (
    AcceptanceCriterion,
    AcceptanceEvidence,
    EvidenceResult,
    MilestoneDefinition,
    ProductObjective,
    RoadmapTask,
)
from dev_orchestrator.engine import Engine
from dev_orchestrator.engine_models import (
    AuthorizationPolicy,
    Control,
    EvidenceRule,
    Phase,
    RetryPolicy,
)
from dev_orchestrator.providers.fakes import (
    FakeConversationProvider,
    FakeGitHubProvider,
    ScriptedReply,
)
from dev_orchestrator.storage import OwnershipError, SQLiteStore

NOW = datetime.now(UTC)
A, B, M = "a" * 40, "b" * 40, "c" * 40
TARGET = GitHubTarget(repository="owner/repo", pull_request=1)
SOURCE = f"https://github.com/owner/repo/commit/{M}"


class ScriptVerifier:
    def verify(self, dependency, observation):
        assert dependency == observation.dependency
        return GitHubVerification(
            dependency=dependency, outcome=observation.outcome, evaluated_at=NOW
        )


class ScriptConversation(FakeConversationProvider):
    def __init__(self, scripts):
        super().__init__()
        self.scripts = deque(scripts)
        self.submissions = []

    async def submit(self, conversation_id, prompt):
        key = (conversation_id, prompt.request_id)
        if key not in self._requests:
            script = self.scripts.popleft()
            self._replies.append(script(prompt))
            self.submissions.append(prompt)
        return await super().submit(conversation_id, prompt)


def planning():
    criterion = AcceptanceCriterion(criterion_id="C1", description="Feature passes")
    objective = ProductObjective(
        objective_id="O1", title="Product", outcome="Ship", constraints=("Offline",)
    )
    milestone = MilestoneDefinition(
        milestone_id="M1", objective_id="O1", title="Feature", acceptance_criteria=(criterion,)
    )
    task = RoadmapTask(
        task_id="T1",
        objective_id="O1",
        milestone_id="M1",
        title="Implement",
        rationale="Ship feature",
        criterion_ids=("C1",),
        deliverable="Feature",
        expected_contribution="Ship",
        acceptance_checks=("CI",),
        blocker_removal="Unblocks",
        effort="Small",
    )
    return ActiveRoadmap(
        product="P", objectives=(objective,), milestones=(milestone,), tasks=(task,)
    )


def report(prompt, state=AgentState.READY, **kwargs):
    actions = {
        AgentState.READY: NextAction.CONTINUE,
        AgentState.WAITING: NextAction.WAIT,
        AgentState.COMPLETE: NextAction.COMPLETE,
    }
    return AgentReport(
        schema_version="1.0",
        request_id=prompt.request_id,
        objective_id=prompt.objective_id,
        milestone_id=prompt.milestone_id,
        state=state,
        next_action=actions[state],
        summary="Work",
        rationale="Advance",
        **kwargs,
    )


def waiting(*deps):
    return lambda p: ScriptedReply(
        report=report(
            p,
            AgentState.WAITING,
            github_dependencies=deps,
            outcome_actions=OutcomeActions(
                success="Review", failure="Fix", cancelled="Assess", timed_out="Assess"
            ),
        )
    )


def pr_obs(dep, status, *, merged=False):
    return GitHubObservation(
        dependency=dep,
        observed_at=NOW,
        outcome=status,
        checks=(Check(name="tests", status=status, head_sha=M),) if merged else (),
        pull_request=PullRequestObservation(
            target=TARGET,
            state=PullRequestState.MERGED if merged else PullRequestState.OPEN,
            merge_status=MergeStatus.MERGED if merged else MergeStatus.MERGEABLE,
            head_sha=dep.head_sha if isinstance(dep, PullRequestChecks) else B,
            merge_commit=M if merged else None,
        ),
    )


def make_engine(path, scripts, observations=(), *, policy=None, retries=None):
    services = AgentServices()
    conversation = ScriptConversation(scripts)
    github = FakeGitHubProvider(observations)
    store = SQLiteStore(path)
    engine = Engine(store, conversation, github, ScriptVerifier(), services, services)
    retries = retries or RetryPolicy()
    retries = RetryPolicy.model_validate(
        {**retries.model_dump(), "retry_initial_seconds": 0, "retry_max_seconds": 0}
    )
    engine.initialize("E", planning(), policy=policy, retries=retries)
    return engine, conversation, github


def run(coro):
    return asyncio.run(coro)


async def until(engine, predicate, limit=80):
    for _ in range(limit):
        state = await engine.tick("E")
        if predicate(state):
            return state
        assert state.control == Control.ACTIVE, state.diagnostic
    pytest.fail("execution did not reach expected state")


def test_full_lifecycle_restart_and_verified_evidence(tmp_path):
    first = PullRequestChecks(target=TARGET, head_sha=A)
    second = PullRequestChecks(target=TARGET, head_sha=B)
    post = PostMergeValidation(target=TARGET)
    evidence = AcceptanceEvidence(
        evidence_id="E1",
        criterion_id="C1",
        source=SOURCE,
        result=EvidenceResult.PASSED,
        observed_at=NOW,
        head_sha=M,
    )
    scripts = [
        waiting(first),
        waiting(second),
        lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks)),
        lambda p: ScriptedReply(
            report=report(
                p, AgentState.COMPLETE, milestone_completion_claim=True, evidence=(evidence,)
            )
        ),
    ]
    observations = (
        pr_obs(first, CheckStatus.PENDING),
        pr_obs(first, CheckStatus.FAILURE),
        pr_obs(second, CheckStatus.SUCCESS),
        pr_obs(post, CheckStatus.SUCCESS, merged=True),
    )
    engine, conversation, github = make_engine(
        tmp_path / "state.db",
        scripts,
        observations,
        policy=AuthorizationPolicy(
            merge=True,
            evidence_rules={"C1": EvidenceRule(repositories=("owner/repo",), checks=("tests",))},
        ),
    )

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.MONITORING)
        count = len(conversation.submissions)
        pending = await engine.tick("E")
        assert pending.phase == Phase.MONITORING
        assert len(conversation.submissions) == count
        restarted = Engine(
            SQLiteStore(tmp_path / "state.db"),
            conversation,
            github,
            ScriptVerifier(),
            AgentServices(),
            AgentServices(),
        )
        final = await until(restarted, lambda s: s.phase == Phase.COMPLETE)
        assert final.control == Control.ACTIVE
        assert len(conversation.submissions) == 4
        texts = [p.text for p in conversation.submissions]
        assert "Reassess" in texts[0] and "verified CI failure" in texts[1]
        assert "Review the PR" in texts[2] and "post-merge results" in texts[3]
        assert restarted.store.evidence("E") == (evidence,)
        assert not restarted.store.roadmap("P").tasks
        assert restarted.store.report("E")["counts"]["archived_tasks"] == 1
        assert restarted.store.checkpoint(final.checkpoint_id).unresolved_criteria == ()

    run(scenario())


def test_multiple_dependencies_and_event_dedup(tmp_path):
    d1 = WorkflowRun(repository="owner/repo", run_id=1, attempt=1, head_sha=A)
    d2 = WorkflowRun(repository="owner/repo", run_id=2, attempt=1, head_sha=B)

    def observation(dep, status):
        identity = ExecutionIdentity(
            repository=dep.repository, run_id=dep.run_id, attempt=1, head_sha=dep.head_sha
        )
        return GitHubObservation(
            dependency=dep,
            observed_at=NOW,
            outcome=status,
            runs=(WorkflowRunObservation(execution=identity, workflow_id=1, status=status),),
        )

    observations = (
        observation(d1, CheckStatus.SUCCESS),
        observation(d2, CheckStatus.RUNNING),
        observation(d2, CheckStatus.SUCCESS),
    )
    engine, conversation, _ = make_engine(
        tmp_path / "s.db",
        [waiting(d1, d2), lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks))],
        observations,
    )

    async def scenario():
        state = await until(engine, lambda s: s.phase == Phase.MONITORING)
        event = OrchestrationEvent(
            event_id="delivery-1",
            execution_id="E",
            sequence=1,
            occurred_at=NOW,
            payload=GitHubObserved(observation=observations[1]),
        )
        state = await engine.handle(event)
        assert state.phase == Phase.MONITORING
        assert (await engine.handle(event)).revision == state.revision
        assert len(conversation.submissions) == 1
        state = await engine.tick("E")
        assert state.phase == Phase.READY and len(state.results) == 2

    run(scenario())


def test_uncertain_submission_reconciles_without_resubmitting(tmp_path):
    engine, conversation, github = make_engine(
        tmp_path / "s.db",
        [
            lambda p: ScriptedReply(
                report=report(p, next_tasks=planning().tasks),
                uncertain_submission=True,
                reconciliation_polls=2,
                running_polls=1,
            )
        ],
    )

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.SUBMITTING and s.receipt is not None)
        restarted = Engine(
            SQLiteStore(tmp_path / "s.db"),
            conversation,
            github,
            ScriptVerifier(),
            AgentServices(),
            AgentServices(),
        )
        state = await until(restarted, lambda s: s.phase == Phase.READY)
        assert len(conversation.submissions) == 1
        assert state.stagnant_cycles == 1

    run(scenario())


def test_unsupported_claim_and_unrelated_task_are_paused(tmp_path):
    engine, _, _ = make_engine(
        tmp_path / "a.db",
        [
            lambda p: ScriptedReply(
                report=report(p, AgentState.COMPLETE, milestone_completion_claim=True)
            )
        ],
    )
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert "Unsupported" in state.diagnostic
    bad = planning().tasks[0].model_copy(update={"criterion_ids": ("other",)})
    # D1 rejects unrelated criteria during validation and bounded correction.
    engine, _, _ = make_engine(
        tmp_path / "b.db",
        [lambda p: ScriptedReply(report=report(p, next_tasks=(bad,))) for _ in range(4)],
        retries=RetryPolicy(corrections=1),
    )
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert "correction" in state.diagnostic


def test_stale_evidence_and_unapproved_source_rejected(tmp_path):
    dep = PostMergeValidation(target=TARGET, merge_commit=M)
    bad = AcceptanceEvidence(
        evidence_id="E1",
        criterion_id="C1",
        source=SOURCE,
        result=EvidenceResult.PASSED,
        observed_at=NOW,
        head_sha=A,
    )
    engine, _, _ = make_engine(
        tmp_path / "s.db",
        [
            waiting(dep),
            lambda p: ScriptedReply(
                report=report(
                    p, AgentState.COMPLETE, milestone_completion_claim=True, evidence=(bad,)
                )
            ),
        ],
        (pr_obs(dep, CheckStatus.SUCCESS, merged=True),),
        policy=AuthorizationPolicy(
            evidence_rules={"C1": EvidenceRule(repositories=("owner/repo",), checks=("tests",))}
        ),
    )
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert "Unsupported" in state.diagnostic
    assert not engine.store.evidence("E")


def test_no_progress_reassessment_then_pause(tmp_path):
    engine, conversation, _ = make_engine(
        tmp_path / "s.db",
        [lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks)) for _ in range(12)],
        retries=RetryPolicy(no_progress=2),
    )
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert "without verified progress" in state.diagnostic
    assert sum("Reassess the current project" in p.text for p in conversation.submissions) >= 2


def test_controls_ownership_policy_and_original_objectives(tmp_path):
    engine, _, _ = make_engine(tmp_path / "s.db", [])
    store = engine.store
    store.acquire("P", "other", 60)
    with pytest.raises(OwnershipError):
        run(engine.tick("E"))
    store.release("P", "other")
    engine.pause("E")
    assert run(engine.tick("E")).control == Control.PAUSED
    engine.resume("E")
    with pytest.raises(PermissionError):
        engine.change_roadmap("E", planning(), reason="Change")
    engine.authorize("E", AuthorizationPolicy(scope_changes=True), reason="Operator approval")
    changed = planning().model_copy(update={"revision": 1})
    engine.change_roadmap("E", changed, reason="Reprioritize")
    assert store.roadmap("P").objectives == planning().objectives
    altered = changed.model_copy(
        update={
            "revision": 2,
            "objectives": (planning().objectives[0].model_copy(update={"outcome": "Different"}),),
        }
    )
    with pytest.raises(ValueError, match="original objectives"):
        engine.change_roadmap("E", altered, reason="Attempt")
    engine.stop("E")
    with pytest.raises(ValueError, match="stopped"):
        engine.resume("E")


def test_merge_requires_authorization(tmp_path):
    dep = PullRequestChecks(target=TARGET, head_sha=A)
    engine, conversation, _ = make_engine(
        tmp_path / "s.db", [waiting(dep)], (pr_obs(dep, CheckStatus.SUCCESS),)
    )
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert "authorization" in state.diagnostic
    assert len(conversation.submissions) == 1
    engine.authorize("E", AuthorizationPolicy(merge=True), reason="Operator approved merge")
    engine.resume("E")
    assert run(engine.tick("E")).phase == Phase.READY


def test_bounded_context_after_long_journal(tmp_path):
    engine, conversation, _ = make_engine(
        tmp_path / "s.db", [lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks))]
    )
    store = engine.store
    with store.transaction() as db:
        db.executemany(
            "INSERT INTO journal(execution,event_id,kind,data) VALUES ('E',?,?,?)",
            ((f"old-{i}", "history", "x" * 1000) for i in range(10000)),
        )

    async def scenario():
        await until(engine, lambda s: s.stagnant_cycles == 1)
        assert len(conversation.submissions[0].text.encode()) < 16000
        assert "old-9999" not in conversation.submissions[0].text

    run(scenario())


def test_crash_after_submit_reconciles_durable_intent(tmp_path):
    engine, conversation, _ = make_engine(
        tmp_path / "s.db", [lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks))]
    )
    original = conversation.submit

    async def crash_once(cid, prompt):
        await original(cid, prompt)
        raise RuntimeError("simulated process interruption")

    conversation.submit = crash_once

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.SUBMITTING)
        with pytest.raises(RuntimeError, match="interruption"):
            await engine.tick("E")
        conversation.submit = original
        await until(engine, lambda s: s.phase == Phase.READY)
        assert len(conversation.submissions) == 1

    run(scenario())


def test_refresh_rejects_stale_or_unapproved_evidence(tmp_path):
    dep = PostMergeValidation(target=TARGET, merge_commit=M)
    evidence = AcceptanceEvidence(
        evidence_id="E1",
        criterion_id="C1",
        source=SOURCE,
        head_sha=M,
        result=EvidenceResult.PASSED,
        observed_at=NOW,
    )
    engine, _, github = make_engine(
        tmp_path / "s.db",
        [
            waiting(dep),
            lambda p: ScriptedReply(
                report=report(
                    p, AgentState.COMPLETE, milestone_completion_claim=True, evidence=(evidence,)
                )
            ),
        ],
        (pr_obs(dep, CheckStatus.SUCCESS, merged=True),),
        policy=AuthorizationPolicy(
            evidence_rules={"C1": EvidenceRule(repositories=("owner/repo",), checks=("tests",))}
        ),
    )
    original = github.observe
    calls = 0

    async def changed(dependency):
        nonlocal calls
        calls += 1
        if calls > 1:
            return pr_obs(dep, CheckStatus.FAILURE, merged=True)
        return await original(dependency)

    github.observe = changed
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert "Unsupported" in state.diagnostic
    assert not engine.store.evidence("E")


def test_unapproved_source_cannot_complete(tmp_path):
    dep = PostMergeValidation(target=TARGET, merge_commit=M)
    evidence = AcceptanceEvidence(
        evidence_id="E1",
        criterion_id="C1",
        source=SOURCE,
        head_sha=M,
        result=EvidenceResult.PASSED,
        observed_at=NOW,
    )
    engine, _, _ = make_engine(
        tmp_path / "s.db",
        [
            waiting(dep),
            lambda p: ScriptedReply(
                report=report(
                    p, AgentState.COMPLETE, milestone_completion_claim=True, evidence=(evidence,)
                )
            ),
        ],
        (pr_obs(dep, CheckStatus.SUCCESS, merged=True),),
    )
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert "Unsupported" in state.diagnostic


def test_repeated_uncertain_github_and_provider_limits_pause(tmp_path):
    dep = WorkflowRun(repository="owner/repo", run_id=1, attempt=1, head_sha=A)
    observation = GitHubObservation(dependency=dep, observed_at=NOW, outcome=CheckStatus.UNCERTAIN)
    engine, conversation, _ = make_engine(
        tmp_path / "s.db", [waiting(dep)], (observation,), retries=RetryPolicy(failures=2)
    )
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert "uncertain" in state.diagnostic
    assert len(conversation.submissions) == 1


def test_post_merge_requires_actual_merge(tmp_path):
    dep = PostMergeValidation(target=TARGET)
    # A provider cannot label an open PR as verified post-merge success.
    observation = pr_obs(dep, CheckStatus.UNCERTAIN).model_copy(
        update={"outcome": CheckStatus.SUCCESS}
    )
    engine, _, _ = make_engine(tmp_path / "s.db", [waiting(dep)], (observation,))
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert "merge commit" in state.diagnostic


def test_authorized_objective_change_preserves_original_record(tmp_path):
    engine, _, _ = make_engine(tmp_path / "s.db", [])
    engine.authorize("E", AuthorizationPolicy(scope_changes=True), reason="Approved scope revision")
    current = planning()
    objective = current.objectives[0].model_copy(update={"outcome": "Updated outcome"})
    changed = current.model_copy(update={"revision": 1, "objectives": (objective,)})
    engine.change_roadmap(
        "E", changed, reason="User approved objective amendment", change_objectives=True
    )
    with engine.store.transaction() as db:
        original = db.execute("SELECT objectives FROM projects WHERE product='P'").fetchone()[0]
        assert "Updated outcome" not in original
        assert db.execute("SELECT count(*) FROM objective_revisions").fetchone()[0] == 1
    assert engine.store.roadmap("P").objectives == (objective,)


def test_shared_coordinator_adapter(tmp_path):
    from dev_orchestrator.agent import make_context_package
    from dev_orchestrator.contracts.roadmap_v1 import ExecutionCheckpoint
    from dev_orchestrator.contracts.v1 import ExecutionState
    from dev_orchestrator.coordinator import CoordinatorAdapter

    services = AgentServices()
    store = SQLiteStore(tmp_path / "s.db")
    engine = Engine(
        store, ScriptConversation([]), FakeGitHubProvider(), ScriptVerifier(), services, services
    )
    roadmap = planning()
    cp = ExecutionCheckpoint(
        checkpoint_id="cp",
        execution_id="E",
        roadmap_revision=0,
        state_revision=0,
        created_at=NOW,
        summary="Start",
        unresolved_criteria=roadmap.milestones[0].acceptance_criteria,
    )
    context = make_context_package(
        roadmap, cp, package_id="pkg", objective_id="O1", milestone_id="M1", max_bytes=20000
    )
    adapter = CoordinatorAdapter(engine, roadmap)

    async def scenario():
        started = await adapter.start(ExecutionState(execution_id="E", updated_at=NOW), context)
        assert started.execution_id == "E"
        resumed = await adapter.resume("E")
        assert resumed.conversation_id
        cancelled = await adapter.cancel("E")
        assert cancelled.status.value == "cancelled"

    run(scenario())


def test_stop_cannot_be_bypassed_by_pause(tmp_path):
    engine, _, _ = make_engine(tmp_path / "s.db", [])
    engine.stop("E")
    with pytest.raises(ValueError):
        engine.pause("E")
    with pytest.raises(ValueError):
        engine.resume("E")


def test_offline_cli_example(tmp_path, capsys, monkeypatch):
    from pathlib import Path

    from dev_orchestrator.cli import main

    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root))
    db = str(tmp_path / "demo.db")
    assert (
        main(
            [
                "engine",
                "init",
                "demo",
                "--database",
                db,
                "--roadmap",
                str(root / "examples/engine-roadmap.json"),
                "--policy",
                str(root / "examples/engine-policy.json"),
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "engine",
                "run",
                "demo",
                "--database",
                db,
                "--factory",
                "examples.offline_adapter:create_engine",
                "--interval",
                "0",
                "--max-steps",
                "30",
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert main(["engine", "status", "demo", "--database", db]) == 0
    assert '"phase": "complete"' in capsys.readouterr().out


def test_remediation_budget_survives_conversation_submissions(tmp_path):
    first = WorkflowRun(repository="owner/repo", run_id=1, attempt=1, head_sha=A)
    second = WorkflowRun(repository="owner/repo", run_id=2, attempt=1, head_sha=B)

    def failed(dep):
        identity = ExecutionIdentity(
            repository=dep.repository, run_id=dep.run_id, attempt=1, head_sha=dep.head_sha
        )
        return GitHubObservation(
            dependency=dep,
            observed_at=NOW,
            outcome=CheckStatus.FAILURE,
            runs=(
                WorkflowRunObservation(
                    execution=identity, workflow_id=7, status=CheckStatus.FAILURE
                ),
            ),
        )

    engine, conversation, _ = make_engine(
        tmp_path / "s.db",
        [waiting(first), waiting(second)],
        (failed(first), failed(second)),
        retries=RetryPolicy(failures=2),
    )
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert "remediation budget" in state.diagnostic
    assert len(conversation.submissions) == 2


def test_provider_rate_limit_respects_retry_budget(tmp_path):
    from dev_orchestrator.contracts.v1 import FailureCode, ProviderError, ProviderFailure

    engine, conversation, _ = make_engine(tmp_path / "s.db", [], retries=RetryPolicy(failures=2))
    calls = 0

    async def limited(*, session_key):
        nonlocal calls
        calls += 1
        raise ProviderError(
            ProviderFailure(code=FailureCode.RATE_LIMITED, message="Rate limited", retryable=True)
        )

    conversation.open = limited
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert calls == 2 and "rate_limited" in state.diagnostic


def test_reported_pr_is_monitored_and_post_merge_requirements_added(tmp_path):
    from dev_orchestrator.contracts.v1 import ReferencedPullRequest

    check = PullRequestChecks(target=TARGET, head_sha=A)
    post = PostMergeValidation(target=TARGET, required_checks=("release",), workflow_ids=(9,))

    def with_pr(prompt):
        return ScriptedReply(
            report=report(
                prompt,
                next_tasks=planning().tasks,
                pull_requests=(
                    ReferencedPullRequest(
                        repository=TARGET.repository,
                        number=1,
                        url="https://github.com/owner/repo/pull/1",
                        head_sha=A,
                    ),
                ),
            )
        )

    engine, _, _ = make_engine(
        tmp_path / "s.db",
        [with_pr, lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks))],
        (pr_obs(check, CheckStatus.SUCCESS), pr_obs(post, CheckStatus.SUCCESS, merged=True)),
        policy=AuthorizationPolicy(
            merge=True, post_merge_checks=("release",), post_merge_workflows=(9,)
        ),
    )

    async def scenario():
        state = await until(engine, lambda s: s.phase == Phase.MONITORING)
        assert state.dependencies == (check,)
        state = await until(
            engine,
            lambda s: (
                s.phase == Phase.MONITORING and isinstance(s.dependencies[0], PostMergeValidation)
            ),
        )
        assert state.dependencies == (post,)

    run(scenario())


def test_old_observation_cannot_advance(tmp_path):
    from datetime import timedelta

    dep = WorkflowRun(repository="owner/repo", run_id=1, attempt=1, head_sha=A)
    identity = ExecutionIdentity(repository=dep.repository, run_id=1, attempt=1, head_sha=A)
    observation = GitHubObservation(
        dependency=dep,
        observed_at=NOW - timedelta(hours=1),
        outcome=CheckStatus.SUCCESS,
        runs=(
            WorkflowRunObservation(execution=identity, workflow_id=7, status=CheckStatus.SUCCESS),
        ),
    )
    engine, conversation, _ = make_engine(tmp_path / "s.db", [waiting(dep)], (observation,))
    state = run(until(engine, lambda s: s.control == Control.PAUSED))
    assert "stale" in state.diagnostic
    assert len(conversation.submissions) == 1


class ManualClock:
    def __init__(self):
        self.value = datetime.now(UTC)

    def now(self):
        return self.value

    def advance(self, seconds):
        from datetime import timedelta

        self.value += timedelta(seconds=seconds)


@pytest.mark.parametrize("by_url", [False, True])
def test_attach_existing_conversation_survives_restart(tmp_path, by_url):
    from dev_orchestrator.contracts.v1 import ConversationReference

    conversation = ScriptConversation(
        [lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks))]
    )
    existing = run(conversation.open(session_key="existing"))
    reference = (
        ConversationReference(url=existing.url)
        if by_url
        else ConversationReference(conversation_id=existing.conversation_id)
    )
    services = AgentServices()
    store = SQLiteStore(tmp_path / "s.db")
    engine = Engine(store, conversation, FakeGitHubProvider(), ScriptVerifier(), services, services)
    engine.initialize("E", planning(), attachment=reference)

    async def no_open(**kwargs):
        pytest.fail("An attached execution must not open a new conversation")

    conversation.open = no_open

    async def scenario():
        attached = await engine.tick("E")
        assert attached.conversation == existing and attached.attachment == reference
        restarted = Engine(
            SQLiteStore(tmp_path / "s.db"),
            conversation,
            FakeGitHubProvider(),
            ScriptVerifier(),
            services,
            services,
        )
        await until(restarted, lambda s: s.phase == Phase.READY and s.stagnant_cycles == 1)
        assert restarted.store.load("E").conversation == existing

    run(scenario())


def test_missing_attachment_does_not_open_new_conversation(tmp_path):
    from dev_orchestrator.contracts.v1 import ConversationReference

    services = AgentServices()
    engine = Engine(
        SQLiteStore(tmp_path / "s.db"),
        ScriptConversation([]),
        FakeGitHubProvider(),
        ScriptVerifier(),
        services,
        services,
    )
    engine.initialize("E", planning(), attachment=ConversationReference(conversation_id="missing"))
    state = run(engine.tick("E"))
    assert state.control == Control.PAUSED and state.conversation is None


@pytest.mark.parametrize(
    ("repository", "workflow", "check", "sha", "accepted"),
    [
        ("owner/repo", 7, CheckStatus.SUCCESS, A, True),
        ("owner/repo", 7, CheckStatus.SUCCESS, B, True),
        ("other/repo", 7, CheckStatus.SUCCESS, A, False),
        ("owner/repo", 8, CheckStatus.SUCCESS, A, False),
        ("owner/repo", 7, CheckStatus.FAILURE, A, False),
    ],
)
def test_dynamic_evidence_rules(tmp_path, repository, workflow, check, sha, accepted):
    dep = WorkflowRun(
        repository=repository, run_id=123 if sha == A else 456, attempt=1, head_sha=sha
    )
    identity = ExecutionIdentity(repository=repository, run_id=dep.run_id, attempt=1, head_sha=sha)
    observation = GitHubObservation(
        dependency=dep,
        observed_at=NOW,
        outcome=CheckStatus.SUCCESS,
        runs=(
            WorkflowRunObservation(
                execution=identity, workflow_id=workflow, status=CheckStatus.SUCCESS
            ),
        ),
        checks=(Check(name="tests", status=check, head_sha=sha),),
    )
    evidence = AcceptanceEvidence(
        evidence_id="ev",
        criterion_id="C1",
        source=f"https://github.com/{repository}/actions/runs/{dep.run_id}",
        head_sha=sha,
        result=EvidenceResult.PASSED,
        observed_at=NOW,
    )
    engine, _, _ = make_engine(
        tmp_path / "s.db",
        [
            waiting(dep),
            lambda p: ScriptedReply(
                report=report(
                    p, AgentState.COMPLETE, milestone_completion_claim=True, evidence=(evidence,)
                )
            ),
        ],
        (observation,),
        policy=AuthorizationPolicy(
            evidence_rules={
                "C1": EvidenceRule(
                    repositories=("owner/repo",), workflow_ids=(7,), checks=("tests",)
                )
            }
        ),
    )
    state = run(until(engine, lambda s: s.phase == Phase.COMPLETE or s.control == Control.PAUSED))
    assert (state.phase == Phase.COMPLETE) == accepted


def test_failure_routes_immediately_then_rechecks_pending(tmp_path):
    pending = WorkflowRun(repository="owner/repo", run_id=1, attempt=1, head_sha=A)
    failed = WorkflowRun(repository="owner/repo", run_id=2, attempt=1, head_sha=B)

    def obs(dep, status):
        identity = ExecutionIdentity(
            repository=dep.repository, run_id=dep.run_id, attempt=1, head_sha=dep.head_sha
        )
        return GitHubObservation(
            dependency=dep,
            observed_at=NOW,
            outcome=status,
            runs=(WorkflowRunObservation(execution=identity, workflow_id=7, status=status),),
        )

    engine, conversation, github = make_engine(
        tmp_path / "s.db",
        [
            waiting(pending, failed),
            lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks)),
        ],
        (
            obs(pending, CheckStatus.RUNNING),
            obs(pending, CheckStatus.SUCCESS),
            obs(failed, CheckStatus.FAILURE),
        ),
    )

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.MONITORING)
        routed = await engine.tick("E")
        assert routed.phase == Phase.READY and routed.deferred_dependencies == (pending,)
        assert routed.next_event == "ci_failed"
        assert len(conversation.submissions) == 1
        await until(engine, lambda s: s.phase == Phase.MONITORING)
        assert (await engine.tick("E")).phase == Phase.READY
        assert "verified CI failure" in conversation.submissions[1].text

    run(scenario())


@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("originally_pinned", [False, True])
def test_remediation_rechecks_and_pins_new_pr_head(tmp_path, changed, originally_pinned):
    dep = PullRequestChecks(target=TARGET, head_sha=A if originally_pinned else None)
    discovery = PullRequestChecks(target=TARGET)
    pinned = PullRequestChecks(target=TARGET, head_sha=B)

    def observation(selector, sha, outcome):
        result = pr_obs(PullRequestChecks(target=TARGET, head_sha=sha), outcome)
        return result.model_copy(update={"dependency": selector})

    engine, _, _ = make_engine(
        tmp_path / "remediation.db",
        [waiting(dep), waiting(dep)],
        (
            observation(dep, A, CheckStatus.FAILURE),
            observation(discovery, B if changed else A, CheckStatus.SUCCESS),
            observation(pinned, B, CheckStatus.SUCCESS),
        ),
    )

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.MONITORING)
        await until(engine, lambda s: s.next_event == "ci_failed")
        if changed:
            registered = await until(engine, lambda s: s.phase == Phase.MONITORING)
            assert registered.dependencies == (pinned,)
        else:
            paused = await until(engine, lambda s: s.control == Control.PAUSED)
            assert "new PR head" in paused.diagnostic

    run(scenario())


def test_elapsed_generation_deadline_and_resume_without_resubmission(tmp_path):
    engine, conversation, _ = make_engine(
        tmp_path / "s.db",
        [lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks), running_polls=5)],
        retries=RetryPolicy(generation_timeout_seconds=7200),
    )
    clock = ManualClock()
    engine.now = clock.now

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.GENERATING)
        clock.advance(1800)
        for _ in range(3):
            assert (await engine.tick("E")).control == Control.ACTIVE
        clock.advance(5401)
        paused = await engine.tick("E")
        assert paused.control == Control.PAUSED and "deadline" in paused.diagnostic
        engine.resume("E")
        await until(engine, lambda s: s.phase == Phase.READY)
        assert len(conversation.submissions) == 1

    run(scenario())


def test_github_deadline_is_persisted_and_does_not_claim_verified_timeout(tmp_path):
    dep = WorkflowRun(repository="owner/repo", run_id=1, attempt=1, head_sha=A)
    identity = ExecutionIdentity(repository=dep.repository, run_id=1, attempt=1, head_sha=A)
    observation = GitHubObservation(
        dependency=dep,
        observed_at=NOW,
        outcome=CheckStatus.RUNNING,
        runs=(
            WorkflowRunObservation(execution=identity, workflow_id=7, status=CheckStatus.RUNNING),
        ),
    )
    engine, conversation, github = make_engine(
        tmp_path / "s.db",
        [waiting(dep), lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks))],
        (observation,),
        retries=RetryPolicy(github_timeout_seconds=1800),
    )
    clock = ManualClock()
    engine.now = clock.now
    original = github.observe

    async def fresh(d):
        return (await original(d)).model_copy(update={"observed_at": clock.now()})

    github.observe = fresh

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.MONITORING)
        clock.advance(1801)
        restarted = Engine(
            SQLiteStore(tmp_path / "s.db"),
            conversation,
            github,
            ScriptVerifier(),
            AgentServices(),
            AgentServices(),
            now=clock.now,
        )
        state = await restarted.tick("E")
        assert state.phase == Phase.READY and state.next_event == "dependency_deadline"
        assert state.event_verification is None
        await until(restarted, lambda s: s.phase == Phase.READY and s.stagnant_cycles > 0)
        assert "outcome is still unverified" in conversation.submissions[1].text

    run(scenario())


def test_raw_malformed_response_uses_bounded_correction(tmp_path):
    engine, conversation, _ = make_engine(
        tmp_path / "s.db",
        [
            lambda p: ScriptedReply(raw_message="No structured footer"),
            lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks)),
        ],
    )
    state = run(until(engine, lambda s: s.phase == Phase.READY and s.stagnant_cycles == 1))
    assert state.control == Control.ACTIVE and len(conversation.submissions) == 2
    correction = conversation.submissions[1].text
    assert "Return only the corrected structured response" in correction
    assert "Reassess the current project" not in correction


def test_operator_can_reopen_exhausted_correction_without_resubmitting(tmp_path):
    engine, conversation, _ = make_engine(
        tmp_path / "correction.db",
        [lambda p: ScriptedReply(raw_message="No structured footer") for _ in range(3)],
        retries=RetryPolicy(corrections=1),
    )
    paused = run(until(engine, lambda s: s.control == Control.PAUSED))
    count = len(conversation.submissions)
    with pytest.raises(ValueError):
        engine.retry_correction(paused.execution_id, reason=" ")
    reopened = engine.retry_correction(paused.execution_id, reason="Fixed response instructions")
    assert reopened.control == Control.ACTIVE
    assert reopened.corrections == 0
    assert reopened.prompt == paused.prompt
    assert len(conversation.submissions) == count
    with pytest.raises(ValueError):
        engine.retry_correction(paused.execution_id, reason="Already active")


def test_retrieval_failure_retries_with_persisted_backoff_without_resubmission(tmp_path):
    from dev_orchestrator.contracts.v1 import FailureCode, ProviderFailure

    failure = ProviderFailure(code=FailureCode.RATE_LIMITED, message="Rate limited", retryable=True)
    engine, conversation, _ = make_engine(
        tmp_path / "s.db",
        [
            lambda p: ScriptedReply(
                report=report(p, next_tasks=planning().tasks), retrieval_failures=(failure, failure)
            )
        ],
    )
    # Configure real backoff on this persisted execution.
    state = engine.store.load("E")
    owner = "test"
    engine.store.acquire("P", owner, 60)
    engine.store.commit(
        state.model_copy(
            update={"retries": RetryPolicy(retry_initial_seconds=2, retry_max_seconds=8)}
        ),
        owner=owner,
        kind="test.policy",
    )
    engine.store.release("P", owner)
    clock = ManualClock()
    engine.now = clock.now

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.GENERATING)
        first = await engine.tick("E")
        assert first.failures == 1 and (first.retry_at - clock.now()).total_seconds() == 2
        assert (await engine.tick("E")).revision == first.revision
        clock.advance(2)
        second = await engine.tick("E")
        assert second.failures == 2 and (second.retry_at - clock.now()).total_seconds() == 4
        clock.advance(4)
        await until(engine, lambda s: s.phase == Phase.READY)
        assert len(conversation.submissions) == 1

    run(scenario())


def test_submission_transport_timeout_reconciles_without_replay(tmp_path):
    engine, conversation, _ = make_engine(
        tmp_path / "s.db",
        [lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks))],
        retries=RetryPolicy(transport_timeout_seconds=0.02),
    )
    original = conversation.submit

    async def slow_ack(cid, prompt):
        await original(cid, prompt)
        await asyncio.sleep(1)

    conversation.submit = slow_ack

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.SUBMITTING)
        uncertain = await engine.tick("E")
        assert uncertain.phase == Phase.SUBMITTING and uncertain.submission_attempts == 1
        await until(engine, lambda s: s.phase == Phase.READY)
        assert len(conversation.submissions) == 1

    run(scenario())


def test_dynamic_pr_evidence_requires_approved_check_and_merge(tmp_path):
    target = GitHubTarget(repository="owner/repo", pull_request=987)
    dep = PostMergeValidation(target=target, merge_commit=M)
    observation = GitHubObservation(
        dependency=dep,
        observed_at=NOW,
        outcome=CheckStatus.SUCCESS,
        pull_request=PullRequestObservation(
            target=target,
            state=PullRequestState.MERGED,
            merge_status=MergeStatus.MERGED,
            head_sha=A,
            merge_commit=M,
        ),
        checks=(Check(name="tests", status=CheckStatus.SUCCESS, head_sha=M),),
    )
    evidence = AcceptanceEvidence(
        evidence_id="ev",
        criterion_id="C1",
        source="https://github.com/owner/repo/pull/987",
        head_sha=M,
        result=EvidenceResult.PASSED,
        observed_at=NOW,
    )
    engine, _, _ = make_engine(
        tmp_path / "s.db",
        [
            waiting(dep),
            lambda p: ScriptedReply(
                report=report(
                    p, AgentState.COMPLETE, milestone_completion_claim=True, evidence=(evidence,)
                )
            ),
        ],
        (observation,),
        policy=AuthorizationPolicy(
            evidence_rules={"C1": EvidenceRule(repositories=("owner/repo",), checks=("tests",))}
        ),
    )
    state = run(until(engine, lambda s: s.phase == Phase.COMPLETE))
    assert state.control == Control.ACTIVE and engine.store.evidence("E") == (evidence,)


def test_provider_retry_after_is_respected_even_above_budget(tmp_path):
    from dev_orchestrator.contracts.v1 import FailureCode, ProviderError, ProviderFailure

    engine, conversation, _ = make_engine(tmp_path / "s.db", [])
    clock = ManualClock()
    engine.now = clock.now

    async def limited(*, session_key):
        raise ProviderError(
            ProviderFailure(
                code=FailureCode.RATE_LIMITED,
                message="Wait",
                retryable=True,
                retry_after_seconds=120,
            )
        )

    conversation.open = limited
    state = run(engine.tick("E"))
    assert state.control == Control.PAUSED and state.retry_at > clock.now()
    engine.resume("E")
    delayed = run(engine.tick("E"))
    assert delayed.conversation is None and delayed.retry_at > clock.now()


def test_invalid_response_failure_with_raw_text_can_be_corrected(tmp_path):
    from dev_orchestrator.contracts.v1 import (
        AgentResponse,
        FailureCode,
        ProviderFailure,
        ResponseStatus,
    )

    engine, conversation, _ = make_engine(
        tmp_path / "s.db",
        [
            lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks)),
            lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks)),
        ],
    )
    original = conversation.retrieve

    async def raw(cid, rid):
        if len(conversation.submissions) == 1:
            return AgentResponse(
                conversation_id=cid,
                request_id=rid,
                status=ResponseStatus.FAILED,
                text="Broken JSON",
                failure=ProviderFailure(
                    code=FailureCode.INVALID_RESPONSE, message="Cannot parse", retryable=False
                ),
            )
        return await original(cid, rid)

    conversation.retrieve = raw
    run(until(engine, lambda s: s.phase == Phase.READY and s.stagnant_cycles == 1))
    assert len(conversation.submissions) == 2


def test_legacy_exact_sources_do_not_grant_new_permissions():
    policy = AuthorizationPolicy.model_validate({"criterion_sources": {"C1": [SOURCE]}})
    assert not policy.evidence_rules
    assert policy.legacy_criterion_sources["C1"] == (SOURCE,)


def test_generation_can_poll_beyond_old_count_limit(tmp_path):
    engine, conversation, _ = make_engine(
        tmp_path / "s.db",
        [lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks), running_polls=130)],
        retries=RetryPolicy(generation_timeout_seconds=7200),
    )
    clock = ManualClock()
    engine.now = clock.now

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.GENERATING)
        for _ in range(130):
            state = await engine.tick("E")
            assert state.control == Control.ACTIVE and state.phase == Phase.GENERATING
        clock.advance(1800)
        await until(engine, lambda s: s.phase == Phase.READY)
        assert len(conversation.submissions) == 1

    run(scenario())


@pytest.mark.parametrize("raise_uncertain", [False, True])
def test_confirmed_non_submission_exhausts_attempt_budget_and_honors_delay(
    tmp_path, raise_uncertain
):
    from dev_orchestrator.contracts.v1 import (
        FailureCode,
        ProviderError,
        ProviderFailure,
        SubmissionCertainty,
        SubmissionReceipt,
    )

    engine, conversation, github = make_engine(tmp_path / "s.db", [])
    state = engine.store.load("E")
    engine.store.acquire("P", "test", 60)
    engine.store.commit(
        state.model_copy(
            update={
                "retries": RetryPolicy(
                    reconciliation=3, retry_initial_seconds=0, retry_max_seconds=60
                )
            }
        ),
        owner="test",
        kind="test.policy",
    )
    engine.store.release("P", "test")
    clock = ManualClock()
    engine.now = clock.now
    submitted_at = []
    confirmed_at = []

    async def reconcile(cid, rid):
        if not submitted_at:
            return SubmissionReceipt(
                conversation_id=cid, request_id=rid, certainty=SubmissionCertainty.NOT_SUBMITTED
            )
        confirmed_at.append(clock.now())
        return SubmissionReceipt(
            conversation_id=cid,
            request_id=rid,
            certainty=SubmissionCertainty.NOT_SUBMITTED,
            failure=ProviderFailure(
                code=FailureCode.RATE_LIMITED,
                message="Retry later",
                retryable=True,
                retry_after_seconds=10,
            ),
        )

    async def submit(cid, prompt):
        if confirmed_at:
            assert (clock.now() - confirmed_at[-1]).total_seconds() >= 10
        submitted_at.append(clock.now())
        failure = ProviderFailure(
            code=FailureCode.TIMEOUT,
            message="Acknowledgement lost",
            retryable=True,
            submission=SubmissionCertainty.UNCERTAIN,
            retry_after_seconds=4,
        )
        if raise_uncertain:
            raise ProviderError(failure)
        return SubmissionReceipt(
            conversation_id=cid,
            request_id=prompt.request_id,
            certainty=SubmissionCertainty.UNCERTAIN,
            failure=failure,
        )

    conversation.reconcile = reconcile
    conversation.submit = submit

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.SUBMITTING)
        first = await engine.tick("E")
        assert first.submission_attempts == 1
        assert first.retry_at == clock.now() + __import__("datetime").timedelta(seconds=4)
        assert (await engine.tick("E")).revision == first.revision
        clock.advance(4)
        deferred = await engine.tick("E")
        assert deferred.receipt.certainty == SubmissionCertainty.NOT_SUBMITTED
        assert len(submitted_at) == 1
        # A restart must retain both the attempt count and the retry restriction.
        restarted = Engine(
            SQLiteStore(tmp_path / "s.db"),
            conversation,
            github,
            ScriptVerifier(),
            AgentServices(),
            AgentServices(),
            now=clock.now,
        )
        assert (await restarted.tick("E")).revision == deferred.revision
        clock.advance(10)
        second = await restarted.tick("E")
        assert second.submission_attempts == 2 and len(submitted_at) == 2
        clock.advance(4)
        deferred = await restarted.tick("E")
        assert len(submitted_at) == 2
        clock.advance(10)
        third = await restarted.tick("E")
        assert third.submission_attempts == 3 and len(submitted_at) == 3
        clock.advance(4)
        paused = await restarted.tick("E")
        assert paused.control == Control.PAUSED and "budget exhausted" in paused.diagnostic
        assert len(submitted_at) == 3
        restarted.resume("E")
        clock.advance(60)
        assert (await restarted.tick("E")).control == Control.PAUSED
        assert len(submitted_at) == 3

    run(scenario())
