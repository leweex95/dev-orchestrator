import asyncio
from types import SimpleNamespace

import pytest

from dev_orchestrator.contracts.response_protocol import format_agent_message
from dev_orchestrator.contracts.v1 import AgentReport, AgentResponse, Prompt, ResponseStatus
from dev_orchestrator.live_factory import DevelopmentConfig
from dev_orchestrator.patch_executor import PatchAuthorization
from dev_orchestrator.providers.development import DevelopmentProvider


def test_authorized_patch_is_correlated_and_recovered(tmp_path):
    prompt = Prompt(
        request_id="r1",
        objective_id="O1",
        milestone_id="M1",
        text="Work",
        execution_id="alpha",
        task_id="T1",
        development_event=True,
    )
    auth = PatchAuthorization("owner/repo", "main", ("src",), (("pytest",),))
    report = AgentReport(
        schema_version="1.0",
        request_id="r1",
        objective_id="O1",
        milestone_id="M1",
        state="ready_for_next_task",
        next_action="continue",
        summary="Patch",
        rationale="Task",
    )
    message = format_agent_message(
        "BEGIN_ORCHESTRATOR_PATCH\n```diff\nexample\n```\nEND_ORCHESTRATOR_PATCH", report
    )

    class Transport:
        async def submit(self, conversation, outgoing):
            self.outgoing = outgoing
            return "accepted"

        async def retrieve(self, conversation, request):
            return AgentResponse(
                conversation_id=conversation,
                request_id=request,
                status=ResponseStatus.COMPLETED,
                text=message,
            )

    transport = Transport()
    provider = DevelopmentProvider(transport, tmp_path, {("alpha", "T1"): auth}, {})
    provider.bind_project(SimpleNamespace(execution_id="alpha", repositories=("owner/repo",)))
    provider.executor.execute = lambda *args: {
        "url": "https://github.com/owner/repo/pull/1",
        "headRefOid": "a" * 40,
    }

    async def run():
        await provider.submit("c1", prompt)
        assert "BEGIN_ORCHESTRATOR_PATCH" in transport.outgoing.text
        response = await provider.retrieve("c1", "r1")
        assert response.report.pull_requests[0].number == 1
        await provider.submit("c1", prompt)

    asyncio.run(run())
    with pytest.raises(ValueError, match="outside project"):
        provider.bind_project(SimpleNamespace(execution_id="alpha", repositories=("owner/other",)))


def test_development_config_validates_grants(tmp_path):
    config = DevelopmentConfig.model_validate(
        {
            "directory": str(tmp_path),
            "grants": [
                {
                    "execution_id": "alpha",
                    "task_id": "T1",
                    "authorization": {
                        "repository": "owner/repo",
                        "base": "main",
                        "paths": ["src"],
                        "checks": [["pytest"]],
                    },
                }
            ],
        }
    )
    assert config.grants[0].authorization.repository == "owner/repo"
