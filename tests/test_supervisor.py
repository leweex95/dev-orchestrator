import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dev_orchestrator.agent import AgentServices
from dev_orchestrator.contracts.roadmap_v1 import ActiveRoadmap
from dev_orchestrator.engine import Engine
from dev_orchestrator.engine_models import Control
from dev_orchestrator.providers.fakes import FakeConversationProvider
from dev_orchestrator.storage import OwnershipError
from dev_orchestrator.supervisor import Project, Supervisor, Window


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
