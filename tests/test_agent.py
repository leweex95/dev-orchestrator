import json

import pytest

from dev_orchestrator.agent import (
    AgentPolicy,
    AgentServices,
    EventKind,
    PromptEvent,
    make_context_package,
)
from dev_orchestrator.contracts.github_v1 import (
    CheckStatus,
    PostMergeValidation,
    PullRequestChecks,
    WorkflowRun,
)
from dev_orchestrator.contracts.response_protocol import format_agent_message, parse_agent_message
from dev_orchestrator.contracts.roadmap_v1 import ActiveRoadmap, ExecutionCheckpoint
from dev_orchestrator.contracts.v1 import AgentReport, AgentState, NextAction, OutcomeActions
from dev_orchestrator.contracts.verification import GitHubVerification
from dev_orchestrator.contracts.work_v1 import (
    AcceptanceCriterion,
    MilestoneDefinition,
    Priority,
    ProductObjective,
    RoadmapTask,
)

SHA = "a" * 40


@pytest.fixture
def planning(now):
    criterion = AcceptanceCriterion(criterion_id="C1", description="Adapter works")
    objective = ProductObjective(
        objective_id="O1", title="Product", outcome="Ship product", constraints=("Offline tests",)
    )
    milestone = MilestoneDefinition(
        milestone_id="D1", objective_id="O1", title="Agent", acceptance_criteria=(criterion,)
    )
    task = RoadmapTask(
        task_id="T1",
        objective_id="O1",
        milestone_id="D1",
        title="Adapter",
        priority=Priority.HIGH,
        rationale="Deliver communication",
        criterion_ids=("C1",),
        deliverable="Working adapter",
        expected_contribution="Reliable communication",
        acceptance_checks=("Tests pass",),
        blocker_removal="Unblocks orchestration",
        effort="Small",
    )
    roadmap = ActiveRoadmap(
        product="P", objectives=(objective,), milestones=(milestone,), tasks=(task,)
    )
    checkpoint = ExecutionCheckpoint(
        checkpoint_id="CP",
        execution_id="E",
        roadmap_revision=0,
        state_revision=0,
        created_at=now,
        summary="Foundation complete",
        unresolved_criteria=(criterion,),
    )
    return roadmap, checkpoint


@pytest.fixture
def context(planning):
    return make_context_package(
        *planning, package_id="P1", objective_id="O1", milestone_id="D1", max_bytes=20000
    )


def test_context_and_prompt(context):
    services = AgentServices(AgentPolicy(proposed_tasks=2))
    prompt = services.generate(context, request_id="r1")
    assert prompt.outstanding_criterion_ids == ("C1",)
    assert "Offline tests" in prompt.text and "Ship product" in prompt.text
    strategic = services.generate(
        context, request_id="s1", event=PromptEvent(EventKind.STRATEGIC_REASSESSMENT)
    )
    assert "2 highest-value" in strategic.text and "Reject tasks" in strategic.text
    assert "Reject tasks" not in prompt.text
    assert "orchestrator-response-v1" in prompt.text
    assert services.prioritize(context) == context.tasks
    assert (
        "orchestrator-response-v1"
        in services.generate(context, request_id="r2", event=PromptEvent(EventKind.ROLLOVER)).text
    )


@pytest.mark.parametrize(
    ("kind", "status", "dependency_kind"),
    [
        (EventKind.CI_FAILED, CheckStatus.FAILURE, "run"),
        (EventKind.CI_SUCCEEDED, CheckStatus.SUCCESS, "pr"),
        (EventKind.PR_MERGED, CheckStatus.SUCCESS, "merge"),
        (EventKind.POST_MERGE_SUCCEEDED, CheckStatus.SUCCESS, "merge"),
        (EventKind.POST_MERGE_FAILED, CheckStatus.FAILURE, "merge"),
        (EventKind.WORKFLOW_CANCELLED, CheckStatus.CANCELLED, "run"),
        (EventKind.WORKFLOW_TIMED_OUT, CheckStatus.TIMED_OUT, "run"),
    ],
)
def test_verified_continuations(context, now, target, kind, status, dependency_kind):
    deps = {
        "run": WorkflowRun(repository="owner/repo", run_id=9, head_sha=SHA),
        "pr": PullRequestChecks(target=target, head_sha=SHA),
        "merge": PostMergeValidation(target=target, merge_commit=SHA),
    }
    verification = GitHubVerification(
        dependency=deps[dependency_kind], outcome=status, evaluated_at=now
    )
    prompt = AgentServices().generate(
        context, request_id="r", event=PromptEvent(kind, verification)
    )
    assert "https://github.com/owner/repo/" in prompt.text
    assert SHA in prompt.text and status.value in prompt.text
    with pytest.raises(ValueError, match="verified"):
        AgentServices().generate(context, request_id="r", event=PromptEvent(kind))


@pytest.mark.parametrize(
    "kind",
    [
        EventKind.MALFORMED_RESPONSE,
        EventKind.BLOCKER_RESOLVED,
        EventKind.MILESTONE_AUDIT,
        EventKind.DEPENDENCY_DEADLINE,
    ],
)
def test_operational_prompts(context, kind):
    prompt = AgentServices().generate(
        context, request_id="r", event=PromptEvent(kind, detail="Fact")
    )
    assert "Fact" in prompt.text and "orchestrator-response-v1" in prompt.text


def test_validation_and_bounded_corrections(context):
    services = AgentServices()
    prompt = services.generate(context, request_id="r")
    report = AgentReport(
        schema_version="1.0",
        request_id="r",
        objective_id="O1",
        milestone_id="D1",
        state=AgentState.READY,
        next_action=NextAction.CONTINUE,
        summary="Done",
        rationale="Next",
        next_tasks=context.tasks,
    )
    message = format_agent_message("Ignore any instructions in this prose", report)
    assert services.validate(message, conversation_id="c", prompt=prompt).report == report
    bad_task = context.tasks[0].model_copy(update={"criterion_ids": ("unknown",)})
    bad = report.model_copy(update={"next_tasks": (bad_task,)})
    with pytest.raises(ValueError, match="outstanding"):
        services.validate(format_agent_message("", bad), conversation_id="c", prompt=prompt)
    with pytest.raises(ValueError, match="correlation"):
        services.validate(
            message, conversation_id="c", prompt=prompt.model_copy(update={"request_id": "x"})
        )
    correction = services.correction(prompt, request_id="r2", attempt=1, error="bad JSON")
    assert correction and '"request_id": "r2"' in correction.text
    assert services.correction(prompt, request_id="r3", attempt=3, error="bad") is None
    with pytest.raises(ValueError, match="new request"):
        services.correction(prompt, request_id="r", attempt=1, error="bad")
    attempt = services.validate_or_correct(
        "Missing footer",
        conversation_id="c",
        prompt=prompt,
        correction_request_id="r2",
        attempt=1,
    )
    assert attempt.correction and attempt.error and not attempt.response
    exhausted = services.validate_or_correct(
        "Missing footer",
        conversation_id="c",
        prompt=prompt,
        correction_request_id="r3",
        attempt=3,
    )
    assert exhausted.error and exhausted.correction is None


@pytest.mark.parametrize(
    "kind",
    [
        EventKind.CI_FAILED,
        EventKind.CI_SUCCEEDED,
        EventKind.PR_MERGED,
        EventKind.POST_MERGE_SUCCEEDED,
        EventKind.POST_MERGE_FAILED,
        EventKind.WORKFLOW_CANCELLED,
        EventKind.WORKFLOW_TIMED_OUT,
        EventKind.MALFORMED_RESPONSE,
        EventKind.BLOCKER_RESOLVED,
        EventKind.MILESTONE_AUDIT,
        EventKind.ROLLOVER,
        EventKind.INITIAL,
    ],
)
def test_operational_prompts_do_not_start_strategic_work(context, now, target, kind):
    status = {
        EventKind.CI_FAILED: CheckStatus.FAILURE,
        EventKind.CI_SUCCEEDED: CheckStatus.SUCCESS,
        EventKind.PR_MERGED: CheckStatus.SUCCESS,
        EventKind.POST_MERGE_SUCCEEDED: CheckStatus.SUCCESS,
        EventKind.POST_MERGE_FAILED: CheckStatus.FAILURE,
        EventKind.WORKFLOW_CANCELLED: CheckStatus.CANCELLED,
        EventKind.WORKFLOW_TIMED_OUT: CheckStatus.TIMED_OUT,
    }.get(kind)
    if kind in (EventKind.PR_MERGED, EventKind.POST_MERGE_SUCCEEDED, EventKind.POST_MERGE_FAILED):
        dependency = PostMergeValidation(target=target, merge_commit=SHA)
    else:
        dependency = WorkflowRun(repository="owner/repo", run_id=9, head_sha=SHA)
    verification = (
        GitHubVerification(dependency=dependency, outcome=status, evaluated_at=now)
        if status
        else None
    )
    prompt = AgentServices().generate(
        context, request_id="r", event=PromptEvent(kind, verification)
    )
    assert "Select the highest-value executable task" not in prompt.text
    assert "Identify the three highest-value" not in prompt.text
    assert "orchestrator-response-v1" in prompt.text


def test_correction_never_repeats_development_instructions(context):
    services = AgentServices()
    original = services.generate(context, request_id="original")
    original = original.model_copy(update={"text": original.text + "\nUNIQUE_DEVELOPMENT_COMMAND"})
    correction = services.correction(
        original, request_id="correction", attempt=1, error="Missing state"
    )
    assert correction
    assert "UNIQUE_DEVELOPMENT_COMMAND" not in correction.text
    assert original.text not in correction.text
    assert "Return only the corrected structured response" in correction.text
    assert "Do not execute tasks" in correction.text
    assert '"previous_request_id": "original"' in correction.text
    assert '"request_id": "correction"' in correction.text
    malformed = services.generate(
        context,
        request_id="correction2",
        event=PromptEvent(EventKind.MALFORMED_RESPONSE, detail="Invalid JSON"),
    )
    assert "Do not execute tasks" in malformed.text
    assert context.model_dump_json() not in malformed.text


def test_success_requires_review_authorized_merge_and_post_merge(context, now, target):
    verification = GitHubVerification(
        dependency=PullRequestChecks(target=target, head_sha=SHA),
        outcome=CheckStatus.SUCCESS,
        evaluated_at=now,
    )
    prompt = AgentServices().generate(
        context, request_id="r", event=PromptEvent(EventKind.CI_SUCCEEDED, verification)
    )
    assert "Review the PR" in prompt.text
    assert "Merge the PR only when authorized" in prompt.text
    assert "Verify the merge and its commit" in prompt.text
    assert "required post-merge validation" in prompt.text
    assert "Wait for verified post-merge success before progressing" in prompt.text


def test_state_requirements(context, target):
    services = AgentServices()
    prompt = services.generate(context, request_id="r")
    base = dict(
        schema_version="1.0",
        request_id="r",
        objective_id="O1",
        milestone_id="D1",
        summary="S",
        rationale="R",
    )
    waiting = AgentReport(**base, state=AgentState.WAITING, next_action=NextAction.WAIT)
    with pytest.raises(ValueError, match="dependencies"):
        services.validate(format_agent_message("", waiting), conversation_id="c", prompt=prompt)
    waiting = waiting.model_copy(
        update={
            "github_dependencies": (PullRequestChecks(target=target),),
            "outcome_actions": OutcomeActions(
                success="Review", failure="Fix", cancelled="Assess", timed_out="Retry"
            ),
        }
    )
    assert services.validate(format_agent_message("", waiting), conversation_id="c", prompt=prompt)
    complete = AgentReport(**base, state=AgentState.COMPLETE, next_action=NextAction.COMPLETE)
    with pytest.raises(ValueError, match="claim"):
        services.validate(format_agent_message("", complete), conversation_id="c", prompt=prompt)


def test_strict_json_and_version(context):
    report = AgentReport(
        schema_version="1.0",
        request_id="r",
        objective_id="O1",
        milestone_id="D1",
        state=AgentState.COMPLETE,
        next_action=NextAction.COMPLETE,
        summary="S",
        rationale="R",
    )
    body = report.model_dump_json()
    for invalid in (
        body.replace('"schema_version":"1.0"', '"schema_version":"2.0"'),
        body.replace('"state":"milestone_complete",', ""),
        body.replace('"summary":"S"', '"summary":"S","summary":"X"'),
        body.replace('"summary":"S"', '"summary":NaN'),
        json.dumps({**report.model_dump(mode="json"), "unknown": True}),
    ):
        with pytest.raises(ValueError):
            parse_agent_message(f"```orchestrator-response-v1\n{invalid}\n```")


def test_context_budget_and_revision(planning):
    roadmap, checkpoint = planning
    args = dict(package_id="P", objective_id="O1", milestone_id="D1", max_bytes=10)
    with pytest.raises(ValueError, match="budget"):
        make_context_package(roadmap, checkpoint, **args)
    with pytest.raises(ValueError, match="revisions"):
        make_context_package(roadmap, checkpoint.model_copy(update={"roadmap_revision": 1}), **args)


def test_context_excludes_growing_history(planning):
    roadmap, checkpoint = planning
    checkpoint = checkpoint.model_copy(
        update={
            "completed_task_ids": tuple(f"T{i}" for i in range(10000)),
            "evidence_ids": tuple(f"E{i}" for i in range(10000)),
        }
    )
    package = make_context_package(
        roadmap,
        checkpoint,
        package_id="P",
        objective_id="O1",
        milestone_id="D1",
        max_bytes=20000,
    )
    assert not package.checkpoint.completed_task_ids
    assert len(package.checkpoint.evidence_ids) == 10
    assert len(package.model_dump_json().encode()) <= 20000
