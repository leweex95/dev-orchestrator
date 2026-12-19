"""TOML project configuration."""

import tomllib
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from .contracts.base_v1 import Contract, Identifier
from .contracts.github_v1 import GitHubTarget


class PollingConfig(Contract):
    github_seconds: Annotated[float, Field(gt=0)] = 30
    conversation_seconds: Annotated[float, Field(gt=0)] = 5


class ProjectConfig(Contract):
    schema_version: Literal["1.0"] = "1.0"
    project: Identifier
    target: GitHubTarget | None = None
    polling: PollingConfig = Field(default_factory=PollingConfig)
    context_max_bytes: Annotated[int, Field(gt=0)] = 32768
    state_path: Annotated[str, Field(min_length=1)] = ".orchestrator/state.json"


def load_config(path: Path) -> ProjectConfig:
    with path.open("rb") as stream:
        return ProjectConfig.model_validate(tomllib.load(stream))
