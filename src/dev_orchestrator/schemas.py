"""Export JSON Schema for public v1 contracts."""

from .config import ProjectConfig
from .contracts.github_v1 import GitHubDependencies, GitHubObservation, RepositorySnapshot
from .contracts.roadmap_v1 import (
    ActiveRoadmap,
    ContextPackage,
    DevelopmentRecord,
    ExecutionCheckpoint,
)
from .contracts.v1 import (
    AgentReport,
    AgentResponse,
    Conversation,
    ConversationReference,
    ExecutionState,
    OrchestrationEvent,
    Prompt,
    ProviderFailure,
    RequestResolution,
    SubmissionReceipt,
)
from .contracts.verification import GitHubVerification
from .contracts.work_v1 import AcceptanceEvidence
from .engine_models import AuthorizationPolicy, EngineState, EvidenceRule, RetryPolicy, Rollover
from .github_monitor import (
    GitHubChangeEvent,
    GitHubError,
    GitHubHealth,
    GitHubMonitorConfig,
    GitHubMonitorResult,
)

SCHEMAS = {
    "acceptance-evidence": AcceptanceEvidence,
    "active-roadmap": ActiveRoadmap,
    "agent-report": AgentReport,
    "agent-response": AgentResponse,
    "authorization-policy": AuthorizationPolicy,
    "context-package": ContextPackage,
    "conversation": Conversation,
    "conversation-reference": ConversationReference,
    "development-record": DevelopmentRecord,
    "execution-checkpoint": ExecutionCheckpoint,
    "execution-state": ExecutionState,
    "engine-state": EngineState,
    "evidence-rule": EvidenceRule,
    "github-dependencies": GitHubDependencies,
    "github-change-event": GitHubChangeEvent,
    "github-error": GitHubError,
    "github-health": GitHubHealth,
    "github-monitor-config": GitHubMonitorConfig,
    "github-monitor-result": GitHubMonitorResult,
    "github-observation": GitHubObservation,
    "github-verification": GitHubVerification,
    "orchestration-event": OrchestrationEvent,
    "project-config": ProjectConfig,
    "prompt": Prompt,
    "provider-failure": ProviderFailure,
    "request-resolution": RequestResolution,
    "repository-snapshot": RepositorySnapshot,
    "rollover": Rollover,
    "retry-policy": RetryPolicy,
    "submission-receipt": SubmissionReceipt,
}
