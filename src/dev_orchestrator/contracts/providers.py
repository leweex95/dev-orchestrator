"""Async adapter boundaries. Implementations must not depend on engine internals."""

from typing import Protocol

from .github_v1 import GitHubDependency, GitHubObservation
from .v1 import (
    AgentResponse,
    Conversation,
    ConversationReference,
    Prompt,
    SubmissionReceipt,
)


class ConversationProvider(Protocol):
    async def open(self, *, session_key: str) -> Conversation:
        """Open or recover a conversation for a stable session key."""
        ...

    async def attach(self, reference: ConversationReference) -> Conversation:
        """Attach to an existing conversation by URL or provider ID."""
        ...

    async def submit(self, conversation_id: str, prompt: Prompt) -> SubmissionReceipt:
        """Submit once per request ID. Report uncertain delivery explicitly."""
        ...

    async def retrieve(self, conversation_id: str, request_id: str) -> AgentResponse:
        """Read generation progress or the validated completed response."""
        ...

    async def reconcile(self, conversation_id: str, request_id: str) -> SubmissionReceipt:
        """Resolve uncertain submission without sending another prompt."""
        ...


class GitHubProvider(Protocol):
    async def observe(self, dependency: GitHubDependency) -> GitHubObservation:
        """Observe one dependency independently of conversation I/O."""
        ...
