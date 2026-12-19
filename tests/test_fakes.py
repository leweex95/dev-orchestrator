import asyncio
from datetime import UTC, datetime

import pytest

from dev_orchestrator.contracts.v1 import GitHubSnapshot, GitHubTarget, Prompt, ResponseStatus
from dev_orchestrator.providers.fakes import FakeConversationProvider, FakeGitHubProvider


def test_conversation_recovery_and_idempotency():
    async def run():
        provider = FakeConversationProvider(("first", "second"))
        session = await provider.open(session_key="run")
        assert await provider.open(session_key="run") == session
        prompt = Prompt(request_id="r1", text="implement")
        reply = await provider.send(session.conversation_id, prompt)
        assert reply.status == ResponseStatus.COMPLETED
        assert reply.text == "first"
        assert await provider.send(session.conversation_id, prompt) == reply
        assert await provider.poll(session.conversation_id, "r1") == reply
        with pytest.raises(ValueError):
            await provider.send(session.conversation_id, Prompt(request_id="r1", text="changed"))
        second = await provider.send(session.conversation_id, Prompt(request_id="r2", text="test"))
        assert second.text == "second"
        with pytest.raises(KeyError):
            await provider.poll(session.conversation_id, "missing")

    asyncio.run(run())


def test_default_echo_and_unknown_conversation():
    async def run():
        provider = FakeConversationProvider()
        with pytest.raises(KeyError):
            await provider.send("missing", Prompt(request_id="r", text="hello"))
        session = await provider.open(session_key="s")
        reply = await provider.send(session.conversation_id, Prompt(request_id="r", text="hello"))
        assert reply.text == "Echo: hello"

    asyncio.run(run())


def test_github_observations_are_independent_and_repeat():
    async def run():
        target = GitHubTarget(repository="owner/repo", pull_request=1)
        time = datetime(2026, 1, 1, tzinfo=UTC)
        first = GitHubSnapshot(target=target, head_sha="a" * 40, observed_at=time)
        last = GitHubSnapshot(target=target, head_sha="b" * 40, observed_at=time)
        provider = FakeGitHubProvider((first, last))
        assert await provider.observe(target) == first
        assert await provider.observe(target) == last
        assert await provider.observe(target) == last
        with pytest.raises(KeyError):
            await provider.observe(GitHubTarget(repository="owner/repo", pull_request=2))

    asyncio.run(run())
