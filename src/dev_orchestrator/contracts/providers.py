"""Async adapter boundaries. Implementations must not depend on engine internals."""

from typing import Protocol

from .github_v1 import GitHubDependency, GitHubObservation, RepositorySnapshot
from .v1 import (
    AgentResponse,
    Conversation,
    ConversationReference,
    Prompt,
    RequestResolution,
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
        """Return progress or completed text. Raw text may lack a parsed report for D1 repair."""
        ...

    async def reconcile(self, conversation_id: str, request_id: str) -> SubmissionReceipt:
        """Resolve delivery without submitting. NOT_SUBMITTED must be definitive."""
        ...

    async def resolve_request(self, conversation_id: str, request_id: str) -> RequestResolution:
        """Recover a completed response or prove execution terminated without replay.

        Return UNKNOWN when the provider cannot establish the request's outcome.
        open(session_key=...) must recover the same conversation after a lost acknowledgement.
        """
        ...


class GitHubProvider(Protocol):
    async def snapshot(self, repository: str) -> RepositorySnapshot:
        """Independently read the repository's current default-branch head."""
        ...

    async def observe(self, dependency: GitHubDependency) -> GitHubObservation:
        """Observe independently. Raise ProviderError for transport or API failures,
        including retry-after restrictions, so the coordinator can persist recovery.
        """
        ...
