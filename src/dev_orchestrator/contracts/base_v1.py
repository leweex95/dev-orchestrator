"""Common v1 wire primitives."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Version = Literal["1.0"]
Identifier = Annotated[str, Field(min_length=1, max_length=256)]
Repository = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")]
CommitSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Text = Annotated[str, Field(min_length=1)]
PositiveId = Annotated[int, Field(gt=0)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Versioned(Contract):
    schema_version: Version = "1.0"


def utc_now() -> datetime:
    return datetime.now(UTC)
