import asyncio
from datetime import UTC, datetime

import pytest

from dev_orchestrator.agent import AgentServices
from dev_orchestrator.context import build_handover
from dev_orchestrator.contracts.github_v1 import RepositorySnapshot
from dev_orchestrator.contracts.roadmap_v1 import ActiveRoadmap, ExecutionCheckpoint
from dev_orchestrator.contracts.v1 import (
    AgentReport,
    AgentResponse,
    AgentState,
    FailureCode,
    NextAction,
    ProviderFailure,
    RequestResolution,
    RequestResolutionStatus,
    ResponseStatus,
)
from dev_orchestrator.contracts.work_v1 import (
    AcceptanceCriterion,
    ArchitecturalDecision,
    MilestoneDefinition,
    ProductObjective,
    RoadmapTask,
)
from dev_orchestrator.engine import Engine
from dev_orchestrator.engine_models import (
    AuthorizationPolicy,
    Control,
    Phase,
    RetryPolicy,
    RolloverStage,
)
from dev_orchestrator.github_monitor import GitHubMonitorConfig, ReadOnlyGitHubMonitor
from dev_orchestrator.providers.fakes import (
    FakeConversationProvider,
    FakeGitHubProvider,
    ScriptedReply,
)
from dev_orchestrator.storage import SQLiteStore


class Crash(BaseException):
    pass


def roadmap():
    criterion = AcceptanceCriterion(criterion_id="C1", description="Tests pass")
    return ActiveRoadmap(
        product="product",
        objectives=(
            ProductObjective(
                objective_id="O1", title="Product", outcome="Ship", constraints=("Offline",)
            ),
        ),
        milestones=(
            MilestoneDefinition(
                milestone_id="M1",
                objective_id="O1",
                title="Milestone",
                acceptance_criteria=(criterion,),
            ),
        ),
        tasks=(
            RoadmapTask(
                task_id="T1",
                objective_id="O1",
                milestone_id="M1",
                title="Implement",
                rationale="Meet C1",
                criterion_ids=("C1",),
                depends_on=("old",),
            ),
        ),
        completed_dependency_ids=("old",),
    )


def failure(code, retryable=False):
    return ProviderFailure(code=code, message=code.value, retryable=retryable)


class FaultProvider(FakeConversationProvider):
    def __init__(self, scripts):
        super().__init__()
        self.scripts = scripts
        self.submissions = []
        self.crash_open = False
        self.crash_submit = False

    async def open(self, *, session_key):
        result = await super().open(session_key=session_key)
        if self.crash_open and session_key == "E:1":
            self.crash_open = False
            raise Crash()
        return result

    async def submit(self, conversation_id, prompt):
        key = (conversation_id, prompt.request_id)
        if key not in self._requests:
            index = len(self.submissions)
            self.submissions.append(key)
            self._replies.append(self.scripts.get(index, ScriptedReply()))
        receipt = await super().submit(conversation_id, prompt)
        if self.crash_submit and conversation_id == "conversation-2":
            self.crash_submit = False
            raise Crash()
        return receipt


def exhausted(status=RequestResolutionStatus.TERMINATED):
    return ScriptedReply(failure=failure(FailureCode.CONTEXT_EXHAUSTED), resolution=status)


def make_engine(path, provider):
    services = AgentServices()
    snapshot = RepositorySnapshot(
        repository="owner/repo",
        default_branch="master",
        head_sha="a" * 40,
        observed_at=datetime.now(UTC),
    )
    return Engine(
        SQLiteStore(path),
        provider,
        FakeGitHubProvider(snapshots=(snapshot,)),
        None,
        services,
        services,
    )


async def drive(engine, predicate, limit=80):
    for _ in range(limit):
        state = await engine.tick("E")
        if predicate(state):
            return state
        assert state.control == Control.ACTIVE, state.diagnostic
    pytest.fail("Expected state was not reached")


def initialize(engine):
    engine.initialize(
        "E",
        roadmap(),
        retries=RetryPolicy(retry_initial_seconds=0, retry_max_seconds=0),
        policy=AuthorizationPolicy(rollover_repositories=("owner/repo",)),
    )


def test_multiple_rollovers_preserve_obligations(tmp_path):
    async def scenario():
        provider = FaultProvider(
            {
                0: exhausted(),
                1: ScriptedReply(
                    failure=failure(FailureCode.CONVERSATION_INACCESSIBLE),
                    resolution=RequestResolutionStatus.TERMINATED,
                ),
            }
        )
        engine = make_engine(tmp_path / "state.db", provider)
        initialize(engine)
        state = await drive(
            engine,
            lambda s: s.conversation_generation == 2 and s.rollover.stage == RolloverStage.COMPLETE,
        )
        assert state.rollover.package.objectives == roadmap().objectives
        assert state.rollover.package.tasks[0].criterion_ids == ("C1",)
        assert state.rollover.package.checkpoint.unresolved_criteria[0].criterion_id == "C1"
        assert state.rollover.package.completed_dependency_ids == ("old",)
        assert state.rollover.package.repository_snapshots[0].head_sha == "a" * 40
        history = engine.store.rollover_history("E")
        assert len(history) == 2
        assert (
            history[0]["successor"]["conversation_id"]
            == history[1]["predecessor"]["conversation_id"]
        )
        assert len(set(provider.submissions)) == 3

    asyncio.run(scenario())


@pytest.mark.parametrize("crash_point", ["open", "submit"])
def test_crash_recovery_does_not_duplicate(tmp_path, crash_point):
    async def scenario():
        provider = FaultProvider({0: exhausted()})
        provider.crash_open = crash_point == "open"
        provider.crash_submit = crash_point == "submit"
        path = tmp_path / "state.db"
        engine = make_engine(path, provider)
        initialize(engine)
        with pytest.raises(Crash):
            await drive(engine, lambda s: False)
        engine = make_engine(path, provider)
        await drive(engine, lambda s: s.rollover and s.rollover.stage == RolloverStage.COMPLETE)
        assert len(provider._conversations) == 2
        assert len(provider.submissions) == 2
        assert len(set(provider.submissions)) == 2

    asyncio.run(scenario())


def test_temporary_outage_keeps_conversation(tmp_path):
    async def scenario():
        provider = FaultProvider(
            {
                0: ScriptedReply(
                    retrieval_failures=(failure(FailureCode.UNAVAILABLE, retryable=True),)
                )
            }
        )
        engine = make_engine(tmp_path / "state.db", provider)
        initialize(engine)
        state = await drive(engine, lambda s: s.report is not None)
        assert state.conversation_generation == 0
        assert state.rollover is None
        assert len(provider._conversations) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "resolution", [RequestResolutionStatus.UNKNOWN, RequestResolutionStatus.PENDING]
)
def test_unresolved_request_never_rolls_or_replays(tmp_path, resolution):
    async def scenario():
        provider = FaultProvider({0: exhausted(resolution)})
        engine = make_engine(tmp_path / "state.db", provider)
        initialize(engine)
        state = await drive(
            engine,
            lambda s: (
                s.control == Control.PAUSED
                or s.diagnostic == "Waiting for outstanding request resolution"
            ),
        )
        assert state.phase == Phase.GENERATING
        assert state.prompt is not None
        assert state.rollover is None
        assert len(provider.submissions) == len(provider._conversations) == 1

    asyncio.run(scenario())


def test_history_does_not_expand_handover_and_obligations_remain():
    plan = roadmap()
    checkpoint = ExecutionCheckpoint(
        checkpoint_id="cp",
        execution_id="E",
        roadmap_revision=0,
        state_revision=0,
        created_at=datetime.now(UTC),
        summary="Verified progress",
        current_milestones=plan.milestones,
        unresolved_criteria=plan.milestones[0].acceptance_criteria,
        decisions=(
            ArchitecturalDecision(decision_id="D1", decision="SQLite", rationale="Durability"),
        ),
        completed_task_ids=tuple(f"old-{i}" for i in range(10000)),
    )
    package = build_handover(plan, checkpoint, package_id="pkg", request_id="req", max_bytes=8000)
    assert len(package.model_dump_json().encode()) <= 8000
    assert not package.checkpoint.completed_task_ids
    assert package.checkpoint.decisions == checkpoint.decisions
    assert package.tasks == plan.tasks
    assert package.checkpoint.unresolved_criteria == checkpoint.unresolved_criteria
    assert package.objectives == plan.objectives
    with pytest.raises(ValueError):
        build_handover(plan, checkpoint, package_id="pkg", request_id="req", max_bytes=100)


def test_recovered_response_is_processed_in_original_conversation(tmp_path):
    class RecoveringProvider(FaultProvider):
        async def resolve_request(self, conversation_id, request_id):
            prompt = self._requests[(conversation_id, request_id)][0]
            report = AgentReport(
                schema_version="1.0",
                request_id=request_id,
                objective_id=prompt.objective_id,
                milestone_id=prompt.milestone_id,
                state=AgentState.READY,
                next_action=NextAction.CONTINUE,
                summary="Recovered",
                rationale="Continue",
                next_tasks=(
                    RoadmapTask(
                        task_id="T1",
                        objective_id=prompt.objective_id,
                        milestone_id=prompt.milestone_id,
                        title="Implement",
                        rationale="Meet C1",
                        criterion_ids=("C1",),
                        deliverable="Feature",
                        expected_contribution="Ship",
                        acceptance_checks=("Tests pass",),
                        blocker_removal="Unblocks release",
                        effort="Small",
                    ),
                ),
            )
            return RequestResolution(
                conversation_id=conversation_id,
                request_id=request_id,
                status=RequestResolutionStatus.COMPLETED,
                response=AgentResponse(
                    conversation_id=conversation_id,
                    request_id=request_id,
                    status=ResponseStatus.COMPLETED,
                    report=report,
                ),
            )

    async def scenario():
        provider = RecoveringProvider({0: exhausted()})
        engine = make_engine(tmp_path / "state.db", provider)
        initialize(engine)
        state = await drive(engine, lambda s: s.report is not None)
        assert state.report.summary == "Recovered"
        assert state.rollover is None
        assert len(provider.submissions) == 1

    asyncio.run(scenario())


def test_read_only_repository_snapshot_checks_identity():
    class Rest:
        config = GitHubMonitorConfig()
        wrong_repo = False

        async def get(self, endpoint):
            if endpoint == "repos/owner/repo":
                return {"full_name": "owner/repo", "default_branch": "main"}
            assert endpoint == "repos/owner/repo/branches/main"
            return {"name": "main", "commit": {"sha": "a" * 40}}

        async def pages(self, endpoint, key):
            assert endpoint == "repos/owner/repo/pulls?state=open"
            return [
                {
                    "number": 7,
                    "head": {"sha": "b" * 40},
                    "base": {
                        "sha": "a" * 40,
                        "repo": {"full_name": "other/repo" if self.wrong_repo else "owner/repo"},
                    },
                }
            ]

    async def scenario():
        rest = Rest()
        monitor = ReadOnlyGitHubMonitor(rest)
        snapshot = await monitor.snapshot("owner/repo")
        assert snapshot.open_pull_requests[0].number == 7
        rest.wrong_repo = True
        from dev_orchestrator.contracts.v1 import ProviderError

        with pytest.raises(ProviderError):
            await monitor.snapshot("owner/repo")

    asyncio.run(scenario())


def test_missing_repository_verification_blocks_handover(tmp_path):
    async def scenario():
        provider = FaultProvider({0: exhausted()})
        engine = make_engine(tmp_path / "state.db", provider)
        engine.github.snapshots.clear()
        initialize(engine)
        state = await drive(engine, lambda s: s.control == Control.PAUSED)
        assert "repository verification failed" in state.diagnostic
        assert len(provider.submissions) == 1
        assert state.rollover.stage == RolloverStage.OPENING

    asyncio.run(scenario())


def test_explicit_rollover_after_completed_response(tmp_path):
    class RequestRollover(FaultProvider):
        async def retrieve(self, conversation_id, request_id):
            response = await super().retrieve(conversation_id, request_id)
            if conversation_id == "conversation-1":
                report = response.report.model_copy(update={"next_action": NextAction.ROLLOVER})
                return response.model_copy(update={"report": report})
            return response

    async def scenario():
        provider = RequestRollover({})
        engine = make_engine(tmp_path / "state.db", provider)
        initialize(engine)
        state = await drive(
            engine, lambda s: s.rollover and s.rollover.stage == RolloverStage.COMPLETE
        )
        assert state.rollover.reason == "agent_requested"
        assert len(provider.submissions) == 2

    asyncio.run(scenario())
