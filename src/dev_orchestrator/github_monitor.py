"""Read-only GitHub REST monitoring through an authenticated GitHub CLI."""

import asyncio
import hashlib
import json
import re
import subprocess
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any
from urllib.parse import quote, urlsplit

from pydantic import Field

from .contracts.base_v1 import Contract, Identifier, Repository, Versioned, utc_now
from .contracts.github_v1 import (
    Check,
    CheckSelection,
    CheckStatus,
    ExecutionIdentity,
    GitHubDependency,
    GitHubObservation,
    GitHubTarget,
    MergeStatus,
    PostMergeValidation,
    PullRequestChecks,
    PullRequestObservation,
    PullRequestState,
    RepositoryPullRequest,
    RepositorySnapshot,
    WorkflowJob,
    WorkflowJobObservation,
    WorkflowRun,
    WorkflowRunObservation,
)
from .contracts.v1 import (
    FailureCode,
    GitHubObserved,
    OrchestrationEvent,
    ProviderError,
    ProviderFailure,
)
from .contracts.verification import GitHubVerification
from .github_verifier import DeterministicGitHubVerifier


class GitHubErrorCode(StrEnum):
    AUTHENTICATION = "authentication"
    RATE_LIMIT = "rate_limit"
    NOT_FOUND = "not_found"
    TRANSPORT = "transport"
    INVALID_RESPONSE = "invalid_response"
    FORBIDDEN = "forbidden"


class GitHubError(Versioned):
    code: GitHubErrorCode
    message: str
    retryable: bool = False
    retry_after_seconds: float | None = None


class GitHubMonitorConfig(Contract):
    polling_seconds: Annotated[float, Field(gt=0)] = 30
    retries: Annotated[int, Field(ge=0, le=10)] = 3
    backoff_seconds: Annotated[float, Field(gt=0)] = 2
    max_backoff_seconds: Annotated[float, Field(gt=0)] = 60
    request_timeout_seconds: Annotated[float, Field(gt=0)] = 30
    max_pages: Annotated[int, Field(ge=1, le=100)] = 20
    check_creation_grace_seconds: Annotated[float, Field(ge=0)] = 120
    required_pr_checks: dict[Repository, tuple[Identifier, ...]] = Field(default_factory=dict)
    check_selections: dict[Repository, dict[Identifier, CheckSelection]] = Field(
        default_factory=dict
    )


class GitHubHealth(Versioned):
    healthy: bool
    checked_at: datetime
    error: GitHubError | None = None


class GitHubMonitorResult(Versioned):
    observation: GitHubObservation
    verification: GitHubVerification
    health: GitHubHealth


class GitHubChangeEvent(Versioned):
    event_id: str
    dependency: GitHubDependency
    outcome: CheckStatus
    observed_at: datetime
    observation: GitHubObservation


def change_event(observation: GitHubObservation) -> GitHubChangeEvent:
    """Content-addressed event; timestamps and diagnostic text do not affect identity."""
    data = observation.model_dump(mode="json", exclude={"observed_at", "detail"})
    for key in ("checks", "runs", "jobs"):
        data[key] = sorted(data[key], key=lambda item: json.dumps(item, sort_keys=True))
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return GitHubChangeEvent(
        event_id="github:" + digest,
        dependency=observation.dependency,
        outcome=observation.outcome,
        observed_at=observation.observed_at,
        observation=observation,
    )


def orchestration_event(
    observation: GitHubObservation, *, execution_id: str, sequence: int
) -> OrchestrationEvent:
    event = change_event(observation)
    digest = hashlib.sha256(f"{execution_id}:{event.event_id}".encode()).hexdigest()
    return OrchestrationEvent(
        event_id="github:" + digest,
        execution_id=execution_id,
        sequence=sequence,
        occurred_at=observation.observed_at,
        payload=GitHubObserved(observation=observation),
    )


def dependency_from_url(url: str) -> GitHubDependency:
    """Parse only canonical github.com PR, run and run/job URLs."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc != "github.com" or parsed.query or parsed.fragment:
        raise ValueError("Expected a canonical HTTPS github.com URL")
    match = re.fullmatch(
        r"/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(?:pull/([1-9][0-9]*)|"
        r"actions/runs/([1-9][0-9]*)(?:/job/([1-9][0-9]*))?)/?",
        parsed.path,
    )
    if not match:
        raise ValueError("Unsupported GitHub dependency URL")
    repo, pr, run, job = match.groups()
    if any(part in (".", "..") for part in repo.split("/")):
        raise ValueError("Invalid repository")
    if pr:
        return PullRequestChecks(target=GitHubTarget(repository=repo, pull_request=int(pr)))
    if job:
        return WorkflowJob(repository=repo, run_id=int(run), job_id=int(job))
    return WorkflowRun(repository=repo, run_id=int(run))


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str = ""


async def run_gh(args: list[str], timeout: float) -> CommandResult:
    def execute() -> CommandResult:
        completed = subprocess.run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
        return CommandResult(completed.returncode, completed.stdout, completed.stderr)

    return await asyncio.to_thread(execute)


class GitHubAPIError(Exception):
    def __init__(self, error: GitHubError) -> None:
        super().__init__(error.message)
        self.error = error


class GitHubREST:
    """GET-only transport. Inject a runner and sleep function for offline fault tests."""

    def __init__(
        self,
        config: GitHubMonitorConfig | None = None,
        runner: Callable[[list[str], float], Awaitable[CommandResult]] = run_gh,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.config = config or GitHubMonitorConfig()
        self.runner = runner
        self.sleep = sleep
        self._not_before = 0.0

    async def get(self, endpoint: str) -> Any:
        match = re.match(r"^repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/|$)", endpoint)
        if not match or any(part in (".", "..") for part in match.groups()):
            raise ValueError("Expected a repository-scoped GitHub API endpoint")
        for attempt in range(self.config.retries + 1):
            remaining = self._not_before - time.monotonic()
            if remaining > 0:
                raise GitHubAPIError(
                    GitHubError(
                        code=GitHubErrorCode.RATE_LIMIT,
                        message="GitHub rate limit cooldown",
                        retryable=True,
                        retry_after_seconds=remaining,
                    )
                )
            try:
                response = await self.runner(
                    [
                        "gh",
                        "api",
                        "--hostname",
                        "github.com",
                        "--method",
                        "GET",
                        "--include",
                        endpoint,
                    ],
                    self.config.request_timeout_seconds,
                )
                headers, body = self._split(response.stdout)
                stderr_status = re.search(r"HTTP (\d{3})", response.stderr)
                fallback = (
                    stderr_status.group(1)
                    if stderr_status
                    else ("200" if response.returncode == 0 else "0")
                )
                status = int(headers.get(":status", fallback))
                if 200 <= status < 300 and response.returncode == 0:
                    return json.loads(body)
                limited = status == 429 or (
                    status == 403
                    and (
                        headers.get("x-ratelimit-remaining") == "0"
                        or "rate limit" in response.stderr.lower()
                        or "retry-after" in headers
                    )
                )
                if limited:
                    delay = self._rate_delay(headers) or self.config.backoff_seconds
                    self._not_before = max(self._not_before, time.monotonic() + delay)
                    error = GitHubError(
                        code=GitHubErrorCode.RATE_LIMIT,
                        message="GitHub rate limit",
                        retryable=True,
                        retry_after_seconds=delay,
                    )
                elif status == 401 or any(
                    text in response.stderr.lower()
                    for text in ("authentication", "gh auth login", "not logged into")
                ):
                    error = GitHubError(
                        code=GitHubErrorCode.AUTHENTICATION,
                        message="GitHub authentication required",
                    )
                elif status == 404:
                    error = GitHubError(
                        code=GitHubErrorCode.NOT_FOUND, message="GitHub resource not found"
                    )
                elif status == 403:
                    error = GitHubError(
                        code=GitHubErrorCode.FORBIDDEN, message="GitHub access denied"
                    )
                else:
                    error = GitHubError(
                        code=GitHubErrorCode.TRANSPORT,
                        message=f"GitHub request failed (HTTP {status})",
                        retryable=status == 0 or status >= 500,
                    )
            except (OSError, subprocess.TimeoutExpired, TimeoutError):
                error = GitHubError(
                    code=GitHubErrorCode.TRANSPORT,
                    message="GitHub CLI unavailable or timed out",
                    retryable=True,
                )
            except (ValueError, TypeError):
                error = GitHubError(
                    code=GitHubErrorCode.INVALID_RESPONSE,
                    message="Invalid GitHub response",
                    retryable=True,
                )
            if not error.retryable or attempt == self.config.retries:
                raise GitHubAPIError(error)
            if error.code == GitHubErrorCode.RATE_LIMIT:
                # The coordinator persists this restriction before attempting another poll.
                raise GitHubAPIError(error)
            delay = min(self.config.max_backoff_seconds, self.config.backoff_seconds * 2**attempt)
            # Server rate-limit delays are a lower bound, even above the local backoff cap.
            await self.sleep(delay)
        raise AssertionError("unreachable")

    @staticmethod
    def _split(output: str) -> tuple[dict[str, str], str]:
        parts = re.split(r"\r?\n\r?\n", output, maxsplit=1)
        if not parts[0].startswith("HTTP/"):
            return {}, output
        lines = parts[0].splitlines()
        headers = {":status": lines[0].split()[1]}
        for line in lines[1:]:
            key, sep, value = line.partition(":")
            if sep:
                headers[key.lower().strip()] = value.strip()
        return headers, parts[1] if len(parts) == 2 else ""

    @staticmethod
    def _rate_delay(headers: dict[str, str]) -> float | None:
        import time

        try:
            if "retry-after" in headers:
                return max(0, float(headers["retry-after"]))
            if "x-ratelimit-reset" in headers:
                return max(0, float(headers["x-ratelimit-reset"]) - time.time())
        except ValueError:
            pass
        return None

    async def pages(self, endpoint: str, key: str | None = None) -> list[dict]:
        items = []
        for page in range(1, self.config.max_pages + 1):
            separator = "&" if "?" in endpoint else "?"
            data = await self.get(f"{endpoint}{separator}per_page=100&page={page}")
            batch = data[key] if key else data
            if not isinstance(batch, list) or not all(isinstance(item, dict) for item in batch):
                raise ValueError("Invalid paginated response")
            items.extend(batch)
            if len(batch) < 100:
                return items
        raise ValueError("GitHub pagination limit reached")


def normalize_status(status: str | None, conclusion: str | None = None) -> CheckStatus:
    if status in ("queued", "waiting", "requested", "pending", "expected"):
        return CheckStatus.PENDING
    if status == "in_progress":
        return CheckStatus.RUNNING
    value = conclusion if status == "completed" else status
    return {
        "success": CheckStatus.SUCCESS,
        "failure": CheckStatus.FAILURE,
        "error": CheckStatus.FAILURE,
        "timed_out": CheckStatus.TIMED_OUT,
        "cancelled": CheckStatus.CANCELLED,
        "skipped": CheckStatus.SKIPPED,
        "neutral": CheckStatus.NEUTRAL,
        "action_required": CheckStatus.FAILURE,
        "stale": CheckStatus.UNCERTAIN,
        "startup_failure": CheckStatus.FAILURE,
    }.get(value, CheckStatus.UNCERTAIN)


class ReadOnlyGitHubMonitor:
    """Implements GitHubProvider. All remote operations are authenticated GET requests."""

    def __init__(self, api: GitHubREST | None = None) -> None:
        self.api = api or GitHubREST()
        self.verifier = DeterministicGitHubVerifier(self.api.config.check_selections)
        self._first_missing: dict[tuple[str, str, str], float] = {}

    async def inspect(self, dependency: GitHubDependency) -> GitHubMonitorResult:
        error = None
        try:
            if isinstance(dependency, (PullRequestChecks, PostMergeValidation)):
                observation = await self._pr(dependency)
            else:
                observation = await self._workflow(dependency)
        except GitHubAPIError as exc:
            error = exc.error
            observation = self._unknown(dependency, error.message)
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            error = GitHubError(
                code=GitHubErrorCode.INVALID_RESPONSE,
                message=f"Invalid or inconsistent GitHub evidence: {type(exc).__name__}",
                retryable=True,
            )
            observation = self._unknown(dependency, error.message)
        verification = self.verifier.verify(dependency, observation)
        observation = observation.model_copy(update={"outcome": verification.outcome})
        return GitHubMonitorResult(
            observation=observation,
            verification=verification,
            health=GitHubHealth(healthy=error is None, checked_at=utc_now(), error=error),
        )

    async def observe(self, dependency: GitHubDependency) -> GitHubObservation:
        result = await self.inspect(dependency)
        if result.health.error:
            raise self._provider_error(result.health.error)
        return result.observation

    @staticmethod
    def _provider_error(error: GitHubError) -> ProviderError:
        code = {
            GitHubErrorCode.AUTHENTICATION: FailureCode.AUTHENTICATION,
            GitHubErrorCode.FORBIDDEN: FailureCode.AUTHENTICATION,
            GitHubErrorCode.RATE_LIMIT: FailureCode.RATE_LIMITED,
            GitHubErrorCode.NOT_FOUND: FailureCode.NOT_FOUND,
            GitHubErrorCode.INVALID_RESPONSE: FailureCode.INVALID_RESPONSE,
            GitHubErrorCode.TRANSPORT: FailureCode.UNAVAILABLE,
        }[error.code]
        return ProviderError(
            ProviderFailure(
                code=code,
                message=error.message,
                retryable=error.retryable,
                retry_after_seconds=error.retry_after_seconds,
            )
        )

    async def snapshot(self, repository: str) -> RepositorySnapshot:
        root = f"repos/{repository}"
        try:
            data = await self.api.get(root)
            if data["full_name"].casefold() != repository.casefold():
                raise ValueError("repository mismatch")
            branch = data["default_branch"]
            head = await self.api.get(f"{root}/branches/{quote(branch, safe='')}")
            if head["name"] != branch:
                raise ValueError("branch mismatch")
            pulls = await self.api.pages(f"{root}/pulls?state=open", None)
            for pr in pulls:
                if pr["base"]["repo"]["full_name"].casefold() != repository.casefold():
                    raise ValueError("pull request repository mismatch")
            return RepositorySnapshot(
                repository=repository,
                default_branch=branch,
                head_sha=head["commit"]["sha"],
                observed_at=utc_now(),
                open_pull_requests=tuple(
                    RepositoryPullRequest(
                        number=pr["number"],
                        head_sha=pr["head"]["sha"],
                        base_sha=pr["base"]["sha"],
                    )
                    for pr in sorted(pulls, key=lambda p: p["number"])
                ),
            )
        except GitHubAPIError as exc:
            raise self._provider_error(exc.error) from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError(
                ProviderFailure(
                    code=FailureCode.INVALID_RESPONSE,
                    message="Invalid repository snapshot",
                    retryable=False,
                )
            ) from exc

    @staticmethod
    def _unknown(dependency: GitHubDependency, detail: str) -> GitHubObservation:
        return GitHubObservation(
            dependency=dependency,
            observed_at=utc_now(),
            outcome=CheckStatus.UNCERTAIN,
            detail=detail,
        )

    @staticmethod
    def _repository(data: dict, repository: str) -> None:
        if data["repository"]["full_name"].lower() != repository.lower():
            raise ValueError("repository mismatch")

    @staticmethod
    def _pr_identity(data: dict, dependency: PullRequestChecks | PostMergeValidation) -> None:
        if (
            data["number"] != dependency.target.pull_request
            or data["base"]["repo"]["full_name"].lower() != dependency.target.repository.lower()
        ):
            raise ValueError("PR identity mismatch")

    async def _pr(self, dep: PullRequestChecks | PostMergeValidation) -> GitHubObservation:
        repo = dep.target.repository
        root = f"repos/{repo}"
        endpoint = f"{root}/pulls/{dep.target.pull_request}"
        data = await self.api.get(endpoint)
        self._pr_identity(data, dep)
        merged = data.get("merged") is True
        if data.get("state") not in ("open", "closed") or (merged and data["state"] != "closed"):
            raise ValueError("inconsistent PR state")
        state = (
            PullRequestState.MERGED
            if merged
            else PullRequestState.OPEN
            if data["state"] == "open"
            else PullRequestState.CLOSED
        )
        merge_status = (
            MergeStatus.MERGED
            if merged
            else MergeStatus.NOT_MERGED
            if state == PullRequestState.CLOSED
            else MergeStatus.MERGEABLE
            if data.get("mergeable") is True
            else MergeStatus.CONFLICTING
            if data.get("mergeable") is False
            else MergeStatus.PENDING
        )
        head = data["head"]["sha"]
        base = data["base"]["sha"]
        merge = data.get("merge_commit_sha") if merged else None
        if isinstance(dep, PullRequestChecks) and dep.head_sha and dep.head_sha != head:
            raise ValueError("pinned PR head changed")
        if (
            isinstance(dep, PostMergeValidation)
            and dep.merge_commit
            and merged
            and merge != dep.merge_commit
        ):
            raise ValueError("pinned merge commit changed")
        required: dict[str, set[int]] = {}
        if isinstance(dep, PullRequestChecks):
            branch = quote(data["base"]["ref"], safe="")
            required = await self._required(root, branch)
            for configured_repo, names in self.api.config.required_pr_checks.items():
                if configured_repo.casefold() == repo.casefold():
                    for name in names:
                        required.setdefault(name, set())
        for name in dep.required_checks:
            required.setdefault(name, set())
        pr = PullRequestObservation(
            target=dep.target,
            state=state,
            merge_status=merge_status,
            head_sha=head,
            base_sha=base,
            base_ref=data["base"]["ref"],
            merge_commit=merge,
            required_checks=tuple(sorted(required)),
        )
        sha = head if isinstance(dep, PullRequestChecks) else merge
        checks: tuple[Check, ...] = ()
        runs: tuple[WorkflowRunObservation, ...] = ()
        jobs: list[WorkflowJobObservation] = []
        if sha:
            checks = await self._checks(root, repo, sha, required)
            present = {check.name for check in checks}
            synthetic = []
            for name in sorted(set(required) - present):
                key = (repo.lower(), sha, name)
                first = self._first_missing.setdefault(key, time.monotonic())
                elapsed = time.monotonic() - first
                status = (
                    CheckStatus.PENDING
                    if elapsed < self.api.config.check_creation_grace_seconds
                    else CheckStatus.MISSING
                )
                synthetic.append(Check(name=name, status=status, head_sha=sha, required=True))
            for name in present:
                self._first_missing.pop((repo.lower(), sha, name), None)
            checks += tuple(synthetic)
            if isinstance(dep, PostMergeValidation):
                found = []
                for workflow_id in sorted(set(dep.workflow_ids)):
                    items = await self.api.pages(
                        f"{root}/actions/workflows/{workflow_id}/runs?head_sha={sha}&event=push",
                        "workflow_runs",
                    )
                    candidates = [
                        r
                        for r in items
                        if r["workflow_id"] == workflow_id
                        and r["head_sha"] == sha
                        and r["event"] == "push"
                        and r["head_branch"] == data["base"]["ref"]
                    ]
                    if candidates:
                        latest = max(candidates, key=lambda r: (r["id"], r["run_attempt"]))
                        current = await self._run(root, repo, latest["id"])
                        if (
                            current.workflow_id != workflow_id
                            or current.execution.head_sha != sha
                            or current.event != "push"
                            or current.branch != data["base"]["ref"]
                        ):
                            raise ValueError("post-merge workflow identity mismatch")
                        found.append(current)
                        jobs.extend(await self._failed_jobs(root, current))
                runs = tuple(found)
        # A PR may change while its checks are being read. Discard mixed snapshots.
        latest = await self.api.get(endpoint)
        self._pr_identity(latest, dep)
        keys = ("merged", "state", "merge_commit_sha")
        if (
            any(data.get(k) != latest.get(k) for k in keys)
            or data["head"]["sha"] != latest["head"]["sha"]
            or data["base"]["sha"] != latest["base"]["sha"]
            or data["base"]["ref"] != latest["base"]["ref"]
        ):
            raise ValueError("PR changed during observation")
        return GitHubObservation(
            dependency=dep,
            observed_at=utc_now(),
            outcome=CheckStatus.SUCCESS if sha else CheckStatus.PENDING,
            pull_request=pr,
            checks=checks,
            runs=runs,
            jobs=tuple(jobs),
        )

    async def _required(self, root: str, branch: str) -> dict[str, set[int]]:
        required: dict[str, set[int]] = {}
        info = await self.api.get(f"{root}/branches/{branch}")
        # Rulesets and classic branch protection can both require checks.
        rules = await self.api.get(f"{root}/rules/branches/{branch}")
        if not isinstance(rules, list):
            raise ValueError("invalid branch rules")
        for rule in rules:
            if rule["type"] == "required_status_checks":
                for check in rule["parameters"]["required_status_checks"]:
                    apps = required.setdefault(check["context"], set())
                    if check.get("integration_id"):
                        apps.add(check["integration_id"])
        if info.get("protected") is True:
            protection = await self.api.get(f"{root}/branches/{branch}/protection")
            checks = protection.get("required_status_checks") or {}
            for name in checks.get("contexts", []):
                required.setdefault(name, set())
            for check in checks.get("checks", []):
                apps = required.setdefault(check["context"], set())
                if check.get("app_id") and check["app_id"] > 0:
                    apps.add(check["app_id"])
        return required

    async def _checks(
        self, root: str, repo: str, sha: str, required: dict[str, set[int]]
    ) -> tuple[Check, ...]:
        raw = await self.api.pages(f"{root}/commits/{sha}/check-runs?filter=latest", "check_runs")
        checks = []
        for item in raw:
            if item["head_sha"] != sha:
                raise ValueError("check commit mismatch")
            name = item["name"]
            app = (item.get("app") or {}).get("id")
            status = normalize_status(item["status"], item.get("conclusion"))
            run_id = attempt = workflow_id = event = None
            pull_requests = ()
            if (item.get("app") or {}).get("slug") == "github-actions":
                try:
                    selector = dependency_from_url(item.get("details_url") or "")
                    if (
                        not isinstance(selector, WorkflowJob)
                        or selector.repository.lower() != repo.lower()
                    ):
                        raise ValueError("unidentified Actions check")
                    job = await self._job(root, repo, selector, allow_stale=True)
                    run = await self._run(root, repo, selector.run_id)
                    if (
                        job.execution.repository == run.execution.repository
                        and job.execution.run_id == run.execution.run_id
                        and job.execution.head_sha == run.execution.head_sha == sha
                        and job.execution.attempt < run.execution.attempt
                        and job.name == name
                    ):
                        # The current attempt supersedes this independently identified old job.
                        continue
                    run_id, attempt = job.execution.run_id, job.execution.attempt
                    workflow_id, event = run.workflow_id, run.event
                    pull_requests = run.pull_requests
                    if (
                        job.execution != run.execution
                        or job.execution.head_sha != sha
                        or job.status != status
                        or job.name != name
                    ):
                        status = CheckStatus.UNCERTAIN
                except (ValueError, KeyError):
                    status = CheckStatus.UNCERTAIN
            allowed = required.get(name)
            is_required = name in required
            if allowed and app not in allowed:
                status = CheckStatus.UNCERTAIN
            checks.append(
                Check(
                    name=name,
                    status=status,
                    head_sha=sha,
                    required=is_required,
                    app_id=app,
                    run_id=run_id,
                    attempt=attempt,
                    workflow_id=workflow_id,
                    event=event,
                    pull_requests=pull_requests,
                    url=item.get("details_url") or item.get("html_url"),
                )
            )
        # Legacy commit statuses are independently scoped to the requested SHA.
        statuses = await self.api.pages(f"{root}/commits/{sha}/statuses")
        seen = set()
        for item in statuses:
            name = item["context"]
            if name in seen:
                continue
            seen.add(name)
            if item.get("sha") and item["sha"] != sha:
                raise ValueError("status commit mismatch")
            status = normalize_status(item["state"])
            if required.get(name):
                status = CheckStatus.UNCERTAIN
            checks.append(
                Check(
                    name=name,
                    status=status,
                    head_sha=sha,
                    required=name in required,
                    url=item.get("target_url"),
                )
            )
        return tuple(checks)

    async def _run(self, root: str, repo: str, run_id: int) -> WorkflowRunObservation:
        data = await self.api.get(f"{root}/actions/runs/{run_id}")
        self._repository(data, repo)
        if data["id"] != run_id:
            raise ValueError("run identity mismatch")
        identity = ExecutionIdentity(
            repository=repo, run_id=run_id, attempt=data["run_attempt"], head_sha=data["head_sha"]
        )
        return WorkflowRunObservation(
            execution=identity,
            workflow_id=data["workflow_id"],
            status=normalize_status(data["status"], data.get("conclusion")),
            url=data.get("html_url"),
            event=data.get("event"),
            branch=data.get("head_branch"),
            pull_requests=tuple(sorted({p["number"] for p in data.get("pull_requests", [])})),
        )

    async def _job(
        self, root: str, repo: str, dep: WorkflowJob, *, allow_stale: bool = False
    ) -> WorkflowJobObservation:
        run = await self._run(root, repo, dep.run_id)
        data = await self.api.get(f"{root}/actions/jobs/{dep.job_id}")
        identity = run.execution
        if (
            data["id"] != dep.job_id
            or data["run_id"] != dep.run_id
            or data["head_sha"] != identity.head_sha
            or not isinstance(data.get("run_attempt"), int)
            or data["run_attempt"] < 1
            or data["run_attempt"] > identity.attempt
            or (not allow_stale and data["run_attempt"] != identity.attempt)
            or (dep.attempt and dep.attempt != identity.attempt)
            or (dep.head_sha and dep.head_sha != identity.head_sha)
        ):
            raise ValueError("job execution mismatch or stale attempt")
        latest = await self._run(root, repo, dep.run_id)
        if latest.execution != identity:
            raise ValueError("workflow reran during job observation")
        if allow_stale:
            identity = identity.model_copy(update={"attempt": data["run_attempt"]})
        return WorkflowJobObservation(
            execution=identity,
            job_id=dep.job_id,
            name=data["name"],
            status=normalize_status(data["status"], data.get("conclusion")),
            url=data.get("html_url"),
            detail=self._job_detail(data),
        )

    @staticmethod
    def _job_detail(data: dict) -> str | None:
        steps = [
            f"{s['name']}: {s['conclusion']}"
            for s in data.get("steps", [])
            if s.get("conclusion") in ("failure", "timed_out", "cancelled", "action_required")
        ]
        return "; ".join(steps)[:1000] or None

    async def _workflow(self, dep: WorkflowRun | WorkflowJob) -> GitHubObservation:
        root = f"repos/{dep.repository}"
        if isinstance(dep, WorkflowJob):
            job = await self._job(root, dep.repository, dep)
            run = await self._run(root, dep.repository, dep.run_id)
            if run.execution != job.execution:
                raise ValueError("workflow reran during job observation")
            return GitHubObservation(
                dependency=dep, observed_at=utc_now(), outcome=job.status, jobs=(job,), runs=(run,)
            )
        run = await self._run(root, dep.repository, dep.run_id)
        if (dep.attempt and dep.attempt != run.execution.attempt) or (
            dep.head_sha and dep.head_sha != run.execution.head_sha
        ):
            raise ValueError("run execution mismatch or stale attempt")
        jobs = await self._failed_jobs(root, run)
        return GitHubObservation(
            dependency=dep, observed_at=utc_now(), outcome=run.status, runs=(run,), jobs=jobs
        )

    async def _failed_jobs(
        self, root: str, run: WorkflowRunObservation
    ) -> tuple[WorkflowJobObservation, ...]:
        jobs = []
        if run.status in (CheckStatus.FAILURE, CheckStatus.TIMED_OUT, CheckStatus.CANCELLED):
            items = await self.api.pages(
                f"{root}/actions/runs/{run.execution.run_id}/attempts/{run.execution.attempt}/jobs",
                "jobs",
            )
            for item in items:
                if (
                    item["run_id"] != run.execution.run_id
                    or item["head_sha"] != run.execution.head_sha
                    or item.get("run_attempt") != run.execution.attempt
                ):
                    raise ValueError("failure job identity mismatch")
                jobs.append(
                    WorkflowJobObservation(
                        execution=run.execution,
                        job_id=item["id"],
                        name=item["name"],
                        status=normalize_status(item["status"], item.get("conclusion")),
                        url=item.get("html_url"),
                        detail=self._job_detail(item),
                    )
                )
        return tuple(jobs)


class GitHubPollingMonitor:
    """Independent polling for multiple dependencies; emit only changed evidence."""

    def __init__(self, monitor: ReadOnlyGitHubMonitor) -> None:
        self.monitor = monitor
        self._last: dict[GitHubDependency, str] = {}

    async def poll(
        self, dependencies: tuple[GitHubDependency, ...]
    ) -> tuple[GitHubChangeEvent, ...]:
        results = await asyncio.gather(
            *(self.monitor.inspect(d) for d in dict.fromkeys(dependencies))
        )
        events = []
        for result in results:
            event = change_event(result.observation)
            if self._last.get(event.dependency) != event.event_id:
                self._last[event.dependency] = event.event_id
                events.append(event)
        return tuple(events)

    async def watch(self, dependencies: tuple[GitHubDependency, ...]):
        while True:
            for event in await self.poll(dependencies):
                yield event
            await asyncio.sleep(self.monitor.api.config.polling_seconds)
