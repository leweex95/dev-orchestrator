"""Deterministic in-memory providers for offline tests."""

from collections import deque

from ..contracts.response_protocol import format_agent_message, parse_agent_message
from ..contracts.v1 import (
    AgentReport,
    AgentResponse,
    Conversation,
    GitHubSnapshot,
    GitHubTarget,
    NextAction,
    Prompt,
    ResponseStatus,
)


class FakeConversationProvider:
    """Each unique request consumes one scripted response, in submission order."""

    def __init__(self, replies: tuple[str, ...] = ()) -> None:
        self._replies = deque(replies)
        self._requests: dict[tuple[str, str], AgentResponse] = {}
        self._prompts: dict[tuple[str, str], Prompt] = {}
        self._sessions: dict[str, Conversation] = {}

    async def open(self, *, session_key: str) -> Conversation:
        if session_key not in self._sessions:
            self._sessions[session_key] = Conversation(
                conversation_id=f"conversation-{len(self._sessions) + 1}"
            )
        return self._sessions[session_key]

    async def send(self, conversation_id: str, prompt: Prompt) -> AgentResponse:
        if conversation_id not in {session.conversation_id for session in self._sessions.values()}:
            raise KeyError(conversation_id)
        key = (conversation_id, prompt.request_id)
        if key in self._requests:
            if self._prompts[key] != prompt:
                raise ValueError("request ID reused with a different prompt")
            return self._requests[key]
        text = self._replies.popleft() if self._replies else f"Echo: {prompt.text}"
        footer = AgentReport(next_action=NextAction.CONTINUE, summary="Offline response")
        text, report = parse_agent_message(format_agent_message(text, footer))
        response = AgentResponse(
            conversation_id=conversation_id,
            request_id=prompt.request_id,
            status=ResponseStatus.COMPLETED,
            text=text,
            report=report,
        )
        self._prompts[key] = prompt
        self._requests[key] = response
        return response

    async def poll(self, conversation_id: str, request_id: str) -> AgentResponse:
        return self._requests[(conversation_id, request_id)]


class FakeGitHubProvider:
    """Return scripted observations per target, then repeat the final observation."""

    def __init__(self, snapshots: tuple[GitHubSnapshot, ...] = ()) -> None:
        self._snapshots: dict[tuple[str, int], deque[GitHubSnapshot]] = {}
        for snapshot in snapshots:
            target = snapshot.target
            key = (target.repository, target.pull_request)
            self._snapshots.setdefault(key, deque()).append(snapshot)

    async def observe(self, target: GitHubTarget) -> GitHubSnapshot:
        key = (target.repository, target.pull_request)
        if key not in self._snapshots:
            raise KeyError(key)
        observations = self._snapshots[key]
        return observations.popleft() if len(observations) > 1 else observations[0]
