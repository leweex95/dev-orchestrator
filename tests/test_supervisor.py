import asyncio
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dev_orchestrator.agent import AgentServices
from dev_orchestrator.contracts.roadmap_v1 import ActiveRoadmap
from dev_orchestrator.contracts.v1 import FailureCode, ProviderError, ProviderFailure
from dev_orchestrator.engine import Engine
from dev_orchestrator.engine_models import Control
from dev_orchestrator.providers.fakes import FakeConversationProvider
from dev_orchestrator.storage import OwnershipError
from dev_orchestrator.supervisor import AccountLimits, Project, Supervisor, Window


def setup_projects(tmp_path):
    supervisor = Supervisor(tmp_path)
    roadmap = ActiveRoadmap.model_validate_json(
        Path("examples/engine-roadmap.json").read_text("utf-8")
    )
    for name in ("alpha", "beta"):
        Engine(supervisor.store, None, None, None, None, None).initialize(
            name, roadmap.model_copy(update={"product": name})
        )
        supervisor.register(
            Project(execution_id=name, repositories=(f"owner/{name}",), factory="fixture:create")
        )
    return supervisor


def test_repository_and_planning_isolation(tmp_path):
    supervisor = setup_projects(tmp_path)
    roadmap = supervisor.store.roadmap("beta").model_copy(update={"product": "gamma"})
    Engine(supervisor.store, None, None, None, None, None).initialize("gamma", roadmap)
    with pytest.raises(ValueError, match="already assigned"):
        supervisor.register(
            Project(execution_id="gamma", repositories=("OWNER/ALPHA",), factory="fixture:create")
        )
    assert supervisor.store.roadmap("alpha").product == "alpha"
    assert supervisor.store.roadmap("beta").product == "beta"
    engine = Engine(supervisor.store, None, None, None, None, None)
    engine.pause("alpha")
    assert supervisor.store.load("beta").control == Control.ACTIVE
    engine.resume("alpha")


def test_restart_and_exclusion(tmp_path):
    supervisor = setup_projects(tmp_path)
    reopened = Supervisor(tmp_path)
    with supervisor.guard(), pytest.raises(OwnershipError), reopened.guard():
        pass
    assert len(reopened.projects()) == 2


def test_fair_scheduling_and_failure_isolation(tmp_path):
    supervisor = setup_projects(tmp_path)
    seen = []

    class Worker:
        conversation = None

        async def tick(self, key):
            seen.append(key)
            await asyncio.sleep(0)
            if key == "alpha":
                raise RuntimeError("offline")
            return supervisor.store.load(key)

    asyncio.run(supervisor.run(lambda _: lambda store: Worker(), rounds=2, interval=0))
    assert seen == ["alpha", "beta", "beta"]
    assert supervisor.store.load("alpha").control == Control.PAUSED
    assert supervisor.store.load("beta").control == Control.ACTIVE
    assert Supervisor(tmp_path).report()["alpha"]["unresolved_blockers"] == 1


def test_idle_polling_does_not_count_as_progress(tmp_path):
    supervisor = setup_projects(tmp_path)
    seen = []

    class IdleWorker:
        conversation = None

        async def tick(self, key):
            return supervisor.store.load(key)

    async def run():
        task = asyncio.create_task(
            supervisor.run(lambda _: lambda store: IdleWorker(), interval=0.01,
                           on_tick=seen.append)
        )
        try:
            await asyncio.sleep(0.06)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(run())
    assert seen == []


def test_window_overnight():
    window = Window(start_hour=22, end_hour=6)
    assert window.contains(datetime(2026, 1, 1, 23, tzinfo=UTC))
    assert window.contains(datetime(2026, 1, 2, 5, tzinfo=UTC))
    assert not window.contains(datetime(2026, 1, 2, 6, tzinfo=UTC))


def test_restart_after_committed_step(tmp_path):
    supervisor = setup_projects(tmp_path)

    def factory(store):
        services = AgentServices()
        return Engine(store, FakeConversationProvider(), None, None, services, services)

    asyncio.run(supervisor.run(lambda _: factory, rounds=1, interval=0))
    first = supervisor.store.load("alpha")
    assert first.conversation is not None
    reopened = Supervisor(tmp_path)
    asyncio.run(reopened.run(lambda _: factory, rounds=1, interval=0))
    assert reopened.store.load("alpha").conversation == first.conversation
    assert reopened.store.load("alpha").revision > first.revision


def test_process_death_releases_supervisor_lock(tmp_path):
    supervisor = setup_projects(tmp_path)
    code = (
        "import os,sys; from pathlib import Path; "
        "from dev_orchestrator.supervisor import Supervisor; "
        "s=Supervisor(Path(sys.argv[1])); guard=s.guard(); guard.__enter__(); os._exit(7)"
    )
    process = subprocess.run([sys.executable, "-c", code, str(tmp_path)], check=False)
    assert process.returncode == 7
    with Supervisor(tmp_path).guard():
        assert supervisor.store.load("alpha").control == Control.ACTIVE


def test_shared_limits_survive_restart_and_exhaustion(tmp_path):
    supervisor = setup_projects(tmp_path)
    supervisor.configure_account(
        "default",
        AccountLimits(
            max_active_generations=1,
            max_concurrent_calls=1,
            max_submission_attempts=3,
            retry_budget=1,
        ),
    )
    assert supervisor.reserve_generation("default", "alpha")
    reopened = Supervisor(tmp_path)
    assert not reopened.reserve_generation("default", "beta")
    reopened.release_generation("alpha")
    assert reopened.reserve_generation("default", "beta")
    assert reopened.charge_submission("default", "alpha", "request-a")
    assert reopened.charge_submission("default", "alpha", "request-a")
    assert reopened.charge_submission("default", "beta", "request-b")
    assert not reopened.charge_submission("default", "beta", "request-b")
    assert not reopened.charge_submission("default", "alpha", "request-a")
    reopened.restrict("default", 60)
    assert supervisor.cooldown("default") == reopened.cooldown("default")
    assert supervisor.cooldown("other") is None


def test_continuous_scheduler_does_not_wait_for_slow_project(tmp_path):
    supervisor = setup_projects(tmp_path)

    async def scenario():
        release = asyncio.Event()
        fast_ticks = 0

        class Worker:
            conversation = None

            async def tick(self, key):
                nonlocal fast_ticks
                if key == "alpha":
                    await release.wait()
                else:
                    fast_ticks += 1
                    if fast_ticks == 3:
                        release.set()
                return supervisor.store.load(key)

        task = asyncio.create_task(supervisor.run(lambda _: lambda store: Worker(), interval=0.001))
        try:
            await asyncio.wait_for(release.wait(), 2)
            assert fast_ticks >= 3
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_service_order_survives_restart(tmp_path):
    supervisor = setup_projects(tmp_path)
    supervisor.served("alpha")
    reopened = Supervisor(tmp_path)
    assert [p.execution_id for p in reopened.scheduling_order(reopened.projects())] == [
        "beta",
        "alpha",
    ]


def test_rate_limit_propagates_before_next_account_call(tmp_path):
    supervisor = setup_projects(tmp_path)
    supervisor.configure_account("default", AccountLimits(max_concurrent_calls=1))
    calls = []

    class Provider:
        async def open(self, **kwargs):
            calls.append(kwargs)
            raise ProviderError(
                ProviderFailure(
                    code=FailureCode.RATE_LIMITED,
                    message="limited",
                    retryable=True,
                    retry_after_seconds=120,
                )
            )

    class Worker:
        def __init__(self):
            self.conversation = Provider()

        async def tick(self, key):
            try:
                await self.conversation.open(session_key=key)
            except ProviderError:
                pass
            return supervisor.store.load(key)

    asyncio.run(supervisor.run(lambda _: lambda store: Worker(), rounds=1, interval=0))
    assert len(calls) == 1
    assert Supervisor(tmp_path).cooldown("default") is not None
