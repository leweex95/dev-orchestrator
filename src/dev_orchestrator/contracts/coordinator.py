"""D3 coordination boundary. No production coordinator is provided in D0."""

from typing import Protocol

from .roadmap_v1 import ContextPackage
from .v1 import ExecutionState, OrchestrationEvent


class ExecutionCoordinator(Protocol):
    async def start(self, state: ExecutionState, context: ContextPackage) -> ExecutionState:
        """Initialize an execution with its validated planning context."""
        ...

    async def resume(self, execution_id: str) -> ExecutionState:
        """Recover persisted state and reconcile outstanding work."""
        ...

    async def handle(self, event: OrchestrationEvent) -> ExecutionState:
        """Apply an event in execution order and persist the resulting revision."""
        ...

    async def cancel(self, execution_id: str) -> ExecutionState:
        """Request cancellation of an execution."""
        ...
