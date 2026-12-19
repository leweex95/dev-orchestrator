"""Persistence boundary for versioned execution state."""

from typing import Protocol

from .v1 import ExecutionState, OrchestrationEvent


class RevisionConflict(Exception):
    """The stored revision differs from the expected revision."""


class StateStore(Protocol):
    async def load(self, execution_id: str) -> ExecutionState | None:
        """Return the latest state, or None if it does not exist."""
        ...

    async def save(self, state: ExecutionState, *, expected_revision: int | None) -> None:
        """Compare and swap. None creates revision 0; updates increment by one."""
        ...


class EventSink(Protocol):
    async def append(self, event: OrchestrationEvent) -> None:
        """Append an event idempotently by event ID; reject conflicting duplicates."""
        ...


class EventStore(EventSink, Protocol):
    async def read(
        self, execution_id: str, *, after_sequence: int, limit: int
    ) -> tuple[OrchestrationEvent, ...]:
        """Read events in sequence order, starting strictly after the cursor."""
        ...
