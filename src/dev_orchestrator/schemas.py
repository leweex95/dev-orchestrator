"""Export JSON Schema for public v1 contracts."""

from .config import ProjectConfig
from .contracts.roadmap_v1 import (
    AcceptanceEvidence,
    ActiveRoadmap,
    ContextPackage,
    DevelopmentRecord,
    ExecutionCheckpoint,
)
from .contracts.v1 import (
    AgentReport,
    AgentResponse,
    Conversation,
    ExecutionState,
    GitHubSnapshot,
    OrchestrationEvent,
    Prompt,
)

SCHEMAS = {
    "acceptance-evidence": AcceptanceEvidence,
    "active-roadmap": ActiveRoadmap,
    "agent-report": AgentReport,
    "context-package": ContextPackage,
    "development-record": DevelopmentRecord,
    "execution-checkpoint": ExecutionCheckpoint,
    "agent-response": AgentResponse,
    "conversation": Conversation,
    "execution-state": ExecutionState,
    "github-snapshot": GitHubSnapshot,
    "orchestration-event": OrchestrationEvent,
    "project-config": ProjectConfig,
    "prompt": Prompt,
}
