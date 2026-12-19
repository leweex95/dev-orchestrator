"""Async adapter boundaries. Implementations must not depend on engine internals."""

from typing import Protocol

from .v1 import AgentResponse, Conversation, GitHubSnapshot, GitHubTarget, Prompt


class ConversationProvider(Protocol):
    async def open(self, *, session_key: str) -> Conversation:
        """Open or recover a conversation for a stable execution session key."""
        ...

    async def send(self, conversation_id: str, prompt: Prompt) -> AgentResponse:
        """Submit a request. Repeating its request ID must not submit it twice."""
        ...

    async def poll(self, conversation_id: str, request_id: str) -> AgentResponse:
        """Read the latest response without submitting a new prompt."""
        ...


class GitHubProvider(Protocol):
    async def observe(self, target: GitHubTarget) -> GitHubSnapshot:
        """Read checks for the current PR head independently of conversation I/O."""
        ...
