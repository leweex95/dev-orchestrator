import asyncio
import json
from copy import deepcopy
from datetime import timedelta
from urllib.parse import urlsplit

import pytest

from dev_orchestrator.contracts.github_v1 import (
    Check,
    CheckSelection,
    GitHubObservation,
    GitHubTarget,
    PostMergeValidation,
    PullRequestChecks,
    WorkflowJob,
    WorkflowRun,
)
from dev_orchestrator.contracts.github_v1 import CheckStatus as S
from dev_orchestrator.contracts.v1 import FailureCode, ProviderError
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
        self.protected = True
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
            body = {"protected": self.protected}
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


def test_remediation_discovers_new_head_without_accepting_stale_pin(github, monitor):
    old = PullRequestChecks(target=TARGET, head_sha=SHA)
    github.pr["head"]["sha"] = OTHER
    github.checks = [github.check(sha=OTHER)]
    with pytest.raises(ProviderError):
        run(monitor.observe(old))
    current = run(monitor.observe(PR))
    assert current.pull_request.head_sha == OTHER
    assert current.outcome == S.SUCCESS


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


def duplicate_actions(github, *, pr_result="success", push_result="success"):
    """GitHub's push and pull_request runs for 4e8759f, with fixture commit SHA."""
    github.required = ["checks (3.11)"]
    github.checks = []
    for run_id, job_id, event, conclusion in (
        (50492741441, 155798793100, "push", push_result),
        (50492746334, 155798807301, "pull_request", pr_result),
    ):
        workflow = github.add_run(run_id=run_id, workflow_id=460235756, conclusion=conclusion)
        workflow.update(event=event, pull_requests=[{"number": 7}])
        job = github.add_job(job_id=job_id, run_id=run_id, conclusion=conclusion)
        job["name"] = "checks (3.11)"
        github.checks.append(
            github.check(
                "checks (3.11)",
                conclusion=conclusion,
                app={"id": 1, "slug": "github-actions"},
                details_url=job["html_url"],
            )
        )


@pytest.mark.parametrize(
    ("pr_result", "push_result", "expected"),
    [
        ("success", "success", S.SUCCESS),
        ("failure", "success", S.FAILURE),
        ("success", "failure", S.SUCCESS),
    ],
)
def test_duplicate_actions_select_pr_run(github, monitor, pr_result, push_result, expected):
    duplicate_actions(github, pr_result=pr_result, push_result=push_result)
    assert outcome(monitor) == expected
    github.checks.reverse()
    assert outcome(monitor) == expected


def test_duplicate_actions_ambiguous_and_configurable(github, monitor):
    duplicate_actions(github, pr_result="failure")
    github.runs[50492746334]["pull_requests"] = [{"number": 99}]
    assert outcome(monitor) == S.UNCERTAIN
    github.runs[50492746334]["pull_requests"] = [{"number": 7}]
    github.runs[50492746334]["workflow_id"] = 42
    assert outcome(monitor) == S.UNCERTAIN
    config = GitHubMonitorConfig(
        retries=0,
        check_creation_grace_seconds=0,
        check_selections={
            "OWNER/repo": {"checks (3.11)": CheckSelection(workflow_id=460235756, event="push")}
        },
    )
    configured = ReadOnlyGitHubMonitor(GitHubREST(config, runner=github.runner))
    assert outcome(configured) == S.SUCCESS
    github.runs[50492741441]["workflow_id"] = 99
    assert outcome(configured) == S.MISSING


def test_duplicate_actions_same_event_and_stale_attempt(github, monitor):
    duplicate_actions(github)
    github.runs[50492741441]["event"] = "pull_request"
    assert outcome(monitor) == S.UNCERTAIN
    github.runs[50492741441]["run_attempt"] = 2
    assert outcome(monitor) == S.SUCCESS
    # Old success cannot establish success when the current attempt has no job.
    github.runs[50492746334]["run_attempt"] = 2
    assert outcome(monitor) == S.MISSING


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
        CommandResult(1, "HTTP/2.0 503 Unavailable\n\n{}"),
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
    with pytest.raises(GitHubAPIError) as cooldown:
        run(api.get("repos/owner/repo/pulls/7"))
    assert cooldown.value.error.retry_after_seconds > 4


def test_operator_checks_for_unprotected_and_auto_registered_pr(github, monitor):
    github.protected = False
    github.checks = [github.check("ci")]
    assert outcome(monitor) == S.MISSING
    monitor.api.config = GitHubMonitorConfig(
        retries=0, check_creation_grace_seconds=0, required_pr_checks={"OWNER/repo": ("ci",)}
    )
    assert outcome(monitor) == S.SUCCESS
    assert not any(path.endswith("/protection") for path in github.calls)
    github.checks = [github.check("ci", conclusion="failure")]
    assert outcome(monitor) == S.FAILURE


@pytest.mark.parametrize(
    ("status", "code", "retry"),
    [
        (401, FailureCode.AUTHENTICATION, False),
        (404, FailureCode.NOT_FOUND, False),
        (503, FailureCode.UNAVAILABLE, True),
    ],
)
def test_provider_propagates_errors(github, monitor, status, code, retry):
    github.failures = [CommandResult(1, f"HTTP/2.0 {status} Error\n\n{{}}")]
    with pytest.raises(ProviderError) as exc:
        run(monitor.observe(PR))
    assert exc.value.failure.code == code
    assert exc.value.failure.retryable is retry


def test_provider_propagates_rate_limit_without_waiting(github, monitor):
    github.failures = [CommandResult(1, "HTTP/2.0 429 Limited\nRetry-After: 90\n\n{}")]
    with pytest.raises(ProviderError) as exc:
        run(monitor.observe(PR))
    assert exc.value.failure.code == FailureCode.RATE_LIMITED
    assert exc.value.failure.retry_after_seconds == 90
    assert len(github.calls) == 1


def test_job_observation_includes_verified_workflow(github, monitor):
    github.add_run()
    github.add_job()
    dep = dependency_from_url("https://github.com/owner/repo/actions/runs/12/job/13")
    observation = run(monitor.observe(dep))
    assert observation.runs[0].workflow_id == 4
    assert observation.runs[0].execution == observation.jobs[0].execution
    incomplete = observation.model_copy(update={"runs": ()})
    assert DeterministicGitHubVerifier().verify(dep, incomplete).outcome == S.UNCERTAIN


@pytest.mark.parametrize("suffix", ["", "/job/13"])
def test_url_workflows_progress_through_engine(tmp_path, github, monitor, suffix):
    from test_engine import ScriptConversation, planning, report, until, waiting

    from dev_orchestrator.agent import AgentServices
    from dev_orchestrator.contracts.v1 import AgentState
    from dev_orchestrator.contracts.work_v1 import AcceptanceEvidence, EvidenceResult
    from dev_orchestrator.engine import Engine
    from dev_orchestrator.engine_models import AuthorizationPolicy, EvidenceRule, Phase
    from dev_orchestrator.providers.fakes import ScriptedReply
    from dev_orchestrator.storage import SQLiteStore

    url = "https://github.com/owner/repo/actions/runs/12" + suffix
    dep = dependency_from_url(url)
    github.add_run()
    github.add_job()
    evidence = AcceptanceEvidence(
        evidence_id="E1",
        criterion_id="C1",
        source=url,
        head_sha=SHA,
        result=EvidenceResult.PASSED,
        observed_at=run(monitor.observe(dep)).observed_at,
    )
    conversation = ScriptConversation(
        [
            waiting(dep),
            lambda p: ScriptedReply(
                report=report(
                    p, AgentState.COMPLETE, milestone_completion_claim=True, evidence=(evidence,)
                )
            ),
        ]
    )
    services = AgentServices()
    engine = Engine(
        SQLiteStore(tmp_path / "url.db"),
        conversation,
        monitor,
        DeterministicGitHubVerifier(),
        services,
        services,
    )
    engine.initialize(
        "E",
        planning(),
        policy=AuthorizationPolicy(
            evidence_rules={"C1": EvidenceRule(repositories=("owner/repo",), workflow_ids=(4,))}
        ),
    )

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.MONITORING)
        verified = await engine.tick("E")
        assert verified.event_verification.dependency.head_sha == SHA
        assert verified.event_verification.dependency.attempt == 1
        assert verified.results[0].observation.runs[0].execution.head_sha == SHA
        await until(engine, lambda s: s.phase == Phase.COMPLETE)
        assert engine.store.evidence("E") == (evidence,)
        assert len(conversation.submissions) == 2

    run(scenario())


@pytest.mark.parametrize("post_merge_sha", [None, OTHER, MERGE])
def test_real_monitor_engine_remediation_merge_lifecycle(tmp_path, github, monitor, post_merge_sha):
    from test_engine import ScriptConversation, planning, report, until

    from dev_orchestrator.agent import AgentServices
    from dev_orchestrator.contracts.v1 import (
        AgentState,
        OutcomeActions,
        ReferencedPullRequest,
    )
    from dev_orchestrator.contracts.work_v1 import AcceptanceEvidence, EvidenceResult
    from dev_orchestrator.engine import Engine
    from dev_orchestrator.engine_models import AuthorizationPolicy, EvidenceRule, Phase
    from dev_orchestrator.providers.fakes import ScriptedReply
    from dev_orchestrator.storage import SQLiteStore

    def pr_reply(p, sha):
        return ScriptedReply(
            report=report(
                p,
                AgentState.WAITING,
                pull_requests=(
                    ReferencedPullRequest(
                        repository="owner/repo",
                        number=7,
                        url="https://github.com/owner/repo/pull/7",
                        head_sha=sha,
                    ),
                ),
                outcome_actions=OutcomeActions(
                    success="Review", failure="Fix", cancelled="Assess", timed_out="Assess"
                ),
            )
        )

    evidence = AcceptanceEvidence(
        evidence_id="E1",
        criterion_id="C1",
        source="https://github.com/owner/repo/pull/7",
        head_sha=MERGE,
        result=EvidenceResult.PASSED,
        observed_at=run(monitor.observe(PR)).observed_at,
    )
    post_merge_refs = (
        (
            ReferencedPullRequest(
                repository="owner/repo",
                number=7,
                url="https://github.com/owner/repo/pull/7",
                head_sha=post_merge_sha,
            ),
        )
        if post_merge_sha
        else ()
    )
    conversation = ScriptConversation(
        [
            lambda p: pr_reply(p, SHA),
            lambda p: pr_reply(p, OTHER),
            lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks)),
            lambda p: ScriptedReply(
                report=report(
                    p,
                    AgentState.COMPLETE,
                    milestone_completion_claim=True,
                    evidence=(evidence,),
                    pull_requests=post_merge_refs,
                    next_tasks=(planning().tasks[0].model_copy(update={"task_id": "T3"}),),
                )
            ),
        ]
    )
    monitor.api.config = GitHubMonitorConfig(
        retries=0, check_creation_grace_seconds=0, required_pr_checks={"owner/repo": ("ci",)}
    )
    github.protected = False
    github.required = []
    github.checks = [github.check("ci", conclusion="failure")]
    services = AgentServices()
    engine = Engine(
        SQLiteStore(tmp_path / "lifecycle.db"),
        conversation,
        monitor,
        DeterministicGitHubVerifier(),
        services,
        services,
    )
    engine.initialize(
        "E",
        planning(),
        policy=AuthorizationPolicy(
            merge=True,
            post_merge_workflows=(4,),
            evidence_rules={"C1": EvidenceRule(repositories=("owner/repo",), workflow_ids=(4,))},
        ),
    )

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.MONITORING)
        failed = await engine.tick("E")
        assert failed.next_event == "ci_failed"
        github.pr["head"]["sha"] = OTHER
        github.checks = [github.check("ci", sha=OTHER)]
        await until(engine, lambda s: s.phase == Phase.MONITORING)
        succeeded = await engine.tick("E")
        assert succeeded.next_event == "ci_succeeded"
        await until(engine, lambda s: s.phase == Phase.MONITORING)
        assert (await engine.tick("E")).phase == Phase.MONITORING
        github.pr.update(merged=True, state="closed", merge_commit_sha=MERGE)
        github.checks = []
        github.workflow_runs = [github.add_run(sha=MERGE)]
        verified = await until(engine, lambda s: s.next_event == "post_merge_succeeded")
        assert any(isinstance(r.dependency, PostMergeValidation) for r in verified.results)
        await until(engine, lambda s: s.phase == Phase.COMPLETE)
        assert engine.store.evidence("E") == (evidence,)
        assert len(conversation.submissions) == 4
        assert "verified CI failure" in conversation.submissions[1].text
        assert "Review the PR" in conversation.submissions[2].text
        assert "post-merge results" in conversation.submissions[3].text

    run(scenario())


def test_duplicate_actions_progress_through_engine(tmp_path, github, monitor):
    from test_engine import ScriptConversation, planning, report, until

    from dev_orchestrator.agent import AgentServices
    from dev_orchestrator.contracts.v1 import AgentState, OutcomeActions, ReferencedPullRequest
    from dev_orchestrator.engine import Engine
    from dev_orchestrator.engine_models import AuthorizationPolicy, Phase
    from dev_orchestrator.providers.fakes import ScriptedReply
    from dev_orchestrator.storage import SQLiteStore

    duplicate_actions(github)
    conversation = ScriptConversation(
        [
            lambda p: ScriptedReply(
                report=report(
                    p,
                    AgentState.WAITING,
                    pull_requests=(
                        ReferencedPullRequest(
                            repository="owner/repo",
                            number=7,
                            url="https://github.com/owner/repo/pull/7",
                            head_sha=SHA,
                        ),
                    ),
                    outcome_actions=OutcomeActions(
                        success="Review", failure="Fix", cancelled="Assess", timed_out="Assess"
                    ),
                )
            ),
            lambda p: ScriptedReply(report=report(p, next_tasks=planning().tasks)),
        ]
    )
    services = AgentServices()
    engine = Engine(
        SQLiteStore(tmp_path / "duplicate.db"),
        conversation,
        monitor,
        monitor.verifier,
        services,
        services,
    )
    engine.initialize("E", planning(), policy=AuthorizationPolicy(merge=True))

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.MONITORING)
        state = await engine.tick("E")
        assert state.next_event == "ci_succeeded"
        assert {c.event for c in state.results[0].observation.checks} == {"push", "pull_request"}
        await until(engine, lambda s: len(conversation.submissions) == 2)
        assert "Review the PR" in conversation.submissions[1].text

    run(scenario())


def test_engine_persists_rate_limit_delay(tmp_path, github, monitor):
    from test_engine import ScriptConversation, planning, until, waiting

    from dev_orchestrator.agent import AgentServices
    from dev_orchestrator.engine import Engine
    from dev_orchestrator.engine_models import Phase, RetryPolicy
    from dev_orchestrator.storage import SQLiteStore

    services = AgentServices()
    store = SQLiteStore(tmp_path / "rate.db")
    engine = Engine(
        store,
        ScriptConversation([waiting(PR)]),
        monitor,
        DeterministicGitHubVerifier(),
        services,
        services,
    )
    engine.initialize("E", planning(), retries=RetryPolicy(retry_max_seconds=120))

    async def scenario():
        await until(engine, lambda s: s.phase == Phase.MONITORING)
        github.failures = [CommandResult(1, "HTTP/2.0 429 Limited\nRetry-After: 90\n\n{}")]
        state = await engine.tick("E")
        assert state.retry_at and (state.retry_at - engine.now()).total_seconds() > 80
        count = len(github.calls)
        assert (await engine.tick("E")).retry_at == state.retry_at
        assert len(github.calls) == count
        assert SQLiteStore(tmp_path / "rate.db").load("E").retry_at == state.retry_at

    run(scenario())


def test_incomplete_github_evidence_is_retryable_and_never_success(github, monitor):
    github.pr["head"] = {}
    result = run(monitor.inspect(PR))
    assert not result.health.healthy
    assert result.health.error.code == GitHubErrorCode.INVALID_RESPONSE
    assert result.health.error.retryable
    assert result.verification.outcome != S.SUCCESS
    github.pr["head"] = {"sha": SHA}
    github.checks = [github.check()]
    assert run(monitor.inspect(PR)).verification.outcome == S.SUCCESS


def test_truncated_github_json_is_retried_read_only(github):
    github.failures = [CommandResult(0, "HTTP/2.0 200 OK\n\n{")]

    async def no_wait(seconds):
        pass

    api = GitHubREST(GitHubMonitorConfig(retries=1), runner=github.runner, sleep=no_wait)
    assert run(api.get("repos/owner/repo/pulls/7"))["number"] == 7
    assert len(github.calls) == 2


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
