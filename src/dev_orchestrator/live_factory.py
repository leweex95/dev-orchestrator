"""Production adapter factory configured by DEV_ORCHESTRATOR_ADAPTER_CONFIG."""

import os
from pathlib import Path

from pydantic import Field

from .agent import AgentServices
from .contracts.base_v1 import Contract, Identifier
from .engine import Engine
from .github_monitor import GitHubMonitorConfig, GitHubREST, ReadOnlyGitHubMonitor
from .github_verifier import DeterministicGitHubVerifier
from .patch_executor import PatchAuthorization
from .providers.development import DevelopmentProvider
from .providers.textgenhub import TextGenHubProvider


class AdapterConfig(Contract):
    transport_database: Path
    session: int = Field(ge=0)
    account: Identifier = "default"
    github: GitHubMonitorConfig
    development_config: Path | None = None


class DevelopmentGrant(Contract):
    execution_id: Identifier
    task_id: Identifier
    authorization: PatchAuthorization


class DevelopmentConfig(Contract):
    directory: Path
    grants: tuple[DevelopmentGrant, ...]


def create_engine(store):
    config = AdapterConfig.model_validate_json(
        Path(os.environ["DEV_ORCHESTRATOR_ADAPTER_CONFIG"]).read_text("utf-8")
    )
    if not config.transport_database.is_absolute():
        raise ValueError("transport_database must be absolute")
    services = AgentServices()
    provider = TextGenHubProvider(config.transport_database, session=config.session)
    if config.development_config:
        development = DevelopmentConfig.model_validate_json(
            config.development_config.read_text("utf-8")
        )
        if not development.directory.is_absolute():
            raise ValueError("Development directory must be absolute")
        grants = {(g.execution_id, g.task_id): g.authorization for g in development.grants}
        if len(grants) != len(development.grants):
            raise ValueError("Duplicate development grant")
        provider = DevelopmentProvider(
            provider, development.directory, grants, config.github.required_pr_checks
        )
    engine = Engine(
        store,
        provider,
        ReadOnlyGitHubMonitor(GitHubREST(config.github)),
        DeterministicGitHubVerifier(),
        services,
        services,
    )
    engine.provider_account = config.account
    return engine
