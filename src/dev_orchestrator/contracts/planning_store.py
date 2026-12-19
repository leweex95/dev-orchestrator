"""Storage interfaces for planning state and historical records."""

from typing import Protocol

from .roadmap_v1 import (
    AcceptanceEvidence,
    ActiveRoadmap,
    DevelopmentRecord,
    ExecutionCheckpoint,
)


class PlanningStore(Protocol):
    async def load_roadmap(self, product: str) -> ActiveRoadmap | None: ...

    async def save_roadmap(self, roadmap: ActiveRoadmap, *, expected_revision: int | None) -> None:
        """Compare and swap, using the same revision rules as StateStore."""
        ...

    async def append_record(self, record: DevelopmentRecord) -> None:
        """Append idempotently by record ID; reject conflicting duplicates."""
        ...

    async def read_records(
        self, execution_id: str, *, after_id: str | None, limit: int
    ) -> tuple[DevelopmentRecord, ...]:
        """Read a bounded page in stable append order."""
        ...

    async def save_checkpoint(self, checkpoint: ExecutionCheckpoint) -> None:
        """Store an immutable checkpoint by ID; reject conflicting duplicates."""
        ...

    async def load_checkpoint(self, checkpoint_id: str) -> ExecutionCheckpoint | None: ...

    async def save_evidence(self, evidence: AcceptanceEvidence) -> None:
        """Store immutable evidence by ID; reject conflicting duplicates."""
        ...

    async def load_evidence(self, evidence_id: str) -> AcceptanceEvidence | None: ...
