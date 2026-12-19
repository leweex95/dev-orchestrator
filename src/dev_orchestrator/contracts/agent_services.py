"""D1 service boundaries used by the coordinator."""

from typing import Protocol

from .roadmap_v1 import ContextPackage
from .v1 import AgentResponse, Prompt
from .work_v1 import RoadmapTask


class ResponseValidator(Protocol):
    def validate(self, message: str, *, conversation_id: str, prompt: Prompt) -> AgentResponse:
        """Validate the footer and match request, objective and milestone references."""
        ...


class PromptGenerator(Protocol):
    def generate(self, context: ContextPackage, *, request_id: str, task_id: str | None) -> Prompt:
        """Generate a correlated prompt with response instructions and bounded context."""
        ...


class StrategicPrioritizer(Protocol):
    def prioritize(self, context: ContextPackage) -> tuple[RoadmapTask, ...]:
        """Return ordered tasks with stable IDs, rationale and criterion references."""
        ...
