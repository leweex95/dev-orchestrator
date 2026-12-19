"""GitHub dependency selectors and normalized observations."""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field, model_validator

from .base_v1 import CommitSha, Contract, Identifier, PositiveId, Repository, Versioned


class RepositoryPullRequest(Contract):
    number: PositiveId
    head_sha: CommitSha
    base_sha: CommitSha


class RepositorySnapshot(Versioned):
    repository: Repository
    default_branch: Identifier
    head_sha: CommitSha
    observed_at: AwareDatetime
    open_pull_requests: tuple[RepositoryPullRequest, ...] = ()


class GitHubTarget(Contract):
    repository: Repository
    pull_request: PositiveId


class PullRequestChecks(Contract):
    kind: Literal["pr_checks"] = "pr_checks"
    target: GitHubTarget
    head_sha: CommitSha | None = None
    required_checks: tuple[Identifier, ...] = ()


class WorkflowRun(Contract):
    kind: Literal["workflow_run"] = "workflow_run"
    repository: Repository
    run_id: PositiveId
    attempt: PositiveId | None = None
    head_sha: CommitSha | None = None


class WorkflowJob(Contract):
    kind: Literal["workflow_job"] = "workflow_job"
    repository: Repository
    run_id: PositiveId
    job_id: PositiveId
    attempt: PositiveId | None = None
    head_sha: CommitSha | None = None


class PostMergeValidation(Contract):
    kind: Literal["post_merge"] = "post_merge"
    target: GitHubTarget
    merge_commit: CommitSha | None = None
    required_checks: tuple[Identifier, ...] = ()
    workflow_ids: tuple[PositiveId, ...] = ()


GitHubDependency = Annotated[
    PullRequestChecks | WorkflowRun | WorkflowJob | PostMergeValidation,
    Field(discriminator="kind"),
]


class GitHubDependencies(Versioned):
    dependencies: tuple[GitHubDependency, ...] = ()


class CheckStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    FAILURE = "failure"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    NEUTRAL = "neutral"
    MISSING = "missing"
    UNCERTAIN = "uncertain"


class PullRequestState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    MERGED = "merged"
    UNKNOWN = "unknown"


class MergeStatus(StrEnum):
    MERGEABLE = "mergeable"
    CONFLICTING = "conflicting"
    PENDING = "pending"
    MERGED = "merged"
    NOT_MERGED = "not_merged"
    UNCERTAIN = "uncertain"


class PullRequestObservation(Contract):
    target: GitHubTarget
    state: PullRequestState
    merge_status: MergeStatus
    head_sha: CommitSha | None = None
    base_sha: CommitSha | None = None
    base_ref: Identifier | None = None
    merge_commit: CommitSha | None = None
    required_checks: tuple[Identifier, ...] = ()


class Check(Contract):
    name: Identifier
    status: CheckStatus
    head_sha: CommitSha | None = None
    required: bool | None = None
    url: str | None = None
    app_id: PositiveId | None = None
    run_id: PositiveId | None = None
    attempt: PositiveId | None = None
    workflow_id: PositiveId | None = None
    event: str | None = None
    pull_requests: tuple[PositiveId, ...] = ()


class CheckSelection(Contract):
    """Operator-selected Actions workflow and trigger for a required check name."""

    workflow_id: PositiveId
    event: Identifier


class ExecutionIdentity(Contract):
    repository: Repository
    run_id: PositiveId
    attempt: PositiveId
    head_sha: CommitSha


class WorkflowRunObservation(Contract):
    execution: ExecutionIdentity
    workflow_id: PositiveId
    status: CheckStatus
    url: str | None = None
    event: str | None = None
    branch: str | None = None
    pull_requests: tuple[PositiveId, ...] = ()


class WorkflowJobObservation(Contract):
    execution: ExecutionIdentity
    job_id: PositiveId
    name: Identifier
    status: CheckStatus
    url: str | None = None
    detail: str | None = None


class GitHubObservation(Versioned):
    dependency: GitHubDependency
    observed_at: AwareDatetime
    outcome: CheckStatus
    pull_request: PullRequestObservation | None = None
    checks: tuple[Check, ...] = ()
    runs: tuple[WorkflowRunObservation, ...] = ()
    jobs: tuple[WorkflowJobObservation, ...] = ()
    detail: str | None = None

    @model_validator(mode="after")
    def validate_identity(self) -> "GitHubObservation":
        dep = self.dependency
        if self.outcome not in (CheckStatus.MISSING, CheckStatus.UNCERTAIN):
            if isinstance(dep, (PullRequestChecks, PostMergeValidation)) and not self.pull_request:
                raise ValueError("PR observation required for a known outcome")
            if isinstance(dep, WorkflowRun) and not self.runs:
                raise ValueError("run observation required for a known outcome")
            if isinstance(dep, WorkflowJob) and not self.jobs:
                raise ValueError("job observation required for a known outcome")
        if self.outcome == CheckStatus.SUCCESS and self.pull_request:
            if isinstance(dep, PullRequestChecks) and not self.pull_request.head_sha:
                raise ValueError("successful PR checks require a head SHA")
            if isinstance(dep, PostMergeValidation) and not self.pull_request.merge_commit:
                raise ValueError("successful post-merge validation requires a merge commit")
        if isinstance(dep, (PullRequestChecks, PostMergeValidation)):
            if self.pull_request and self.pull_request.target != dep.target:
                raise ValueError("PR observation does not match dependency")
            if isinstance(dep, PullRequestChecks) and dep.head_sha and self.pull_request:
                if self.pull_request.head_sha != dep.head_sha:
                    raise ValueError("PR head does not match pinned dependency")
            if isinstance(dep, PostMergeValidation) and dep.merge_commit and self.pull_request:
                if (
                    self.pull_request.merge_commit
                    and self.pull_request.merge_commit != dep.merge_commit
                ):
                    raise ValueError("merge commit does not match pinned dependency")
        else:
            if self.pull_request is not None:
                raise ValueError("workflow observations cannot contain a PR")
            for item in (*self.runs, *self.jobs):
                identity = item.execution
                if (identity.repository, identity.run_id) != (dep.repository, dep.run_id):
                    raise ValueError("workflow execution does not match dependency")
                if dep.attempt and identity.attempt != dep.attempt:
                    raise ValueError("workflow attempt does not match dependency")
                if dep.head_sha and identity.head_sha != dep.head_sha:
                    raise ValueError("workflow head does not match dependency")
            if isinstance(dep, WorkflowJob) and any(job.job_id != dep.job_id for job in self.jobs):
                raise ValueError("job does not match dependency")
        if isinstance(dep, (PullRequestChecks, PostMergeValidation)):
            expected_sha = (
                self.pull_request.head_sha
                if isinstance(dep, PullRequestChecks) and self.pull_request
                else self.pull_request.merge_commit
                if self.pull_request
                else None
            )
            for item in (*self.runs, *self.jobs):
                if item.execution.repository != dep.target.repository:
                    raise ValueError("execution repository does not match PR")
                if expected_sha and item.execution.head_sha != expected_sha:
                    raise ValueError("execution head does not match PR validation commit")
        else:
            expected_sha = dep.head_sha
        if expected_sha and any(c.head_sha and c.head_sha != expected_sha for c in self.checks):
            raise ValueError("check head does not match dependency")
        return self
