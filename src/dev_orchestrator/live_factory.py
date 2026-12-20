"""Production adapter factory configured by DEV_ORCHESTRATOR_ADAPTER_CONFIG."""

import os
from pathlib import Path

from pydantic import Field

from .agent import AgentServices
from .contracts.base_v1 import Contract, Identifier
from .engine import Engine
from .github_monitor import GitHubMonitorConfig, GitHubREST, ReadOnlyGitHubMonitor
from .github_verifier import DeterministicGitHubVerifier
from .providers.textgenhub import TextGenHubProvider


class AdapterConfig(Contract):
    transport_database: Path
    session: int = Field(ge=0)
    account: Identifier = "default"
    github: GitHubMonitorConfig


def create_engine(store):
    config = AdapterConfig.model_validate_json(
        Path(os.environ["DEV_ORCHESTRATOR_ADAPTER_CONFIG"]).read_text("utf-8")
    )
    if not config.transport_database.is_absolute():
        raise ValueError("transport_database must be absolute")
    services = AgentServices()
    engine = Engine(
        store,
        TextGenHubProvider(config.transport_database, session=config.session),
        ReadOnlyGitHubMonitor(GitHubREST(config.github)),
        DeterministicGitHubVerifier(),
        services,
        services,
    )
    engine.provider_account = config.account
    return engine
