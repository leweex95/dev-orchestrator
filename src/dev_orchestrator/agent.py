"""D1 response validation, prompt construction and strategic task selection."""

import json
from dataclasses import dataclass
from enum import StrEnum

from .contracts.github_v1 import (
    CheckStatus,
    PostMergeValidation,
    PullRequestChecks,
    WorkflowJob,
    WorkflowRun,
)
from .contracts.response_protocol import RESPONSE_INSTRUCTIONS, validate_agent_message
from .contracts.roadmap_v1 import ActiveRoadmap, ContextPackage, ExecutionCheckpoint
from .contracts.v1 import AgentResponse, AgentState, NextAction, Prompt
from .contracts.verification import GitHubVerification
from .contracts.work_v1 import Priority, RoadmapTask, TaskStatus

MAX_PROPOSED_TASKS = 10


@dataclass(frozen=True)
class AgentPolicy:
    proposed_tasks: int = 3
    correction_attempts: int = 2

    def __post_init__(self) -> None:
        if not 1 <= self.proposed_tasks <= MAX_PROPOSED_TASKS:
            raise ValueError("proposed_tasks must be between 1 and 10")
        if not 0 <= self.correction_attempts <= 5:
            raise ValueError("correction_attempts must be between 0 and 5")


class EventKind(StrEnum):
    INITIAL = "initial"
    CI_FAILED = "ci_failed"
    CI_SUCCEEDED = "ci_succeeded"
    PR_MERGED = "pr_merged"
    POST_MERGE_SUCCEEDED = "post_merge_succeeded"
    POST_MERGE_FAILED = "post_merge_failed"
    WORKFLOW_CANCELLED = "workflow_cancelled"
    WORKFLOW_TIMED_OUT = "workflow_timed_out"
    MALFORMED_RESPONSE = "malformed_response"
    BLOCKER_RESOLVED = "blocker_resolved"
    MILESTONE_AUDIT = "milestone_audit"
    ROLLOVER = "rollover"


@dataclass(frozen=True)
class PromptEvent:
    kind: EventKind
    verification: GitHubVerification | None = None
    detail: str = ""


@dataclass(frozen=True)
class ValidationAttempt:
    response: AgentResponse | None = None
    correction: Prompt | None = None
    error: str | None = None


TEMPLATES = {
    EventKind.INITIAL: "Develop the product against the current milestone acceptance criteria.",
    EventKind.CI_FAILED: "Investigate the verified CI failure, fix its cause and report evidence.",
    EventKind.CI_SUCCEEDED: "Review successful CI and PR changes against acceptance criteria.",
    EventKind.PR_MERGED: "Use the verified merge commit and arrange post-merge validation.",
    EventKind.POST_MERGE_SUCCEEDED: "Record verified post-merge results and assess remaining work.",
    EventKind.POST_MERGE_FAILED: "Investigate the verified post-merge failure and propose a fix.",
    EventKind.WORKFLOW_CANCELLED: "Assess the verified cancellation and determine a continuation.",
    EventKind.WORKFLOW_TIMED_OUT: "Assess the verified timeout and propose a measurable recovery.",
    EventKind.MALFORMED_RESPONSE: "Correct the previous response using the required JSON footer.",
    EventKind.BLOCKER_RESOLVED: "Use the supplied resolution to resume the outstanding work.",
    EventKind.MILESTONE_AUDIT: "Audit outstanding acceptance criteria against verified evidence.",
    EventKind.ROLLOVER: "Resume from this handover and preserve outstanding obligations.",
}

_EVENT_OUTCOMES = {
    EventKind.CI_FAILED: CheckStatus.FAILURE,
    EventKind.CI_SUCCEEDED: CheckStatus.SUCCESS,
    EventKind.PR_MERGED: CheckStatus.SUCCESS,
    EventKind.POST_MERGE_SUCCEEDED: CheckStatus.SUCCESS,
    EventKind.POST_MERGE_FAILED: CheckStatus.FAILURE,
    EventKind.WORKFLOW_CANCELLED: CheckStatus.CANCELLED,
    EventKind.WORKFLOW_TIMED_OUT: CheckStatus.TIMED_OUT,
}

STRATEGIC_REASSESSMENT = (
    "Reassess the current project state against the original product objective and documented "
    "milestone acceptance criteria.\n\n"
    "Identify the three highest-value outstanding tasks. For each task, specify the unresolved "
    "acceptance criterion it advances, expected contribution toward the end goal, measurable "
    "deliverable, acceptance criteria, blocker-removal value, dependencies, implementation "
    "effort and rationale for its priority.\n\n"
    "Prioritize measurable product outcomes, milestone completion and critical blocker removal "
    "over refactoring, marginal optimization, unnecessary architectural refinement and testing "
    "that does not materially improve acceptance confidence.\n\n"
    "Reject tasks that cannot demonstrate a direct contribution to an outstanding objective or "
    "critical production requirement.\n\n"
    "Select the highest-value executable task and proceed with its implementation. "
    "Return the standardized orchestration response."
)


def _verified_evidence(event: PromptEvent) -> dict[str, object] | None:
    expected = _EVENT_OUTCOMES.get(event.kind)
    if expected is None:
        if event.verification is not None:
            raise ValueError("this event does not accept GitHub verification")
        return None
    verification = event.verification
    if not verification or verification.outcome != expected:
        raise ValueError("event requires matching verified GitHub outcome")
    dep = verification.dependency
    if event.kind in (EventKind.POST_MERGE_SUCCEEDED, EventKind.POST_MERGE_FAILED):
        if not isinstance(dep, PostMergeValidation) or not dep.merge_commit:
            raise ValueError("post-merge evidence requires a pinned merge commit")
    if event.kind == EventKind.PR_MERGED:
        if not isinstance(dep, PostMergeValidation) or not dep.merge_commit:
            raise ValueError("merge evidence requires a pinned merge commit")
    if event.kind in (EventKind.CI_FAILED, EventKind.CI_SUCCEEDED):
        if not isinstance(dep, (PullRequestChecks, WorkflowRun, WorkflowJob)):
            raise ValueError("CI evidence requires a PR check or workflow")
        if not dep.head_sha:
            raise ValueError("CI evidence requires a pinned head SHA")
    if isinstance(dep, (PullRequestChecks, PostMergeValidation)):
        links = [f"https://github.com/{dep.target.repository}/pull/{dep.target.pull_request}"]
        if isinstance(dep, PostMergeValidation) and dep.merge_commit:
            links.append(f"https://github.com/{dep.target.repository}/commit/{dep.merge_commit}")
    else:
        links = [f"https://github.com/{dep.repository}/actions/runs/{dep.run_id}"]
        if isinstance(dep, WorkflowJob):
            links[0] += f"/job/{dep.job_id}"
    return {"verification": verification.model_dump(mode="json"), "links": links}


def make_context_package(
    roadmap: ActiveRoadmap,
    checkpoint: ExecutionCheckpoint,
    *,
    package_id: str,
    objective_id: str,
    milestone_id: str,
    max_bytes: int,
    task_limit: int = 3,
) -> ContextPackage:
    """Select current planning data. Essential checkpoint data must fit the budget."""
    if not 1 <= task_limit <= MAX_PROPOSED_TASKS:
        raise ValueError("task_limit must be between 1 and 10")
    if roadmap.revision != checkpoint.roadmap_revision:
        raise ValueError("checkpoint and roadmap revisions differ")
    objective = next((o for o in roadmap.objectives if o.objective_id == objective_id), None)
    milestone = next((m for m in roadmap.milestones if m.milestone_id == milestone_id), None)
    if not objective or not milestone or milestone.objective_id != objective_id:
        raise ValueError("unknown objective or milestone")
    criterion_ids = {c.criterion_id for c in milestone.acceptance_criteria}
    unresolved = tuple(c for c in checkpoint.unresolved_criteria if c.criterion_id in criterion_ids)
    tasks = _rank_tasks(
        tuple(t for t in roadmap.tasks if t.milestone_id == milestone_id),
        {c.criterion_id for c in unresolved},
        set(roadmap.completed_dependency_ids) | set(checkpoint.completed_task_ids),
    )[:task_limit]
    compact_checkpoint = checkpoint.model_copy(
        update={
            "unresolved_criteria": unresolved,
            "completed_task_ids": (),
            "evidence_ids": checkpoint.evidence_ids[-10:],
        }
    )
    while True:
        try:
            return ContextPackage(
                package_id=package_id,
                execution_id=checkpoint.execution_id,
                checkpoint=compact_checkpoint,
                max_bytes=max_bytes,
                objectives=(objective,),
                milestones=(milestone,),
                tasks=tasks,
                completed_dependency_ids=tuple(
                    sorted({dependency for task in tasks for dependency in task.depends_on})
                ),
            )
        except ValueError as exc:
            if "context package exceeds its byte budget" not in str(exc) or not tasks:
                raise
            tasks = tasks[:-1]


def _rank_tasks(
    tasks: tuple[RoadmapTask, ...], unresolved: set[str], completed: set[str]
) -> tuple[RoadmapTask, ...]:
    priority = {Priority.HIGH: 0, Priority.NORMAL: 1, Priority.LOW: 2}
    eligible = (
        t
        for t in tasks
        if t.status != TaskStatus.BLOCKED
        and t.criterion_ids
        and set(t.criterion_ids) <= unresolved
        and set(t.depends_on) <= completed
    )
    return tuple(sorted(eligible, key=lambda t: (priority[t.priority], t.task_id)))


class AgentServices:
    def __init__(self, policy: AgentPolicy | None = None) -> None:
        self.policy = policy or AgentPolicy()

    def prioritize(self, context: ContextPackage) -> tuple[RoadmapTask, ...]:
        return _rank_tasks(
            context.tasks,
            {c.criterion_id for c in context.checkpoint.unresolved_criteria},
            set(context.checkpoint.completed_task_ids) | set(context.completed_dependency_ids),
        )[: self.policy.proposed_tasks]

    def validate(self, message: str, *, conversation_id: str, prompt: Prompt) -> AgentResponse:
        response = validate_agent_message(message, conversation_id=conversation_id, prompt=prompt)
        report = response.report
        if report is None:
            raise ValueError("completed response requires a report")
        actions = {
            AgentState.WAITING: NextAction.WAIT,
            AgentState.READY: NextAction.CONTINUE,
            AgentState.BLOCKED: NextAction.BLOCKED,
            AgentState.COMPLETE: NextAction.COMPLETE,
        }
        if (
            report.state in actions
            and report.next_action != actions[report.state]
            and not (report.state == AgentState.READY and report.next_action == NextAction.ROLLOVER)
        ):
            raise ValueError("response state and next action disagree")
        if report.state == AgentState.FAILED and report.next_action != NextAction.BLOCKED:
            raise ValueError("failed responses must stop for review")
        if report.state == AgentState.WAITING and (
            not report.github_dependencies or not report.outcome_actions
        ):
            raise ValueError("waiting requires dependencies and outcome actions")
        if report.state in (AgentState.BLOCKED, AgentState.FAILED) and not report.blockers:
            raise ValueError("blocked or failed responses require blockers")
        if report.state == AgentState.COMPLETE and not report.milestone_completion_claim:
            raise ValueError("completion requires a milestone completion claim")
        if report.state == AgentState.READY and not report.next_tasks:
            raise ValueError("ready responses require next tasks")
        if len(report.next_tasks) > self.policy.proposed_tasks:
            raise ValueError("too many proposed tasks")
        for task in report.next_tasks:
            if not (
                task.criterion_ids
                and task.deliverable
                and task.expected_contribution
                and task.acceptance_checks
                and task.blocker_removal
                and task.effort
            ):
                raise ValueError("proposed tasks require criteria and measurable planning details")
            if not set(task.criterion_ids) <= set(prompt.outstanding_criterion_ids):
                raise ValueError(
                    "proposed tasks must reference outstanding criteria from the prompt"
                )
        return response

    def validate_or_correct(
        self,
        message: str,
        *,
        conversation_id: str,
        prompt: Prompt,
        correction_request_id: str,
        attempt: int,
    ) -> ValidationAttempt:
        """Validate once and prepare at most one correction for the caller to submit."""
        try:
            return ValidationAttempt(
                response=self.validate(message, conversation_id=conversation_id, prompt=prompt)
            )
        except ValueError as exc:
            error = str(exc)[:1000]
            correction = self.correction(
                prompt, request_id=correction_request_id, attempt=attempt, error=error
            )
            return ValidationAttempt(correction=correction, error=error)

    def generate(
        self,
        context: ContextPackage,
        *,
        request_id: str,
        task_id: str | None = None,
        event: PromptEvent | None = None,
    ) -> Prompt:
        if len(context.objectives) != 1 or len(context.milestones) != 1:
            raise ValueError("prompt requires one current objective and milestone")
        objective, milestone = context.objectives[0], context.milestones[0]
        if milestone.objective_id != objective.objective_id:
            raise ValueError("milestone objective mismatch")
        event = event or PromptEvent(EventKind.INITIAL)
        evidence = _verified_evidence(event)
        strategy = STRATEGIC_REASSESSMENT.replace(
            "three highest-value", f"{self.policy.proposed_tasks} highest-value"
        )
        setup = (
            "Use the following response protocol for this conversation, including when attached "
            "to an existing conversation."
            if event.kind in (EventKind.INITIAL, EventKind.ROLLOVER)
            else "Continue using the orchestration response protocol."
        )
        content = [
            setup,
            f"request_id={request_id}; objective_id={objective.objective_id}; "
            f"milestone_id={milestone.milestone_id}",
            TEMPLATES[event.kind],
            event.detail,
            strategy,
            "Verified event evidence (JSON):\n" + json.dumps(evidence, ensure_ascii=False),
            "Development context package (JSON):\n" + context.model_dump_json(),
            RESPONSE_INSTRUCTIONS,
        ]
        return Prompt(
            request_id=request_id,
            objective_id=objective.objective_id,
            milestone_id=milestone.milestone_id,
            task_id=task_id,
            context_package_id=context.package_id,
            outstanding_criterion_ids=tuple(
                c.criterion_id for c in context.checkpoint.unresolved_criteria
            ),
            text="\n\n".join(filter(None, content)),
        )

    def correction(
        self, prompt: Prompt, *, request_id: str, attempt: int, error: str
    ) -> Prompt | None:
        """Return a corrective instruction, or None when the caller's budget is exhausted."""
        if attempt < 1:
            raise ValueError("attempt must start at one")
        if attempt > self.policy.correction_attempts:
            return None
        if request_id == prompt.request_id:
            raise ValueError("corrections require a new request ID")
        return Prompt(
            request_id=request_id,
            objective_id=prompt.objective_id,
            milestone_id=prompt.milestone_id,
            task_id=prompt.task_id,
            context_package_id=prompt.context_package_id,
            outstanding_criterion_ids=prompt.outstanding_criterion_ids,
            text=(
                f"Correct the previous response (attempt {attempt}). "
                f"Validation error: {error[:1000]}\n\n"
                f"Use the new request_id={request_id}. "
                f"Original instruction:\n{prompt.text}\n\n"
                f"Copy request_id={request_id} for this correction.\n\n{RESPONSE_INSTRUCTIONS}"
            ),
        )
