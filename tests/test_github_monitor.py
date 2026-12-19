import asyncio
import json
from copy import deepcopy
from datetime import timedelta
from urllib.parse import urlsplit

import pytest

from dev_orchestrator.contracts.github_v1 import (
    Check,
    GitHubObservation,
    GitHubTarget,
    PostMergeValidation,
    PullRequestChecks,
    WorkflowJob,
    WorkflowRun,
)
from dev_orchestrator.contracts.github_v1 import CheckStatus as S
from dev_orchestrator.github_monitor import (
    CommandResult,
    GitHubAPIError,
    GitHubErrorCode,
    GitHubMonitorConfig,
    GitHubPollingMonitor,
    GitHubREST,
    ReadOnlyGitHubMonitor,
    change_event,
    dependency_from_url,
    orchestration_event,
)
from dev_orchestrator.github_verifier import DeterministicGitHubVerifier

SHA = "a" * 40
MERGE = "b" * 40
OTHER = "c" * 40
TARGET = GitHubTarget(repository="owner/repo", pull_request=7)
PR = PullRequestChecks(target=TARGET)


def run(awaitable):
    return asyncio.run(awaitable)


class FixtureGitHub:
    """REST fixture with mutable server state and recorded GETs."""

    def __init__(self):
        self.calls = []
        self.pr = {
            "number": 7,
            "state": "open",
            "merged": False,
            "mergeable": True,
            "merge_commit_sha": None,
            "head": {"sha": SHA},
            "base": {"sha": OTHER, "ref": "main", "repo": {"full_name": "owner/repo"}},
        }
        self.required = ["test"]
        self.protection_checks = []
        self.rules = []
        self.checks = []
        self.statuses = []
        self.runs = {}
        self.jobs = {}
        self.workflow_runs = []
        self.failures = []
        self.pr_reads = 0
        self.change_on_read = False

    def check(self, name="test", status="completed", conclusion="success", sha=SHA, **extra):
        return {
            "name": name,
            "status": status,
            "conclusion": conclusion,
            "head_sha": sha,
            "app": {"id": 1, "slug": "external"},
            "html_url": "https://github.com/check",
            **extra,
        }

    def add_run(
        self, run_id=12, attempt=1, sha=SHA, status="completed", conclusion="success", workflow_id=4
    ):
        item = {
            "id": run_id,
            "run_attempt": attempt,
            "head_sha": sha,
            "workflow_id": workflow_id,
            "status": status,
            "conclusion": conclusion,
            "event": "push",
            "head_branch": "main",
            "repository": {"full_name": "owner/repo"},
            "html_url": f"https://github.com/owner/repo/actions/runs/{run_id}",
        }
        self.runs[run_id] = item
        return item

    def add_job(self, job_id=13, run_id=12, attempt=1, sha=SHA, conclusion="success"):
        item = {
            "id": job_id,
            "run_id": run_id,
            "run_attempt": attempt,
            "head_sha": sha,
            "name": "test",
            "status": "completed",
            "conclusion": conclusion,
            "html_url": f"https://github.com/owner/repo/actions/runs/{run_id}/job/{job_id}",
            "steps": [{"name": "pytest", "conclusion": conclusion}],
        }
        self.jobs[job_id] = item
        return item

    async def runner(self, args, timeout):
        assert args[:-1] == [
            "gh",
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            "--include",
        ]
        assert timeout > 0
        endpoint = args[-1]
        self.calls.append(endpoint)
        if self.failures:
            return self.failures.pop(0)
        path = urlsplit(endpoint).path.removeprefix("repos/owner/repo/")
        if path == "pulls/7":
            self.pr_reads += 1
            if self.change_on_read and self.pr_reads > 1:
                self.pr["head"]["sha"] = OTHER
            body = self.pr
        elif path == "branches/main":
            body = {"protected": True}
        elif path == "rules/branches/main":
            body = self.rules
        elif path == "branches/main/protection":
            body = {
                "required_status_checks": {
                    "contexts": self.required,
                    "checks": self.protection_checks,
                }
            }
        elif path.endswith("/check-runs"):
            body = {"check_runs": self.checks}
        elif path.endswith("/statuses"):
            body = self.statuses
        elif path.startswith("actions/workflows/"):
            body = {"workflow_runs": self.workflow_runs}
        elif "/attempts/" in path and path.endswith("/jobs"):
            body = {"jobs": list(self.jobs.values())}
        elif path.startswith("actions/runs/"):
            body = self.runs.get(int(path.split("/")[-1]))
        elif path.startswith("actions/jobs/"):
            body = self.jobs.get(int(path.split("/")[-1]))
        else:
            raise AssertionError(path)
        if body is None:
            return CommandResult(1, "HTTP/2.0 404 Not Found\r\n\r\n{}", "not found")
        return CommandResult(
            0,
            "HTTP/2.0 200 OK\r\nContent-Type: application/json\r\n\r\n"
            + json.dumps(deepcopy(body)),
        )


@pytest.fixture
def github():
    return FixtureGitHub()


@pytest.fixture
def monitor(github):
    config = GitHubMonitorConfig(retries=0, check_creation_grace_seconds=0)
    return ReadOnlyGitHubMonitor(GitHubREST(config, runner=github.runner))


def outcome(monitor, dep=PR):
    return run(monitor.inspect(dep)).verification.outcome


def test_pending_success_failure_and_optional(github, monitor):
    github.checks = [
        github.check(status="in_progress", conclusion=None),
        github.check("optional", conclusion="failure"),
    ]
    assert outcome(monitor) == S.RUNNING
    github.checks[0] = github.check()
    assert outcome(monitor) == S.SUCCESS
    github.checks[0] = github.check(conclusion="failure")
    assert outcome(monitor) == S.FAILURE


def test_multiple_required_mixed_and_missing(github, monitor):
    github.required = ["test", "lint", "build"]
    github.checks = [github.check(), github.check("lint", conclusion="failure")]
    result = run(monitor.inspect(PR))
    assert result.verification.outcome == S.FAILURE
    assert set(result.verification.unmet_checks) == {"lint", "build"}
    github.checks[1] = github.check("lint")
    assert outcome(monitor) == S.MISSING
    github.checks.append(github.check("build"))
    assert outcome(monitor) == S.SUCCESS


def test_delayed_creation_grace(github):
    monitor = ReadOnlyGitHubMonitor(
        GitHubREST(
            GitHubMonitorConfig(retries=0, check_creation_grace_seconds=120), runner=github.runner
        )
    )
    assert outcome(monitor) == S.PENDING
    github.checks = [github.check()]
    assert outcome(monitor) == S.SUCCESS
    github.checks = []
    assert outcome(monitor) == S.PENDING


def test_no_requirements_never_succeeds(github, monitor):
    github.required = []
    github.checks = [github.check("optional")]
    assert outcome(monitor) == S.MISSING
    assert (
        outcome(monitor, PullRequestChecks(target=TARGET, required_checks=("optional",)))
        == S.SUCCESS
    )


@pytest.mark.parametrize(
    ("conclusion", "expected"),
    [
        ("timed_out", S.TIMED_OUT),
        ("cancelled", S.CANCELLED),
        ("neutral", S.UNCERTAIN),
        ("skipped", S.UNCERTAIN),
    ],
)
def test_non_success_conclusions(github, monitor, conclusion, expected):
    github.checks = [github.check(conclusion=conclusion)]
    assert outcome(monitor) == expected


def test_new_commit_and_race_invalidate_evidence(github, monitor):
    github.checks = [github.check()]
    assert outcome(monitor) == S.SUCCESS
    github.pr["head"]["sha"] = OTHER
    assert outcome(monitor) == S.UNCERTAIN
    github.checks = []
    assert outcome(monitor) == S.MISSING
    assert outcome(monitor, PullRequestChecks(target=TARGET, head_sha=SHA)) == S.UNCERTAIN
    github.checks = [github.check(sha=OTHER)]
    github.pr_reads = 0
    github.change_on_read = True
    github.pr["head"]["sha"] = SHA
    assert outcome(monitor) == S.UNCERTAIN


def test_workflow_reruns_and_job_identity(github, monitor):
    dep = WorkflowRun(repository="owner/repo", run_id=12, head_sha=SHA)
    github.add_run(conclusion="failure")
    github.add_job(conclusion="failure")
    result = run(monitor.inspect(dep))
    assert result.verification.outcome == S.FAILURE
    assert "pytest" in result.observation.jobs[0].detail
    github.add_run(attempt=2, status="in_progress", conclusion=None)
    assert outcome(monitor, dep) == S.RUNNING
    assert (
        outcome(monitor, WorkflowRun(repository="owner/repo", run_id=12, attempt=1)) == S.UNCERTAIN
    )
    job = WorkflowJob(repository="owner/repo", run_id=12, job_id=13)
    assert outcome(monitor, job) == S.UNCERTAIN
    github.add_run(attempt=2)
    github.add_job(attempt=2)
    assert outcome(monitor, dep) == S.SUCCESS
    assert outcome(monitor, job) == S.SUCCESS
    github.jobs[13]["run_id"] = 99
    assert outcome(monitor, job) == S.UNCERTAIN


def test_actions_check_rejects_stale_attempt(github, monitor):
    github.add_run(attempt=2, status="in_progress", conclusion=None)
    github.add_job(attempt=1)
    github.checks = [
        github.check(
            app={"id": 1, "slug": "github-actions"}, details_url=github.jobs[13]["html_url"]
        )
    ]
    assert outcome(monitor) != S.SUCCESS
    github.add_job(attempt=2)
    assert outcome(monitor) == S.SUCCESS


def test_merge_and_post_merge_workflow(github, monitor):
    dep = PostMergeValidation(
        target=TARGET, merge_commit=MERGE, workflow_ids=(4,), required_checks=("deploy",)
    )
    assert outcome(monitor, dep) == S.PENDING
    github.pr.update(merged=True, state="closed", merge_commit_sha=MERGE)
    github.checks = [github.check("deploy", sha=MERGE)]
    assert outcome(monitor, dep) == S.MISSING
    github.workflow_runs = [github.add_run(sha=MERGE, conclusion="failure")]
    assert outcome(monitor, dep) == S.FAILURE
    github.add_run(sha=MERGE, attempt=2)
    assert outcome(monitor, dep) == S.SUCCESS
    github.pr["merged"] = False
    assert outcome(monitor, dep) != S.SUCCESS
    github.pr.update(merged=True, merge_commit_sha=OTHER)
    assert outcome(monitor, dep) == S.UNCERTAIN


def test_wrong_ids_and_app_protection(github, monitor):
    github.pr["base"]["repo"]["full_name"] = "evil/repo"
    assert outcome(monitor) == S.UNCERTAIN
    github.pr["base"]["repo"]["full_name"] = "owner/repo"
    github.checks = [github.check(sha=OTHER)]
    assert outcome(monitor) == S.UNCERTAIN
    github.add_run()["repository"]["full_name"] = "evil/repo"
    assert outcome(monitor, WorkflowRun(repository="owner/repo", run_id=12)) == S.UNCERTAIN


def test_required_app_and_ruleset_cannot_be_spoofed(github, monitor):
    github.rules = [
        {
            "type": "required_status_checks",
            "parameters": {
                "required_status_checks": [{"context": "security", "integration_id": 42}]
            },
        }
    ]
    github.protection_checks = [{"context": "test", "app_id": 9}]
    github.checks = [github.check(), github.check("security")]
    assert outcome(monitor) == S.UNCERTAIN
    github.checks[0]["app"]["id"] = 9
    github.checks[1]["app"]["id"] = 42
    assert outcome(monitor) == S.SUCCESS


def test_post_merge_requires_push_on_base_branch(github, monitor):
    dep = PostMergeValidation(target=TARGET, workflow_ids=(4,))
    github.pr.update(merged=True, state="closed", merge_commit_sha=MERGE)
    item = github.add_run(sha=MERGE)
    github.workflow_runs = [item]
    item["head_branch"] = "other"
    assert outcome(monitor, dep) == S.MISSING
    item["head_branch"] = "main"
    item["event"] = "workflow_dispatch"
    assert outcome(monitor, dep) == S.MISSING
    item["event"] = "push"
    assert outcome(monitor, dep) == S.SUCCESS


def test_events_are_deduplicated_and_include_execution_scope(github, monitor):
    github.checks = [github.check(status="queued", conclusion=None)]
    polling = GitHubPollingMonitor(monitor)
    first = run(polling.poll((PR, PR)))
    assert len(first) == 1
    assert not run(polling.poll((PR,)))
    observation = run(monitor.observe(PR))
    later = observation.model_copy(
        update={"observed_at": observation.observed_at + timedelta(seconds=1)}
    )
    assert change_event(observation).event_id == change_event(later).event_id
    event = orchestration_event(observation, execution_id="one", sequence=1)
    assert event.payload.observation == observation
    assert (
        event.event_id != orchestration_event(observation, execution_id="two", sequence=1).event_id
    )
    github.checks = [github.check()]
    assert run(polling.poll((PR,)))[0].outcome == S.SUCCESS


def test_verifier_rejects_insufficient_and_stale_evidence(github, monitor):
    github.checks = [github.check()]
    obs = run(monitor.observe(PR))
    verifier = DeterministicGitHubVerifier()
    for checks in [
        (),
        (Check(name="test", status=S.SUCCESS),),
        (Check(name="test", status=S.SUCCESS, head_sha=OTHER),),
        (*obs.checks, *obs.checks),
    ]:
        forged = obs.model_copy(update={"checks": checks})
        assert verifier.verify(PR, forged).outcome != S.SUCCESS
    assert (
        verifier.verify(PullRequestChecks(target=TARGET, head_sha=OTHER), obs).outcome != S.SUCCESS
    )
    assert GitHubObservation.model_validate(obs.model_dump()) == obs


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, GitHubErrorCode.AUTHENTICATION),
        (403, GitHubErrorCode.FORBIDDEN),
        (404, GitHubErrorCode.NOT_FOUND),
        (500, GitHubErrorCode.TRANSPORT),
    ],
)
def test_api_failures_are_machine_readable(github, monitor, status, code):
    github.failures = [CommandResult(1, f"HTTP/2.0 {status} Error\n\n{{}}")]
    result = run(monitor.inspect(PR))
    assert result.verification.outcome == S.UNCERTAIN
    assert not result.health.healthy
    assert result.health.error.code == code


def test_rate_limit_and_exponential_retry(github):
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    github.failures = [
        CommandResult(1, "HTTP/2.0 429 Too Many Requests\nRetry-After: 0\n\n{}"),
        CommandResult(1, "HTTP/2.0 503 Unavailable\n\n{}"),
    ]
    api = GitHubREST(GitHubMonitorConfig(retries=2, backoff_seconds=1), github.runner, sleep)
    assert run(api.get("repos/owner/repo/pulls/7"))["number"] == 7
    assert sleeps == [1, 2]
    github.failures = [CommandResult(1, "HTTP/2.0 403 Forbidden\nRetry-After: 5\n\n{}")]
    api = GitHubREST(GitHubMonitorConfig(retries=0), github.runner, sleep)
    with pytest.raises(GitHubAPIError) as error:
        run(api.get("repos/owner/repo/pulls/7"))
    assert error.value.error.code == GitHubErrorCode.RATE_LIMIT
    assert error.value.error.retry_after_seconds == 5
    run(api.get("repos/owner/repo/pulls/7"))
    assert sleeps[-1] > 4


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/owner/repo/pull/7",
        "https://github.com/owner/repo/actions/runs/12",
        "https://github.com/owner/repo/actions/runs/12/job/13",
    ],
)
def test_url_selectors(url):
    assert dependency_from_url(url).kind in ("pr_checks", "workflow_run", "workflow_job")


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com.evil.test/owner/repo/pull/7",
        "http://github.com/owner/repo/pull/7",
        "https://github.com/owner/../pull/7",
        "https://github.com/owner/repo/pull/0",
        "https://github.com/owner/repo/pull/7?x=1",
    ],
)
def test_reject_unsafe_urls(url):
    with pytest.raises(ValueError):
        dependency_from_url(url)
