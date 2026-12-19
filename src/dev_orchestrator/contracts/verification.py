"""D2 verification boundary. Policy implementation belongs to D2."""

from typing import Protocol

from pydantic import AwareDatetime

from .base_v1 import Identifier, Versioned
from .github_v1 import CheckStatus, GitHubDependency, GitHubObservation


class GitHubVerification(Versioned):
    dependency: GitHubDependency
    outcome: CheckStatus
    evaluated_at: AwareDatetime
    unmet_checks: tuple[Identifier, ...] = ()
    reasons: tuple[Identifier, ...] = ()


class GitHubVerifier(Protocol):
    def verify(
        self, dependency: GitHubDependency, observation: GitHubObservation
    ) -> GitHubVerification:
        """Evaluate the requested identity and required checks against an observation."""
        ...
